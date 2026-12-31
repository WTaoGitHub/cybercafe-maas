"""Replay the verified S3 workload via the public Responses endpoint, serially."""
import argparse
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

import requests
from jsonschema import Draft202012Validator

from measure_responses import validate, verify_150

WARM = [9, 40, 44, 14, 21, 42, 63, 61, 72, 86, 110, 144, 76, 146]
MODEL = "Qwen4-35B-A3B-NVFP4-EDL"
MAPPED = "Qwen4-35B-A3B-Lite-EDL-NVFP4"


def measure(client, endpoint, payload, request_id):
    body = json.loads(payload)
    body["model"] = MODEL
    Draft202012Validator.check_schema(body["text"]["format"]["schema"])
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    parts = []
    first = final = None
    begin = time.time()
    t = time.perf_counter()
    with client.post(endpoint, data=raw, headers={"X-Request-ID": request_id},
                     stream=True, timeout=(15, 600), allow_redirects=False) as r:
        headers_s = time.perf_counter() - t
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        for line in r.iter_lines(chunk_size=1):
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            event = json.loads(data)
            kind = event.get("type")
            if kind == "response.output_text.delta" and event.get("delta"):
                if first is None:
                    first = time.perf_counter() - t
                parts.append(event["delta"])
            elif kind in ("response.incomplete", "response.failed", "error"):
                raise RuntimeError(kind)
            elif kind == "response.completed":
                final = event["response"]
    elapsed = time.perf_counter() - t
    if not final or final["status"] != "completed" or first is None:
        raise RuntimeError("Incomplete Responses stream")
    if final["model"] not in (MODEL, MAPPED):
        raise RuntimeError("Unexpected response model")
    u = final["usage"]
    checks = validate(body, "".join(parts))
    ok = all(checks[k] for k in ("schema_ok", "ordered", "bilingual", "evidence_present"))
    return dict(begin=begin, end=begin+elapsed, client_s=elapsed, first_s=first,
                headers_s=headers_s, model=final["model"], request_bytes=len(raw),
                request_images=len(body["input"][0]["content"])-1, usage=u,
                server_id=r.headers.get("x-request-id"), structure_ok=ok, **checks)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("run_id")
    args = p.parse_args()
    endpoint = os.environ["KC_BASE_URL"].rstrip("/") + "/responses"
    url = urlsplit(endpoint)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        p.error("Expected an HTTPS KC base URL without credentials, query or fragment")
    verify_150(args.folder)
    key = Path(os.environ["KC_KEY_FILE"]).read_text().strip()
    if not os.environ["KC_KEY_SUFFIX"] or not key.endswith(os.environ["KC_KEY_SUFFIX"]):
        p.error("Check KC key suffix")
    print("PID", os.getpid(), flush=True)
    with args.output.open("x") as log:
        for phase, windows in [("warm", WARM), ("batch", range(1, 151))]:
            with requests.Session() as client:
                client.trust_env = False
                client.headers.update({"Authorization": "Bearer "+key, "Content-Type": "application/json"})
                for n in windows:
                    rid = f"{args.run_id}-{phase}-{n:03d}"
                    payload = (args.folder / f"{n-1}.json").read_bytes()
                    print("begin", phase, n, time.time(), flush=True)
                    row = measure(client, endpoint, payload, rid)
                    row.update(phase=phase, window=n, request_id=rid)
                    print(json.dumps(row), file=log, flush=True)
                    print("end", phase, n, round(row["client_s"], 3), row["structure_ok"], flush=True)


if __name__ == "__main__":
    main()
