"""Offline conversion and raw SSE checks for Qwen4 video EvalScope Chat JSONL.

Python 3.10+ and jsonschema 4.18+. From this directory, use a private workspace:
  python3 evalscope_responses.py evalscope.jsonl 1 > request.json
  python3 evalscope_responses.py evalscope.jsonl 1 public.sse private.sse

Line numbers start at 1. Send the same request.json to each authorized Responses
endpoint separately and capture the HTTP 200 event streams without headers.
This script makes no requests. Keep images, prompts and streams out of Git.
"""
import argparse
import json
from pathlib import Path
import re
import sys

from jsonschema import Draft202012Validator


def convert(row, model):
    message, = row["messages"]
    prompt, *images = message["content"]
    fmt = row["response_format"]
    if not (row["stream"] is True and message["role"] == "user" and prompt["type"] == "text"
            and images and all(p["type"] == "image_url" and set(p["image_url"]) == {"url"} for p in images)
            and fmt["type"] == "json_schema"):
        raise ValueError("Expected a streaming single-user video Chat request with JSON Schema")
    Draft202012Validator.check_schema(fmt["json_schema"]["schema"])
    content = [{"type": "input_text", "text": prompt["text"]}]
    content.extend({"type": "input_image", "image_url": p["image_url"]["url"]} for p in images)
    body = {k: row[k] for k in ("temperature", "top_p", "chat_template_kwargs", "stream")}
    body.update(model=model, max_output_tokens=row["max_tokens"], store=False,
                input=[{"role": "user", "content": content}],
                text={"format": {"type": "json_schema", **fmt["json_schema"]}})
    return body


def check_stream(body, lines):
    pieces, completed = [], []
    for line in lines:
        if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
            continue
        event = json.loads(line[5:])
        kind = event["type"]
        if kind in ("response.incomplete", "response.failed", "error"):
            raise ValueError(kind)
        if kind == "response.output_text.delta":
            pieces.append(event["delta"])
        elif kind == "response.completed":
            completed.append(event["response"])
    final, = completed
    if final["status"] != "completed" or final["model"] != body["model"]:
        raise ValueError("Unexpected final status or model")
    text = "".join(pieces)
    if not text or text != "".join(p["text"] for m in final["output"] for p in m.get("content", [])
                                   if p["type"] == "output_text"):
        raise ValueError("Missing text or inconsistent stream and final output")
    validator = Draft202012Validator(body["text"]["format"]["schema"])

    def validate(value):
        try:
            parsed = json.loads(value)
        except ValueError:
            return "invalid_json"
        return "ok" if validator.is_valid(parsed) else "invalid_schema"

    raw = validate(text)
    wrapped = re.fullmatch(r"\s*`{3}(?:json)?\s*(.*?)\s*`{3}\s*", text, re.I | re.S)
    return {"fence": "```" in text, "raw": raw,
            "unwrapped": validate(wrapped[1]) if wrapped else raw}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("line", type=int)
    parser.add_argument("streams", type=Path, nargs="*")
    parser.add_argument("--model", default="Qwen4-35B-A3B-Lite-EDL")
    args = parser.parse_args()
    with args.dataset.open("rb") as source:
        record = next((line for i, line in enumerate(source, 1) if i == args.line), None)
    if record is None:
        parser.error("Line number outside the dataset")
    request = convert(json.loads(record), args.model)
    if not args.streams:
        sys.stdout.buffer.write(json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode())
    for stream in args.streams:
        with stream.open("rb") as events:
            print(stream.name, json.dumps(check_stream(request, events)))
