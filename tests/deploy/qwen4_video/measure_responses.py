"""Single-stream video annotation on the GPUStack Responses route with NFS counters."""
import argparse
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
import requests

from probe_nfs import read_bytes

BASE_MODEL = "qwen4-35b-a3b-ud-q4-k-xl"
STRATA_MODEL = BASE_MODEL + "-strata"


def validate(body, text):
    schema = body["text"]["format"]["schema"]
    try:
        result = json.loads(text)
    except ValueError:
        return dict(schema_ok=False, segments=0, ordered=False, bilingual=False, evidence_present=False)
    valid = Draft202012Validator(schema).is_valid(result)
    if not valid:
        return dict(schema_ok=False, segments=0, ordered=False, bilingual=False, evidence_present=False)
    segments = result["segments"]
    ids = [s["start_image"] for s in segments]
    first = schema["properties"]["segments"]["prefixItems"][0]["properties"]["start_image"]["enum"][0]
    bilingual = all(s[k].strip() for s in segments for k in
                    ("title_zh", "title_en", "description_zh", "description_en"))
    return dict(schema_ok=True, segments=len(ids), ordered=ids[0] == first and ids == sorted(set(ids)),
                bilingual=bilingual, evidence_present=all(s["evidence"] for s in segments))


def measure(client, endpoint, raw, index, folder, *, idle=True, strata=False):
    body = json.loads(raw)
    content = body["input"][0]["content"]
    images = len(content) - 1
    if (body["model"] != BASE_MODEL or not 1 <= images <= 60 or content[0]["type"] != "input_text"
            or any(item["type"] != "input_image" for item in content[1:])):
        raise ValueError("Check model route and image count")
    Draft202012Validator.check_schema(body["text"]["format"]["schema"])
    if strata:
        body["model"] = STRATA_MODEL
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    if idle:
        baseline = read_bytes()
        time.sleep(4)
    before = read_bytes()
    begin = time.time()
    pieces = []
    first = final = None
    timings = {}
    start = time.perf_counter()
    with client.post(endpoint, data=raw, stream=True, timeout=(10, 600), allow_redirects=False) as r:
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:250]}")
        for line in r.iter_lines(chunk_size=1):
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            ev = json.loads(data)
            kind = ev.get("type")
            if kind == "response.output_text.delta" and ev.get("delta"):
                if first is None:
                    first = time.perf_counter()-start
                pieces.append(ev["delta"])
            elif kind in ("response.incomplete", "response.failed", "error"):
                err = ev.get("response", ev)
                raise RuntimeError(str(err.get("error") or err.get("incomplete_details") or kind)[:250])
            elif kind == "response.completed":
                final = ev["response"]
                timings = ev.get("timings") or final.get("timings") or {}
    elapsed = time.perf_counter()-start
    end = read_bytes()
    if final is None or final["status"] != "completed" or first is None:
        raise RuntimeError("Incomplete Responses stream")
    text = "".join(pieces)
    (folder / f"answer-{index}.txt").write_text(text)
    usage = final["usage"]
    row = dict(index=index, request_images=images, client_s=elapsed, first_s=first, input_tokens=usage["input_tokens"],
               output_tokens=usage["output_tokens"], cached=usage["input_tokens_details"]["cached_tokens"],
               thinking=usage["output_tokens_details"]["reasoning_tokens"],
               idle_bytes=before-baseline if idle else None, nfs_read_bytes=end-before,
               begin=begin, end=begin+elapsed)
    row.update(validate(body, text))
    if strata:
        row.update(model=STRATA_MODEL, text_deltas=len(pieces), timings=timings)
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path, help="New private scratch directory")
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--continuous", action="store_true", help="Only pause before and after the batch")
    p.add_argument("--strata", action="store_true", help="Replay the same inputs on the Strata route and record engine timings")
    args = p.parse_args()
    if args.start < 0 or args.count < 1:
        p.error("Use a nonnegative start and a positive count")
    indices = range(args.start, args.start + args.count)
    for i in indices:
        if not (args.folder / f"{i}.json").is_file():
            p.error(f"Missing input {i}.json")
    endpoint = os.environ["GPUSTACK_URL"].rstrip("/") + "/v1/responses"
    url = urlsplit(endpoint)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        p.error("Use HTTPS or a loopback GPUStack endpoint")
    client = requests.Session()
    client.trust_env = False
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
    client.headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    args.output.mkdir(mode=0o700)
    with (args.output / "metrics.jsonl").open("x") as out:
        for i in indices:
            print("begin", i, flush=True)
            row = measure(client, endpoint, (args.folder / f"{i}.json").read_bytes(), i, args.output,
                          idle=not args.continuous or i == args.start, strata=args.strata)
            print(json.dumps(row), file=out, flush=True)
            print(row, flush=True)
            if row["thinking"] or row["cached"]:
                raise ValueError("Unexpected prompt reuse or reasoning")
    end = read_bytes()
    time.sleep(4)
    print("post", read_bytes()-end, flush=True)


if __name__ == "__main__":
    main()
