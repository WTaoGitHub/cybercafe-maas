"""Replay a fixed Responses batch at bounded concurrency on the GPUStack controller."""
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

from measure_responses import INPUTS_150_SHA256, measure
from probe_nfs import read_bytes


def run(folder, output, workers, count, endpoint, key, *, nvfp4=False, ud35=False):
    if nvfp4 and ud35:
        raise ValueError("Select only one replay route")
    inputs = [(folder / f"{i}.json").read_bytes() for i in range(count)]
    signature = hashlib.sha256("".join(hashlib.sha256(b).hexdigest() for b in inputs).encode()).hexdigest()
    if nvfp4 and (count != 150 or signature != INPUTS_150_SHA256):
        raise ValueError("NVFP4 requires the original 150-window dataset in order")
    output.mkdir(mode=0o700)
    print("inputs", signature, flush=True)
    lock = threading.Lock()
    stopped = threading.Event()
    tasks = iter(enumerate(inputs))
    rows = []
    failed = []

    def consume():
        with requests.Session() as client:
            client.trust_env = False
            client.headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            while True:
                with lock:
                    task = next(tasks, None) if not stopped.is_set() else None
                if task is None:
                    return
                i, payload = task
                try:
                    row = measure(client, endpoint, payload, i, output, idle=False,
                                  nvfp4=nvfp4, full_batch=nvfp4, ud35=ud35)
                    # Overlapping per-request server counters would count reads multiple times.
                    del row["nfs_read_bytes"], row["idle_bytes"]
                    with lock:
                        rows.append(row)
                        print(json.dumps(row), file=metrics, flush=True)
                        print("completed", len(rows), i, round(row["client_s"], 3), flush=True)
                    if row["cached"] or row["thinking"]:
                        raise ValueError("Cache or reasoning")
                except Exception as exc:
                    stopped.set()
                    with lock:
                        failed.append(i)
                        status = str(exc)[:8] if str(exc).startswith("HTTP ") else ""
                        print("failed", i, type(exc).__name__, status, flush=True)
                    return

    idle = read_bytes()
    time.sleep(4)
    before = read_bytes()
    with (output / "metrics.jsonl").open("x") as metrics, ThreadPoolExecutor(workers) as pool:
        jobs = [pool.submit(consume) for _ in range(workers)]
        for job in jobs:
            job.result()
    after = read_bytes()
    time.sleep(4)
    batch = dict(workers=workers, completed=len(rows), failed=failed, signature=signature,
                 nfs_bytes=after-before, idle_before=before-idle, idle_after=read_bytes()-after)
    if rows:
        wall = max(r["end"] for r in rows) - min(r["begin"] for r in rows)
        batch.update(wall_s=wall, windows_min=len(rows)*60/wall,
                     input_tps=sum(r["input_tokens"] for r in rows)/wall,
                     output_tps=sum(r["output_tokens"] for r in rows)/wall)
    (output / "batch.json").write_text(json.dumps(batch))
    print(json.dumps(batch), flush=True)
    if failed or len(rows) != count:
        raise RuntimeError("Incomplete batch")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--workers", type=int, required=True, choices=(1, 2, 4, 8))
    p.add_argument("--count", type=int, default=30)
    route = p.add_mutually_exclusive_group()
    route.add_argument("--ud35", action="store_true", help="Replay on the independent 4080 SUPER Dynamic v3.5 route")
    route.add_argument("--nvfp4", action="store_true", help="Replay the verified 150-window batch on the NVFP4 5070 route")
    args = p.parse_args()
    endpoint = os.environ["GPUSTACK_URL"].rstrip("/") + "/v1/responses"
    url = urlsplit(endpoint)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        p.error("Use HTTPS or a loopback GPUStack endpoint")
    if args.count < args.workers:
        p.error("Provide at least one request for each worker")
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
    run(args.folder, args.output, args.workers, args.count, endpoint, key, nvfp4=args.nvfp4, ud35=args.ud35)


if __name__ == "__main__":
    main()
