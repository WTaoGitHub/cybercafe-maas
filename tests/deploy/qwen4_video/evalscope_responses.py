"""Offline conversion and raw SSE checks for Qwen4 video EvalScope Chat JSONL.

Python 3.10+ and jsonschema 4.18+. From this directory, use a private workspace:
  python3 evalscope_responses.py evalscope.jsonl 1 > request.json
  python3 evalscope_responses.py evalscope.jsonl 1 public.sse private.sse

For Chat Completions, add --chat to both commands to insert only the model.
Line numbers start at 1. Send the same request.json to each authorized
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


def chat_payload(record, model):
    """Insert model before the first field, preserving the original JSONL bytes."""
    row = json.loads(record)
    if not record.startswith(b"{") or "model" in row or row.get("stream") is not True:
        raise ValueError("Expected a streaming Chat object starting with { and without model")
    Draft202012Validator.check_schema(row["response_format"]["json_schema"]["schema"])
    return b'{"model":' + json.dumps(model).encode() + b',' + record[1:]


def check_chat_stream(body, lines):
    pieces, finishes = [], []
    done = False
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if done:
            raise ValueError("Unexpected data after [DONE]")
        if data == b"[DONE]":
            done = True
            continue
        chunk = json.loads(data)
        if "error" in chunk or chunk.get("model") != body["model"]:
            raise ValueError("Chat stream error or unexpected model")
        if not chunk["choices"]:
            continue
        choice, = chunk["choices"]
        pieces.append(choice["delta"].get("content") or "")
        if choice.get("finish_reason") is not None:
            finishes.append(choice["finish_reason"])
    text = "".join(pieces)
    if not done or finishes != ["stop"] or not text:
        raise ValueError("Missing or incomplete Chat output")
    return check_text(body["response_format"]["json_schema"]["schema"], text)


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
    return check_text(body["text"]["format"]["schema"], text)


def check_text(schema, text):
    validator = Draft202012Validator(schema)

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
    parser.add_argument("--chat", action="store_true", help="Use the original Chat request and Chat SSE")
    args = parser.parse_args()
    with args.dataset.open("rb") as source:
        record = next((line for i, line in enumerate(source, 1) if i == args.line), None)
    if record is None:
        parser.error("Line number outside the dataset")
    if args.chat:
        payload = chat_payload(record, args.model)
        check = check_chat_stream
    else:
        request = convert(json.loads(record), args.model)
        payload = json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        check = check_stream
    if not args.streams:
        sys.stdout.buffer.write(payload)
    else:
        request = json.loads(payload)
    for stream in args.streams:
        with stream.open("rb") as events:
            print(stream.name, json.dumps(check(request, events)))
