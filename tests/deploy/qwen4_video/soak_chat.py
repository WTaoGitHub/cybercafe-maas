"""12-hour LAN video annotation test. Default is offline validation only. See README.md."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
import hashlib
import json
import math
from pathlib import Path
import signal
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
import uuid

from jsonschema import Draft202012Validator

from annotation import check_annotation


MODEL = "Qwen4-35B-A3B-Lite-EDL"
INTERNAL_MODEL = "qwen4-35b-a3b-ud-q4-k-xl"
DURATION = 12 * 3600


def load_windows(folder):
    windows = []
    for path in sorted(folder.glob("*.json"), key=lambda p: int(p.stem)):
        raw = path.read_bytes()
        body = json.loads(raw)
        message, = body["messages"]
        prompt, *images = message["content"]
        fmt = body["response_format"]
        schema = fmt["json_schema"]["schema"]
        if not (body["model"] in (MODEL, INTERNAL_MODEL) and body["stream"] is True
                and body["stream_options"]["include_usage"] is True
                and fmt["type"] == "json_schema" and message["role"] == "user"
                and prompt["type"] == "text" and prompt["text"] and 2 <= len(images) <= 60
                and all(i["type"] == "image_url" and i["image_url"]["url"].startswith(
                    "data:image/jpeg;base64,") for i in images)):
            raise ValueError(f"Unexpected Chat input in {path.name}")
        Draft202012Validator.check_schema(schema)
        windows.append((int(path.stem) + 1, raw, schema, len(images)))
    if len(windows) < 2:
        raise ValueError("Provide at least two numbered Chat windows")
    return windows


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_stream(response, schema, row, start):
    parts, finishes, usage = [], [], None
    for line in response:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        chunk = json.loads(data)
        if "error" in chunk:
            return "stream_error"
        if chunk["model"] != MODEL:
            return "wrong_model"
        if chunk["choices"] == []:
            usage = chunk["usage"]
            continue
        choice, = chunk["choices"]
        text = choice["delta"].get("content")
        if text:
            if not parts:
                row["first_s"] = time.monotonic() - start
            parts.append(text)
        if choice.get("finish_reason") is not None:
            finishes.append(choice["finish_reason"])
    else:
        return "missing_done"
    row["seconds"] = time.monotonic() - start
    if finishes != ["stop"] or not parts:
        return "incomplete"
    if not usage or any(type(usage.get(k)) is not int or usage[k] <= 0
                        for k in ("prompt_tokens", "completion_tokens")):
        return "invalid_usage"
    row.update(input_tokens=usage["prompt_tokens"], output_tokens=usage["completion_tokens"])
    checks = check_annotation(schema, "".join(parts))
    row.update(checks)
    if not all(checks.values()):
        return "invalid_annotation"


def post(port, key, raw, schema, row, start):
    req = Request(f"http://127.0.0.1:{port}/maas/v1/chat/completions", data=raw, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key,
        "X-Request-ID": row["client_id"]})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=135) as response:
            row.update(http=response.status, request_id=response.headers.get("X-Request-ID"))
            if response.status != 200:
                return "http_error"
            return read_stream(response, schema, row, start)
    except HTTPError as exc:
        with exc:
            row.update(http=exc.code, request_id=exc.headers.get("X-Request-ID"))
        return "http_error"


def summarize(rows, seconds):
    good = [r for r in rows if not r.get("error")]

    def p95(field):
        values = sorted(r[field] for r in good)
        return values[math.ceil(len(values) * .95) - 1] if values else None

    return dict(sent=len(rows), passed=len(good), failed=len(rows)-len(good),
                first_p95_s=p95("first_s"), latency_p95_s=p95("seconds"),
                input_tokens=sum(r["input_tokens"] for r in good),
                output_tokens=sum(r["output_tokens"] for r in good),
                windows_min=len(good)*60/seconds if seconds else None)


def phase(windows, send, out, stop, duration):
    lock = threading.Lock()
    rows = []
    seq = 0
    start = time.monotonic()

    def worker():
        nonlocal seq
        while True:
            with lock:
                now = time.monotonic()
                if stop.is_set() or (duration and now - start >= duration) or (not duration and seq >= 2):
                    return
                number, raw, schema, count = windows[seq % len(windows)]
                row = dict(seq=seq, window=number, images=count, sent=time.time(),
                           offset_s=now - start, client_id=str(uuid.uuid4()))
                seq += 1
            try:
                error = send(raw, schema, row, now)
            except Exception as exc:
                error = type(exc).__name__  # Never log response bodies or credentials.
            if error:
                row["error"] = error
                stop.set()
            row.setdefault("seconds", time.monotonic() - now)
            with lock:
                rows.append(row)
                try:
                    print(json.dumps(row), file=out, flush=True)
                except OSError:
                    stop.set()
                    raise

    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(worker) for _ in range(2)]
        for job in jobs:
            job.result()
    elapsed = time.monotonic() - start
    complete = not stop.is_set() and (elapsed >= duration if duration else seq == 2)
    result = dict(complete=complete, elapsed_s=elapsed, **summarize(rows, elapsed))
    if duration:
        result["by_start_hour"] = [
            summarize([r for r in rows if h <= r["offset_s"] < h + 3600],
                      min(3600, duration - h, elapsed - h))
            for h in range(0, min(duration, math.ceil(elapsed)), 3600)]
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path, help="Numbered Chat JSON files, zero-based")
    p.add_argument("--port", type=int, default=18830, help="Local MaaS API port")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--smoke", type=Path, help="New private result directory, two metered requests")
    modes.add_argument("--run", type=Path, help="New private result directory, warm-up plus 12 hours")
    args = p.parse_args()
    windows = load_windows(args.input)
    digest = hashlib.sha256()
    for _, raw, _, _ in windows:
        digest.update(raw)
    info = dict(model=MODEL, windows=len(windows), images=sum(w[3] for w in windows),
                sha256=digest.hexdigest(), concurrency=2, duration_s=DURATION)
    print(json.dumps(info), flush=True)
    dest = args.run or args.smoke
    if not dest:
        return
    key = getpass("MaaS key: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    if not key:
        p.error("Missing MaaS key")
    dest.mkdir(mode=0o700)
    (dest / "plan.json").write_text(json.dumps(info))
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def send(*request):
        return post(args.port, key, *request)

    for name, duration in [("warmup", 0), ("formal", DURATION)]:
        with (dest / f"{name}.jsonl").open("x") as out:
            report = phase(windows, send, out, stop, duration)
        (dest / f"{name}.json").write_text(json.dumps(report, indent=2))
        print(name, json.dumps(report), flush=True)
        if not report["complete"]:
            raise SystemExit("Stopped early. Reconcile requests before resuming.")
        if args.smoke:
            break


if __name__ == "__main__":
    main()
