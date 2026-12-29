"""Probe a Qwen4 Basalt GPUStack route with two near-limit Chat requests. See README.md."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def probe(send, context):
    def accepted(repetitions, expected=None):
        status, data = send(repetitions, 16)
        if status != 200:
            raise RuntimeError(f"Expected success, got HTTP {status}")
        count = data["usage"]["prompt_tokens"]
        if expected is not None and count != expected:
            raise ValueError(f"Expected {expected} prompt tokens, got {count}")
        choice = data["choices"][0]
        if choice["finish_reason"] != "stop" or choice["message"]["content"].strip().upper() != "OK":
            raise ValueError("Unexpected answer or finish reason")
        return count

    # In this template each additional ' hello' contributes one Qwen4 token.
    overhead = accepted(100) - 100
    target = context - 8 - 16
    repeat = target - overhead
    if repeat <= 1:
        raise ValueError("Context too short for the probe")
    with ThreadPoolExecutor(2) as pool:
        at_limit = pool.submit(accepted, repeat, target)
        below = pool.submit(accepted, repeat - 1, target - 1)
        counts = [at_limit.result(), below.result()]
    status, data = send(repeat, 17)
    if status != 400 or "exceeds the context window" not in data.get("error", {}).get("message", ""):
        raise ValueError(f"Expected context overflow, got HTTP {status}")
    return dict(context=context, prompt_tokens=counts, output_limit=16, overflow_status=status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("context", type=int, choices=(33792, 40960, 49152))
    args = parser.parse_args()
    base = os.environ["GPUSTACK_URL"].rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")):
        parser.error("Use HTTPS or a loopback GPUStack endpoint")
    key = Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()

    def send(repetitions, limit):
        text = " hello" * repetitions + "\nReply with just OK."
        body = dict(model=args.model, messages=[dict(role="user", content=text)],
                    max_tokens=limit, temperature=0, stream=False)
        request = Request(base + "/v1/chat/completions", data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            response = build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=220)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, json.load(response)

    print(json.dumps(probe(send, args.context)))


if __name__ == "__main__":
    main()
