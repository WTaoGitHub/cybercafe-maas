"""Replay paired or mixed-length G48 requests using real D2 frames. See README.md."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

import requests

from measure_responses import verify_150
from soak_d2 import inputs, request

PAIRS = (44928, 44928, 44928, 44928, 44929, 44929, 44930)
MIX = (44928, 46004, 44929, 44928, 10442, 44928, 33696, 44930,
       24884, 44928, 46004, 44929, 22472, 44928, 9640, 46004,
       44928, 44928, 19264, 44929, 33696, 46004, 44930, 44928)
ORIGINAL = {9640: 35, 10442: 105, 19264: 14, 22472: 1}


def payload(folder, near, model, index, target, adjustment):
    win, data, schema = near[index % len(near)]
    if target == 46004:
        return win, data, schema
    win = ORIGINAL.get(target, win)
    original = json.loads((folder / f"{win-1}.json").read_bytes())
    if target == 24884 or target in ORIGINAL:
        body = original
        body.update(model=model, max_output_tokens=3072)
    else:
        body = json.loads(data)
        parts = body["input"][0]["content"]
        # A D2 frame costs 352 tokens more than its original at these sizes.
        count = (46004 - target) // 352 + 1
        parts[1:1+count] = original["input"][0]["content"][1:1+count]
        pad = target - (46004 - count*352) + adjustment
        if not 0 < pad < 512:
            raise ValueError("Check the token calibration")
        parts[0]["text"] = "Ignore this padding:" + " x"*pad + "\n" + parts[0]["text"]
    data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    return win, data, body["text"]["format"]["schema"]


def run(folder, near, model, base, key, dest, mode, adjustment=0, seconds=3600, *, workers=None):
    if workers is None:
        workers = 1 if mode == "calibrate" else 2
    if (workers not in (1, 2) or (mode == "pairs" and workers != 2)
            or (mode == "calibrate" and workers != 1)):
        raise ValueError("Use one client for calibration, two for pairs, one or two for mixed")
    verify_150(folder)
    items = list(inputs(near, model))
    dest.mkdir(mode=0o700)
    lock = threading.Lock()
    gate = threading.Barrier(workers, timeout=360)
    stop = threading.Event()
    counter = 0
    endpoint = base.rstrip("/") + "/v1/responses"

    def consume(worker):
        nonlocal counter
        try:
            with requests.Session() as client:
                client.trust_env = False
                client.headers.update(Authorization="Bearer " + key,
                                      **{"Content-Type": "application/json"})
                step = 0
                while not stop.is_set():
                    if mode == "mixed":
                        with lock:
                            if time.monotonic() >= deadline:
                                break
                            idx = counter
                            counter += 1
                        target = MIX[idx % len(MIX)]
                    else:
                        if step == (1 if mode == "calibrate" else len(PAIRS)):
                            break
                        idx = 2*step + worker - 1
                        target = PAIRS[step]
                    w, data, schema = payload(folder, items, model, idx, target, adjustment)
                    if mode == "pairs" or (mode == "mixed" and step == 0):
                        gate.wait()
                    row = dict(index=idx, worker=worker, window=w, target=target,
                               status="no_terminal", gap_s=0.0)
                    request(client, endpoint, data, schema, row)
                    with lock:
                        print(json.dumps(row), file=out, flush=True)
                        print(idx, w, target, row.get("input_tokens"), row.get("output_tokens"),
                              row["status"], round(row["client_s"], 3), flush=True)
                    if row["status"] != "completed" or not row.get("input_tokens"):
                        raise RuntimeError("Incomplete response")
                    diff = target - row["input_tokens"]
                    if mode == "calibrate":
                        print("Use --adjustment", adjustment + diff)
                    elif diff:
                        raise ValueError(f"Input length mismatch at {idx}")
                    step += 1
                    if (dest / "STOP").exists():
                        stop.set()
                        gate.abort()
        except BaseException:
            stop.set()
            gate.abort()
            raise

    with (dest/"metrics.jsonl").open("x") as out, ThreadPoolExecutor(workers) as pool:
        deadline = time.monotonic() + seconds
        jobs = [pool.submit(consume, i+1) for i in range(workers)]
        for job in jobs:
            job.result()
    if stop.is_set():
        raise RuntimeError("Stopped early")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("near", type=Path)
    parser.add_argument("model")
    parser.add_argument("dest", type=Path)
    parser.add_argument("mode", choices=("calibrate", "pairs", "mixed"))
    parser.add_argument("--adjustment", type=int, default=0)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--workers", type=int, choices=(1, 2),
                        help="Concurrent clients (mixed defaults to two)")
    args = parser.parse_args()
    base = os.environ["GPUSTACK_URL"]
    url = urlsplit(base)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        parser.error("Use HTTPS or a loopback GPUStack endpoint")
    if args.seconds < 1:
        parser.error("Use a positive duration")
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
    run(args.input, args.near, args.model, base, key, args.dest, args.mode, args.adjustment,
        args.seconds, workers=args.workers)
