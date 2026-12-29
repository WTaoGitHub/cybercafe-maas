"""Timed two-client streaming Responses replay of the 68 verified D2 windows."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

import requests

from annotation import check_annotation
from measure_responses import BASE_MODEL
from probe_nfs import read_bytes


def inputs(folder, model):
    manifest = json.loads((folder / "manifest.json").read_text())
    ids = [x["window"] for x in manifest]
    if len(ids) != 68 or sorted(set(ids)) != ids or not (1 <= min(ids) <= max(ids) <= 150):
        raise ValueError("Expected the 68 ordered D2 windows")
    for item in manifest:
        w = item["window"]
        raw = (folder / f"{w-1}.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError(f"Wrong digest for {w}")
        body = json.loads(raw)
        parts = body["input"][0]["content"]
        if (body["model"] != BASE_MODEL or len(parts) != 61 or not body["stream"]
                or body["max_output_tokens"] != 3072 or body["store"]
                or any(p["type"] != "input_image" for p in parts[1:])):
            raise ValueError(f"Unexpected request for {w}")
        body["model"] = model
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        yield w, data, body["text"]["format"]["schema"]


def request(client, url, payload, schema, row):
    parts = []
    row["begin"] = time.time()
    start = time.monotonic()
    try:
        with client.post(url, data=payload, stream=True, allow_redirects=False, timeout=(10, 300)) as r:
            row["http"] = r.status_code
            if r.status_code != 200:
                row["status"] = "http_error"
                return
            for line in r.iter_lines(chunk_size=1):
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                ev = json.loads(data)
                kind = ev.get("type")
                if kind == "response.output_text.delta" and ev.get("delta"):
                    now = time.monotonic() - start
                    if parts:
                        row["gap_s"] = max(row["gap_s"], now - last)
                    else:
                        row["first_s"] = now
                    last = now
                    parts.append(ev["delta"])
                elif kind in ("response.completed", "response.incomplete", "response.failed", "error"):
                    final = ev.get("response", {})
                    usage = final.get("usage") or {}
                    row.update(status=final.get("status", kind), input_tokens=usage.get("input_tokens"),
                               output_tokens=usage.get("output_tokens"),
                               cached=(usage.get("input_tokens_details") or {}).get("cached_tokens"),
                               thinking=(usage.get("output_tokens_details") or {}).get("reasoning_tokens"))
                    if kind == "response.incomplete":
                        row["limit"] = (final.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
                    if kind in ("response.failed", "error"):
                        break
        if not parts and row["status"] == "completed":
            row["status"] = "empty"
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        row["status"] = type(exc).__name__
    finally:
        row["client_s"] = time.monotonic() - start
        row["end"] = row["begin"] + row["client_s"]
    if parts:
        row.update(check_annotation(schema, "".join(parts)))


def replay(items, url, key, dest, duration, *, count=None):
    if count is not None and (duration or not 1 <= count <= len(items)):
        raise ValueError("Use a fixed count within the input set or a duration")
    dest.mkdir(mode=0o700)
    lock = threading.Lock()
    stop = threading.Event()
    counter = 0
    failures = 0
    warm = not duration and count is None
    if warm:
        items = [next(x for x in items if x[0] == w) for w in (9, 40, 44)]
    elif count is not None:
        items = items[:count]

    def consume(worker):
        nonlocal counter, failures
        with requests.Session() as client:
            client.trust_env = False
            client.headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            while not stop.is_set():
                with lock:
                    if (not duration and counter == len(items)) or (duration and time.monotonic() >= deadline):
                        return
                    idx = counter
                    counter += 1
                w, data, schema = items[idx % len(items)]
                row = dict(index=idx, worker=worker, window=w, status="no_terminal", gap_s=0.0)
                request(client, url, data, schema, row)
                with lock:
                    print(json.dumps(row), file=f, flush=True)
                    bad = row["status"] != "completed" and not row.get("limit")
                    failures = failures + 1 if bad else 0
                    if bad or warm or (idx + 1) % 10 == 0:
                        print(idx + 1, w, row["status"], row.get("input_tokens"),
                              row.get("output_tokens"), round(row["client_s"], 2), flush=True)
                    if failures >= 3 or (dest / "STOP").exists():
                        stop.set()

    with (dest / "metrics.jsonl").open("x") as f, ThreadPoolExecutor(2) as pool:
        before = read_bytes()
        start = time.monotonic()
        meta = dict(start_wall=time.time(), start_mono=start, duration=duration, before=before)
        if count is not None:
            meta["count"] = count
        (dest / "start.json").write_text(json.dumps(meta))
        deadline = start + duration
        jobs = [pool.submit(consume, i) for i in (1, 2)]
        for job in jobs:
            job.result()
        meta.update(end_wall=time.time(), end_mono=time.monotonic(), after=read_bytes(),
                    issued=counter, stopped=stop.is_set())
        (dest / "end.json").write_text(json.dumps(meta))
        if stop.is_set():
            raise RuntimeError("Safety stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("model")
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--seconds", type=int, default=0, help="0 sends only three warm-up requests")
    mode.add_argument("--count", type=int, choices=range(1, 69), metavar="N",
                      help="send the first N windows once, without warm-up (1 to 68)")
    args = parser.parse_args()
    base = os.environ["GPUSTACK_URL"].rstrip("/")
    u = urlsplit(base)
    if args.seconds < 0 or not (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))):
        parser.error("Use a nonnegative duration and HTTPS or loopback HTTP")
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
    replay(list(inputs(args.input, args.model)), base + "/v1/responses", key, args.output, args.seconds,
           count=args.count)
