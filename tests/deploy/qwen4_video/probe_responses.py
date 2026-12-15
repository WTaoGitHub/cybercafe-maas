"""Serial GPUStack Responses compatibility checks. See README.md before running."""
import argparse
import base64
from io import BytesIO
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from jsonschema import Draft202012Validator
from PIL import Image
import requests

from measure_responses import BASE_MODEL, validate

TEXT = "qwen3.5-9b-fp8"
MODELS = (TEXT, BASE_MODEL, "qwen4-35b-a3b-ud-iq4-xs")
QUESTION = "Calculate 17 + 25. Answer only with the number."
LIMIT = "List all integers from 1 to 500 in ascending order separated by commas."
SCHEMA = {"type": "object", "properties": {"answer": {"type": "integer"}},
          "required": ["answer"], "additionalProperties": False}
COLOR_SCHEMA = {"type": "object", "properties": {"color": {"type": "string", "enum": ["blue"]}},
                "required": ["color"], "additionalProperties": False}


def color_part(color):
    data = BytesIO()
    Image.new("RGB", (224, 224), color).save(data, format="JPEG")
    url = "data:image/jpeg;base64," + base64.b64encode(data.getvalue()).decode()
    return {"type": "input_image", "image_url": url}


def cases(model, window):
    yield "string", {"input": QUESTION}
    yield "messages", {"instructions": "Answer only with the number.",
                       "input": [{"role": "user", "content": [{"type": "input_text", "text": "17 + 25 = ?"}]}]}
    yield "instructions", {"instructions": "Respond only with the number 739.", "input": "Return the requested code."}
    yield "limit", {"input": LIMIT, "max_output_tokens": 16}
    if model == TEXT:
        yield "effort", {"input": QUESTION, "reasoning": {"effort": "none"}, "max_output_tokens": 64}
        return
    parts = [{"type": "input_text", "text": "Name the two colors in order. Reply as color1,color2 only."},
             color_part("blue"), color_part("red")]
    yield "images", {"input": [{"role": "user", "content": parts}]}
    yield "schema", {"input": "Return 17 + 25 in the integer field answer of a JSON object.",
                     "text": {"format": {"type": "json_schema", "name": "sum", "schema": SCHEMA, "strict": False}}}
    # Conflicting instructions exercise the enum constraint, not just valid JSON.
    yield "strict", {"input": "Return a JSON object with color set to red.",
                     "text": {"format": {"type": "json_schema", "name": "color", "schema": COLOR_SCHEMA, "strict": True}}}
    if window:
        content = window["input"][0]["content"]
        if (len(content) != 61 or content[0]["type"] != "input_text"
                or not all(p["type"] == "input_image" and p["image_url"].startswith("data:image/jpeg;base64,")
                           for p in content[1:]) or window["text"]["format"]["type"] != "json_schema"):
            raise ValueError("Expected the 60-image fixture from prepare_responses.py")
        yield "window", window


def read_stream(lines):
    events, pieces, done = [], [], False
    final = None
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            done = True
            continue
        if final is not None or done:
            raise ValueError("Unexpected data after terminal event")
        event = json.loads(data)
        kind = event["type"]
        events.append(kind)
        if kind == "response.output_text.delta":
            pieces.append(event["delta"])
        elif kind in ("response.completed", "response.incomplete"):
            final = event["response"]
            if kind != "response." + final["status"]:
                raise ValueError("Mismatched terminal status")
        elif kind in ("response.failed", "error"):
            raise ValueError("Upstream failure")
    if not final or not events or events[0] != "response.created":
        raise ValueError("Missing start or terminal event")
    return final, "".join(pieces), {"events": len(events), "deltas": len(pieces), "done": done}


def check(case, body, obj, delta):
    usage = obj["usage"]
    a, b, total = (usage[k] for k in ("input_tokens", "output_tokens", "total_tokens"))
    cached = usage["input_tokens_details"]["cached_tokens"]
    reasoning = usage["output_tokens_details"]["reasoning_tokens"]
    valid = (all(type(v) is int and 0 <= v < 2**63 for v in (a, b, total, cached, reasoning))
             and a + b == total and cached <= a and reasoning <= b)
    text = "".join(p["text"] for item in obj["output"] if item["type"] == "message"
                   for p in item["content"] if p["type"] == "output_text")
    meta = dict(status=obj["status"], inputs=a, outputs=b, total=total, cached=cached,
                reasoning=reasoning, usage_ok=valid, delta_ok=delta is None or delta == text)
    if case == "limit":
        good = (obj["status"] == "incomplete" and b == body["max_output_tokens"]
                and obj["incomplete_details"]["reason"] == "max_output_tokens")
    else:
        good = obj["status"] == "completed"
        if case == "window":
            checks = validate(body, text)
            meta.update(checks)
            good = good and all(checks.values())
        elif case in ("schema", "strict"):
            result = json.loads(text)
            schema = body["text"]["format"]["schema"]
            good = good and Draft202012Validator(schema).is_valid(result)
            if case == "schema":
                good = good and result["answer"] == 42
        elif case == "images":
            good = good and text.lower().replace(" ", "").strip().rstrip(".") == "blue,red"
        else:
            good = good and text.strip() == ("739" if case == "instructions" else "42")
            if case == "effort":
                good = good and reasoning == 0
    meta["ok"] = (good and valid and meta["delta_ok"] and obj["model"] == body["model"]
                  and obj["object"] == "response" and bool(obj["id"]))
    return meta


def probe(client, url, model, case, fields, stream, run):
    body = {"temperature": 0, "max_output_tokens": 128, **fields, "model": model, "stream": stream, "store": False}
    if case != "effort":
        body.setdefault("chat_template_kwargs", {"enable_thinking": False})
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    row = dict(model=model, case=case, stream=stream, size=len(raw), ok=False)
    headers = {"X-Request-ID": f"{run}-{model}-{case}-{int(stream)}", "Content-Type": "application/json"}
    with client.post(url, data=raw, headers=headers, stream=True, timeout=(5, 120), allow_redirects=False) as r:
        row["http"] = r.status_code
        mime = r.headers.get("Content-Type", "").split(";")[0]
        if r.status_code != 200 or mime != ("text/event-stream" if stream else "application/json"):
            return row
        try:
            if stream:
                obj, delta, stats = read_stream(r.iter_lines(chunk_size=128))
                row.update(stats)
            else:
                obj, delta = r.json(), None
            row.update(check(case, body, obj, delta))
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            row["invalid"] = type(exc).__name__
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="append", choices=MODELS)
    parser.add_argument("--window", type=Path, help="Optional private 60-image JSON fixture")
    args = parser.parse_args()
    root = os.environ["GPUSTACK_URL"].rstrip("/")
    url = urlsplit(root)
    if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path
            or not (url.scheme == "https" or (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")))):
        parser.error("Use GPUStack HTTPS or loopback origin without path or credentials")
    window = json.loads(args.window.read_bytes()) if args.window else None
    run = "responses-" + uuid4().hex[:12]
    passed = True
    with requests.Session() as client:
        client.trust_env = False
        client.headers["Authorization"] = "Bearer " + Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
        for model in args.model or MODELS:
            for case, fields in cases(model, window):
                for stream in (False, True):
                    try:
                        row = probe(client, root + "/v1/responses", model, case, fields, stream, run)
                    except requests.RequestException as exc:
                        raise SystemExit(f"{model} {case}: {type(exc).__name__}, stopped without retry") from None
                    print(json.dumps(row), flush=True)
                    passed &= row["ok"]
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
