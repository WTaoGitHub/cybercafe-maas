"""Run on the GPUStack controller using Python 3.10+ and requests.

python3 measure.py ROUTE --key-file PRIVATE_FILE --lanes 1 4 8 --repeat 2
Use an authenticated, single-replica GPUStack route with prefix caching off.
Each JSON line reports one synchronized batch. No prompts or responses are saved.
"""
import argparse
import concurrent.futures
import datetime
import json
import re
import statistics
import threading
import time
from pathlib import Path

import requests


BASE = "http://127.0.0.1:18080"


def session(key):
    client = requests.Session()
    client.trust_env = False
    client.headers["Authorization"] = "Bearer " + key
    return client


def request(client, route, pad, count, barrier=None):
    prompt = "Input:" + " x" * pad + "\nPrint all integers from 1 to 9999, one per line, in order."
    body = dict(model=route, messages=[dict(role="user", content=prompt)],
                max_tokens=count, min_tokens=count, temperature=0,
                chat_template_kwargs={"enable_thinking": False},
                stream=True, stream_options={"include_usage": True})
    if barrier:
        barrier.wait(timeout=20)
    start = time.perf_counter()
    times = []
    usage = finish = None
    with client.post(BASE + "/v1/chat/completions", json=body, stream=True,
                     timeout=(10, 120), allow_redirects=False) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            event = json.loads(data)
            if "error" in event:
                raise RuntimeError("Error in stream")
            usage = event.get("usage") or usage
            for choice in event.get("choices", []):
                if choice["delta"].get("content"):
                    times.append(time.perf_counter())
                finish = choice.get("finish_reason") or finish
        else:
            raise RuntimeError("Incomplete stream")
    end = time.perf_counter()
    if not times or not usage or usage["completion_tokens"] != count or finish != "length":
        raise RuntimeError(f"Unexpected completion: {len(times)} chunks, {usage}, {finish}")
    return start, times, end, usage["prompt_tokens"]


def logs(client, instance):
    response = client.get(f"{BASE}/v2/model-instances/{instance}/logs",
                          params={"follow": "false", "tail": 1500}, timeout=20)
    response.raise_for_status()
    lines = response.text.splitlines()
    samples = [tuple(map(float, m.groups("0"))) for line in lines if (m := re.search(
        r"Running: (\d+) reqs, Waiting: (\d+) reqs, (?:Preemptions: (\d+), )?GPU KV cache usage: ([\d.]+)%", line))]
    return samples


def batch(args, clients, lanes, pad):
    before = logs(clients[0], args.instance) if args.instance else []
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    gate = threading.Barrier(lanes)
    with concurrent.futures.ThreadPoolExecutor(lanes) as pool:
        jobs = [pool.submit(request, c, args.route, pad, args.output, gate)
                for c in clients[:lanes]]
        results = [j.result() for j in jobs]
    if any(r[3] != args.input for r in results):
        raise RuntimeError("Token count changed after calibration")
    after = logs(clients[0], args.instance) if args.instance else []
    samples = after[len(before):] if after[:len(before)] == before else None
    starts, streams, ends, _ = zip(*results)
    elapsed = max(ends) - min(starts)
    rates = [(args.output - 1) / (t[-1] - t[0]) for t in streams if len(t) > 1]
    if len(rates) != lanes:
        raise RuntimeError("Response buffering prevents measuring decoding")
    gaps = [max(b - a for a, b in zip(t, t[1:])) for t in streams]
    ttft = [t[0] - s for s, t in zip(starts, streams)]
    summary = dict(utc=stamp, route=args.route, prompt=args.input, output=args.output,
                   lanes=lanes, elapsed_s=elapsed, aggregate_tps=lanes * args.output / elapsed,
                   median_tps=statistics.median(rates), min_tps=min(rates),
                   median_ttft_s=statistics.median(ttft), max_ttft_s=max(ttft),
                   max_latency_s=max(e - s for s, e in zip(starts, ends)),
                   overlap_s=min(t[-1] for t in streams) - max(t[0] for t in streams),
                   max_gap_s=max(gaps), start_skew_s=max(starts) - min(starts),
                   samples=samples)
    print(json.dumps({k: round(v, 4) if isinstance(v, float) else v
                      for k, v in summary.items()}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route")
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--instance", type=int, help="Read GPUStack logs for this instance")
    parser.add_argument("--input", type=int, default=1536)
    parser.add_argument("--output", type=int, default=512)
    parser.add_argument("--lanes", type=int, nargs="+", required=True)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if min(args.lanes) < 1 or args.output < 2 or args.repeat < 1:
        parser.error("Positive concurrency and repetitions, at least two output tokens required")
    key = args.key_file.read_text().strip()
    clients = [session(key) for _ in range(max(args.lanes))]
    try:
        overhead = request(clients[0], args.route, 8, 4)[3] - 8
        pad = args.input - overhead
        if pad < 1:
            parser.error("Prompt too short")
        request(clients[0], args.route, pad, 16 if args.output >= 16 else args.output)
        for lanes in args.lanes:
            for _ in range(args.repeat):
                batch(args, clients, lanes, pad)
    finally:
        for client in clients:
            client.close()


if __name__ == "__main__":
    main()
