"""Timed Qwen4 Chat load test. Default: check local inputs without sending requests."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
import hashlib
import json
import math
from pathlib import Path
import re
import signal
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
import uuid

from soak_report import render_report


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
        if not (body["model"] in (MODEL, INTERNAL_MODEL) and body["stream"] is True
                and body["stream_options"]["include_usage"] is True
                and fmt["type"] == "json_schema" and isinstance(fmt["json_schema"]["schema"], dict)
                and message["role"] == "user"
                and prompt["type"] == "text" and prompt["text"] and 2 <= len(images) <= 60
                and all(i["type"] == "image_url" and i["image_url"]["url"].startswith(
                    "data:image/jpeg;base64,") for i in images)):
            raise ValueError(f"Unexpected Chat input in {path.name}")
        windows.append((int(path.stem) + 1, raw, len(images)))
    if len(windows) < 2:
        raise ValueError("Provide at least two numbered Chat windows")
    return windows


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_stream(response, row, start, expected_model=MODEL):
    finishes, usage = [], None
    for line in response:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        chunk = json.loads(data)
        if "error" in chunk:
            return "stream_error"
        if chunk["model"] != expected_model:
            return "wrong_model"
        if chunk["choices"] == []:
            usage = chunk["usage"]
            continue
        choice, = chunk["choices"]
        if "first_s" not in row and choice["delta"].get("content"):
            row["first_s"] = time.monotonic() - start
        if choice.get("finish_reason") is not None:
            finishes.append(choice["finish_reason"])
    else:
        return "missing_done"
    row["seconds"] = time.monotonic() - start
    if finishes not in (["stop"], ["length"]):
        return "incomplete"
    if (not isinstance(usage, dict)
            or type(usage.get("prompt_tokens")) is not int or usage["prompt_tokens"] <= 0
            or type(usage.get("completion_tokens")) is not int or usage["completion_tokens"] < 0):
        return "invalid_usage"
    row.update(finish_reason=finishes[0], input_tokens=usage["prompt_tokens"],
               output_tokens=usage["completion_tokens"])


def post(endpoint, key, raw, row, start, expected_model):
    req = Request(endpoint, data=raw, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key,
        "X-Request-ID": row["client_id"]})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=135) as response:
            row.update(http=response.status, request_id=response.headers.get("X-Request-ID"))
            if response.status != 200:
                return "http_error"
            return read_stream(response, row, start, expected_model)
    except HTTPError as exc:
        with exc:
            row.update(http=exc.code, request_id=exc.headers.get("X-Request-ID"))
        return "http_error"


def summarize(rows, seconds):
    good = [r for r in rows if not r.get("error")]

    def p95(field):
        values = sorted(r[field] for r in good if field in r)
        return values[math.ceil(len(values) * .95) - 1] if values else None

    errors = Counter(f"HTTP {r['http']}" if r["error"] == "http_error" else r["error"]
                     for r in rows if r.get("error"))
    return dict(elapsed_s=seconds, errors=dict(errors), sent=len(rows), passed=len(good), failed=len(rows)-len(good),
                no_content=sum("first_s" not in r for r in good),
                length_stops=sum(r.get("finish_reason") == "length" for r in good),
                first_p95_s=p95("first_s"), latency_p95_s=p95("seconds"),
                input_tokens=sum(r["input_tokens"] for r in good),
                output_tokens=sum(r["output_tokens"] for r in good),
                windows_min=len(good)*60/seconds if seconds else None)


def phase(windows, send, out, stop, duration, concurrency=2):
    lock = threading.Lock()
    rows = []
    seq = 0
    started_at = time.time()
    start = time.monotonic()

    def worker():
        nonlocal seq
        while True:
            with lock:
                now = time.monotonic()
                if stop.is_set() or (duration and now - start >= duration):
                    return
                number, raw, count = windows[seq % len(windows)]
                row = dict(seq=seq, window=number, images=count, sent=time.time(),
                           offset_s=now - start, client_id=str(uuid.uuid4()))
                seq += 1
            try:
                error = send(raw, row, now)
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
            if not duration:
                return

    with ThreadPoolExecutor(concurrency) as pool:
        try:
            jobs = [pool.submit(worker) for _ in range(concurrency)]
            for job in jobs:
                job.result()
        except Exception:
            # Stop existing workers if the executor cannot start all clients.
            stop.set()
            raise
    elapsed = time.monotonic() - start
    complete = not stop.is_set() and (elapsed >= duration if duration else seq == concurrency)
    result = dict(complete=complete, started_at=started_at, **summarize(rows, elapsed))
    if duration:
        result["by_start_hour"] = [
            summarize([r for r in rows if h <= r["offset_s"] < h + 3600],
                      min(3600, duration - h, elapsed - h))
            for h in range(0, min(duration, math.ceil(elapsed)), 3600)]
    return result


def parse_duration(value):
    match = re.fullmatch(r"([0-9]+)([smh]?)", value.lower())
    if not match or int(match[1]) == 0:
        raise argparse.ArgumentTypeError("Use a positive duration such as 90, 90s, 30m or 12h")
    return int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600}[match[2]]


def chat_base(value):
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise argparse.ArgumentTypeError("Invalid Chat host or port") from None
    if (not url.hostname or url.username is not None or port == 0 or url.netloc.endswith(":")
            or not value.isascii() or re.search(r"[\x00-\x20\x7f?#%\\]", value)):
        raise argparse.ArgumentTypeError("Use a Chat base URL without credentials, query or fragment")
    local = url.hostname in ("localhost", "127.0.0.1", "::1") or url.netloc == "maas-service:18831"
    if url.scheme != "https" and not (url.scheme == "http" and local):
        raise argparse.ArgumentTypeError("Use HTTPS outside loopback or the local MaaS bridge")
    # A bare root is the original MaaS CLI contract. Explicit API prefixes win.
    path = (url.path.rstrip("/") or "/maas/v1").removesuffix("/chat/completions")
    if not path.endswith("/v1") or any(
            part in (".", "..") or not re.fullmatch(r"[\w.~-]+", part)
            for part in path[1:].split("/")):
        raise argparse.ArgumentTypeError("Use a MaaS root or an API base ending in /v1")
    return f"{url.scheme}://{url.netloc}{path}"


def with_model(raw, model):
    body = json.loads(raw)
    body["model"] = model
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", nargs="?", type=Path, default=Path(__file__).resolve().parent / "input",
                   help="Numbered Chat JSON files (default: input beside this script)")
    p.add_argument("-c", "--concurrency", type=int, default=2,
                   help="Number of concurrent clients, also the warm-up request count (default: 2)")
    p.add_argument("-d", "--duration", type=parse_duration,
                   help="Formal run duration in seconds or with s/m/h suffix (default: 12h)")
    address = p.add_mutually_exclusive_group()
    address.add_argument("--port", type=int, default=18830, help="Loopback MaaS API port")
    address.add_argument("--base-url", type=chat_base,
                         help="Gateway API base including /v1. A bare root uses /maas/v1")
    p.add_argument("--model", help=f"Gateway request and response model ID (default: {MODEL})")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--smoke", type=Path, help="New result directory, one request per client")
    modes.add_argument("--run", type=Path, help="New result directory, warm-up plus timed load")
    args = p.parse_args()
    if args.smoke and args.duration is not None:
        p.error("--duration only applies to timed runs, not --smoke")
    duration_s = 0 if args.smoke else (args.duration or DURATION)
    if args.concurrency < 1:
        p.error("--concurrency must be a positive integer")
    if not 1 <= args.port <= 65535:
        p.error("--port must be between 1 and 65535")
    base = args.base_url or f"http://127.0.0.1:{args.port}/maas/v1"
    endpoint = base + "/chat/completions"
    maas = base.endswith("/maas/v1")
    if args.model is not None and (not args.model.isprintable() or not re.fullmatch(r"\S+", args.model)):
        p.error("--model must be a non-empty model ID without whitespace")
    model = args.model or MODEL
    try:
        windows = load_windows(args.input)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        p.error(f"Check input directory and Chat request files ({type(exc).__name__})")
    digest = hashlib.sha256()
    for _, raw, _ in windows:
        digest.update(raw)
    info = dict(model=model, api="MaaS" if maas else "Gateway",
                windows=len(windows), images=sum(w[2] for w in windows),
                sha256=digest.hexdigest(), concurrency=args.concurrency, duration_s=duration_s)
    print(json.dumps(info), flush=True)
    dest = args.run or args.smoke
    if not dest:
        return
    if dest.exists() or not dest.parent.is_dir():
        p.error("Choose a new result directory under an existing parent")
    key = getpass("API key: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    if not key:
        p.error("Missing API key")
    # Keep the digest tied to the original dataset. Prepare once, outside timed requests.
    if not maas or args.model:
        windows = [(n, with_model(raw, model), count) for n, raw, count in windows]
    dest.mkdir(mode=0o700)
    (dest / "plan.json").write_text(json.dumps(info))
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    def send(*request):
        return post(endpoint, key, *request, expected_model=model)

    reports = {}
    for name, duration in [("warmup", 0), ("formal", duration_s)]:
        with (dest / f"{name}.jsonl").open("x") as out:
            report = phase(windows, send, out, stop, duration, args.concurrency)
        (dest / f"{name}.json").write_text(json.dumps(report, indent=2))
        print(name, json.dumps(report), flush=True)
        reports[name] = report
        if args.smoke or not report["complete"]:
            break

    path = dest / "report.html"
    path.write_text(render_report(info, reports), encoding="utf-8")
    print(f"Report: {path}", flush=True)
    if not report["complete"]:
        raise SystemExit("Stopped early. Reconcile requests before resuming.")


if __name__ == "__main__":
    main()
