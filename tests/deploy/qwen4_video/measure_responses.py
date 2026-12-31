"""Single-stream video annotation on the GPUStack Responses route with NFS counters."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
import requests

from annotation import check_annotation
from probe_nfs import read_bytes

BASE_MODEL = "qwen4-35b-a3b-ud-q4-k-xl"
UD35_MODEL = "qwen4-35b-a3b-ud35-q4-k-xl"
STRATA_MODEL = BASE_MODEL + "-strata"
BLACKWELL_MODEL = BASE_MODEL + "-5070"
NVFP4_MODEL = "qwen4-35b-a3b-nvfp4-5070"
INPUTS_150_SHA256 = "6316d1bf88e4e67ba68affaa44b3bde501260bbc8b0b0a24d8dba25b647ba38f"


def verify_150(folder):
    """Verify the original ordered requests, including the shorter edge windows."""
    signature = hashlib.sha256()
    for index in range(150):
        payload = (folder / f"{index}.json").read_bytes()
        signature.update(hashlib.sha256(payload).hexdigest().encode())
    if signature.hexdigest() != INPUTS_150_SHA256:
        raise ValueError("Expected the original 150-window dataset in order")


def validate(body, text):
    return check_annotation(body["text"]["format"]["schema"], text)


def measure(client, endpoint, raw, index, folder, *, idle=True, strata=False, blackwell=False,
            nvfp4=False, full_batch=False, ud35=False):
    body = json.loads(raw)
    content = body["input"][0]["content"]
    images = len(content) - 1
    if (body["model"] != BASE_MODEL or not 1 <= images <= 60 or content[0]["type"] != "input_text"
            or any(item["type"] != "input_image" for item in content[1:])):
        raise ValueError("Check model route and image count")
    Draft202012Validator.check_schema(body["text"]["format"]["schema"])
    if sum((strata, blackwell, nvfp4, ud35)) > 1:
        raise ValueError("Select only one replay route")
    on_5070 = blackwell or nvfp4
    if on_5070 and not full_batch and images != 60:
        raise ValueError("The 5070 benchmark requires a separate route and a full 60-image window")
    if ud35 or strata or on_5070:
        if ud35:
            body["model"] = UD35_MODEL
        else:
            body["model"] = STRATA_MODEL if strata else (NVFP4_MODEL if nvfp4 else BLACKWELL_MODEL)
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
    if (on_5070 or ud35) and final["model"] != body["model"]:
        raise RuntimeError("Unexpected model in the replay response")
    text = "".join(pieces)
    (folder / f"answer-{index}.txt").write_text(text)
    usage = final["usage"]
    row = dict(index=index, request_images=images, client_s=elapsed, first_s=first, input_tokens=usage["input_tokens"],
               output_tokens=usage["output_tokens"], cached=usage["input_tokens_details"]["cached_tokens"],
               thinking=usage["output_tokens_details"]["reasoning_tokens"],
               idle_bytes=before-baseline if idle else None, nfs_read_bytes=end-before,
               begin=begin, end=begin+elapsed)
    row.update(validate(body, text))
    if ud35 or strata or on_5070:
        row.update(model=body["model"], text_deltas=len(pieces), timings=timings)
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path, help="New private scratch directory")
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--continuous", action="store_true", help="Only pause before and after the batch")
    route = p.add_mutually_exclusive_group()
    route.add_argument("--strata", action="store_true", help="Replay the same inputs on the Strata route and record engine timings")
    route.add_argument("--blackwell", action="store_true", help="Replay 60-image windows or the original 150-window batch on Q4 5070")
    route.add_argument("--nvfp4", action="store_true", help="Replay 60-image windows or the original 150-window batch on NVFP4")
    args = p.parse_args()
    if args.start < 0 or args.count < 1:
        p.error("Use a nonnegative start and a positive count")
    indices = range(args.start, args.start + args.count)
    for i in indices:
        if not (args.folder / f"{i}.json").is_file():
            p.error(f"Missing input {i}.json")
    full_batch = (args.nvfp4 or args.blackwell) and args.start == 0 and args.count == 150
    if full_batch:
        verify_150(args.folder)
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
                          idle=not args.continuous or i == args.start, strata=args.strata,
                          blackwell=args.blackwell, nvfp4=args.nvfp4, full_batch=full_batch)
            print(json.dumps(row), file=out, flush=True)
            print(row, flush=True)
            if row["thinking"] or row["cached"]:
                raise ValueError("Unexpected prompt reuse or reasoning")
    end = read_bytes()
    time.sleep(4)
    print("post", read_bytes()-end, flush=True)


if __name__ == "__main__":
    main()
