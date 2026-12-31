"""Replay labeled synthetic tickets on GPUStack. See the adjacent README."""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

MAAS = Path(__file__).resolve().parents[2] / "maas"
sys.path.insert(0, str(MAAS))
from benchmark_public_chat import ticket_for_sample

ROUTES = {
    "ada_fp8": "qwen3.5-9b-fp8",
    "bw_fp8": "qwen3.5-9b-nyamkhuu-fp8-5070",
    "bw_nvfp4": "qwen3.5-9b-redhat-nvfp4-5070",
}


def extraction():
    for i in range(32):
        prompt, answer = ticket_for_sample(i, None, 10, True)
        yield f"copy-{i:02}", prompt, answer


def score(expected, text, finish):
    if finish != "stop":
        return "truncated" if finish == "length" else "incomplete"
    normalized = " ".join(text.split())
    if not normalized:
        return "empty"
    return "correct" if normalized == expected else "wrong"


def ask(client, route, case):
    ident, prompt, expected = case
    body = dict(model=ROUTES[route], temperature=0, max_tokens=256, stream=False,
                chat_template_kwargs={"enable_thinking": False},
                messages=[{"role": "user", "content": prompt}])
    result = dict(route=route, case=ident)
    try:
        response = client.post("/v1/chat/completions", json=body)
        result["http"] = response.status_code
        if response.status_code != 200:
            return dict(result, status="http_error")
        data = response.json()
        if data["model"] != ROUTES[route]:
            return dict(result, status="route_mismatch")
        c = data["choices"][0]
        msg = c["message"]
        text = msg.get("content") or ""
        status = score(expected, text, c["finish_reason"])
        if msg.get("reasoning_content") or msg.get("reasoning") or "<think>" in text:
            status = "unexpected_reasoning"
        return dict(result, status=status, text=text, finish=c["finish_reason"],
                    prompt_tokens=data["usage"]["prompt_tokens"],
                    completion_tokens=data["usage"]["completion_tokens"])
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        return dict(result, status="error", error=type(exc).__name__)


def run(client, cases, path, lanes=2):
    cases = list(cases)
    assert len({case[0] for case in cases}) == len(cases)
    with path.open("x", encoding="utf-8") as out, ThreadPoolExecutor(len(ROUTES) * lanes) as pool:
        for i in range(0, len(cases), lanes):
            jobs = [pool.submit(ask, client, r, c) for c in cases[i:i+lanes] for r in ROUTES]
            for job in jobs:
                row = job.result()
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                print(row["case"], row["route"], row["status"], flush=True)
                if row["status"] in {"http_error", "route_mismatch", "error"}:
                    raise RuntimeError("Check route and transport before continuing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--suite", choices=["copy", "zh"], required=True)
    parser.add_argument("--lanes", type=int, choices=[1, 2], default=2)
    args = parser.parse_args()
    if args.suite == "copy":
        cases = extraction()
    else:
        from tickets import chinese
        cases = chinese()
    key = args.key_file.read_text().strip()
    with httpx.Client(base_url="http://127.0.0.1:18080", trust_env=False, timeout=90,
                      headers={"Authorization": "Bearer " + key}) as client:
        run(client, cases, args.output, args.lanes)
