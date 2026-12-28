"""Offline Lite-EDL Responses comparison for Q4CHAT-INC-003.

Python 3.10+, jsonschema 4.18+, private R1 package and optional EvalScope JSONL.
From this directory, pipe the request to an authorized client or a private file:
  python3 r1_request.py "$R1" 3 --mode evidence > "$PRIVATE/request.json"
  python3 r1_request.py "$R1" 2 --dataset "$JSONL" --mode schema > "$PRIVATE/request.json"

Indices start at 1. With no dataset, use the package's validation requests.
Keep requests and responses out of Git. No network calls or package code execution.
"""
import argparse
import json
from pathlib import Path
import sys

from evalscope_responses import convert


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def build(root, index, dataset, mode):
    if index < 1:
        raise ValueError("Use a one-based window or line number")
    pipeline = root / "pipeline-4070ti"
    suffix = (pipeline / "phanlink-suffix.txt").read_text(encoding="utf-8")
    if dataset is None:
        name = "phanlink.json" if index == 2 else f"group_{index:03d}.json"
        body = json.loads((root / "validation" / name).read_bytes())
        last = body["input"][0]["content"][-1]["text"]
        if not last.startswith(suffix):
            raise ValueError("Expected a trailing R1 schema prompt")
        fmt = json.loads((pipeline / "template.json").read_bytes())["text"]["format"]
        fmt["schema"] = json.loads(last[len(suffix):])
    else:
        with dataset.open("rb") as source:
            record = next((line for n, line in enumerate(source, 1) if n == index), None)
        if record is None:
            raise ValueError("Line exceeds dataset length")
        req = convert(json.loads(record), "Qwen4-35B-A3B-Lite-EDL")
        fmt = req["text"]["format"]
        content = req["input"][0]["content"]
        for image in content[1:]:
            image["detail"] = "auto"
        content.append({"type": "input_text", "text": suffix + encode(fmt["schema"])})
        body = dict(model=req["model"], input=req["input"], max_output_tokens=2048,
                    temperature=0, stream=False)
    if mode == "evidence":
        segments = fmt["schema"]["properties"]["segments"]
        for item in (segments["prefixItems"][0], segments["items"]):
            item["properties"]["evidence"].update(minItems=2, maxItems=4)
    if mode != "prompt":
        body["text"] = {"format": fmt}
    return body


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("index", type=int)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--mode", choices=("prompt", "schema", "evidence"), required=True)
    args = parser.parse_args()
    sys.stdout.buffer.write(encode(build(args.root, args.index, args.dataset, args.mode)).encode())
