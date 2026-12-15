"""Serial Q4_K_XL count controls on GPUStack. Keep the output JSONL private."""
import argparse
import base64
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import random
import time
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont
import requests

MODEL = "qwen4-35b-a3b-ud-q4-k-xl"
QUESTION = "How many images are attached?"
EXPLICIT = ("Count the attached image entries, not the distinct scenes. "
            "Count each entry once even if several images look identical. How many entries are there?")
JSON_QUESTION = QUESTION + ' Reply with a JSON object containing just the integer field "images".'
FORMAT = {"type": "json_schema", "name": "count", "strict": True,
          "schema": {"type": "object", "properties": {"images": {"type": "integer"}},
                     "required": ["images"], "additionalProperties": False}}
STARTS = (1, 7, 13, 19, 25, 31)


def cases(suite):
    if suite == "schema":
        for start in STARTS:
            for name in ("recheck", "relaxed", "json_prompt", "json_prompt_schema"):
                yield name, [start, start + 1]
            if start in (1, 13, 25):
                yield "plain", [start]
                yield "plain", [start, start + 1, start + 2]
        return
    if suite == "format":
        for start in STARTS:
            for offsets in ([0, 0], [0, 1], [0, 24]):
                yield "plain", [start + n for n in offsets]
            yield "same_label", [start, start + 1]
            yield "numbered_copy", [start, start]
            if start in (1, 13, 25):
                yield "numbered", [start]
                yield "numbered", [start, start + 1, start + 2]
        return
    if suite == "controls":
        for start in STARTS:
            for name in ("explicit", "separator"):
                for offsets in ([0, 0], [0, 1]):
                    yield name, [start + n for n in offsets]
                if start in (1, 13, 25):
                    yield name, [start]
                    yield name, [start, start + 1, start + 2]
            yield "seed", [1, 2]
        return
    for start in STARTS:
        for name, offsets in (("single", [0]), ("duplicate", [0, 0]), ("adjacent", [0, 1]),
                              ("distant", [0, 24]), ("reencoded", [0, 1]),
                              ("numbered", [0, 1]), ("triple", [0, 1, 2])):
            yield name, [start + i for i in offsets]
    for _ in range(5):
        yield "repeat", [1, 2]


def jpeg(path, name, index, font):
    if name not in ("numbered", "same_label", "numbered_copy", "reencoded"):
        return path.read_bytes()
    with Image.open(path) as image:
        if name != "reencoded":
            # Place the ID in the top padding. Never give away the count via 1/N.
            ImageDraw.Draw(image).text((10, 0), f"Frame {index:03d}", fill="white",
                                       font=ImageFont.truetype(str(font), 26))
        out = BytesIO()
        image.save(out, "JPEG", quality=95)
        return out.getvalue()


def payload(name, images, stream):
    prompt = {"explicit": EXPLICIT, "json_prompt": JSON_QUESTION, "json_prompt_schema": JSON_QUESTION}
    parts = [{"type": "input_text", "text": prompt.get(name, QUESTION)}]
    for image in images:
        if name == "separator":
            parts.append({"type": "input_text", "text": "\nImage:\n"})
        url = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
        parts.append({"type": "input_image", "image_url": url})
    body = dict(model=MODEL, input=[{"role": "user", "content": parts}], stream=stream,
                temperature=0, max_output_tokens=64, store=False,
                chat_template_kwargs={"enable_thinking": False})
    if name not in ("plain", "json_prompt"):
        body["text"] = {"format": dict(FORMAT, strict=name != "relaxed")}
    if name == "seed":
        body["seed"] = 42
    return body


def read_result(response, stream):
    if not stream:
        return response.json(), None
    final, pieces = None, []
    for line in response.iter_lines(chunk_size=128):
        if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
            continue
        frame = json.loads(line[5:])
        if frame["type"] == "response.output_text.delta":
            pieces.append(frame["delta"])
        elif frame["type"] in ("response.completed", "response.failed", "response.incomplete"):
            if final is not None:
                raise ValueError("Duplicate terminal event")
            final = frame["response"]
    if final is None:
        raise ValueError("Missing terminal event")
    return final, pieces


def answer(text):
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if isinstance(obj, dict) and set(obj) == {"images"} and type(obj["images"]) is int:
        return obj["images"]
    return None


def execute(client, endpoint, body, row):
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    row["payload_sha256"] = sha256(raw).hexdigest()
    headers = {"X-Request-ID": row["request"], "Content-Type": "application/json"}
    with client.post(endpoint, headers=headers, data=raw, timeout=(5, 90),
                     stream=True, allow_redirects=False) as response:
        row["http"] = response.status_code
        if response.status_code != 200:
            raise ValueError("Unexpected HTTP status")
        result, pieces = read_result(response, row["stream"])
    text = "".join(p["text"] for msg in result["output"] if msg["type"] == "message"
                   for p in msg["content"] if p["type"] == "output_text")
    row.update(raw_answer=text, deltas=pieces, status=result["status"], usage=result.get("usage"),
               count=answer(text), delta_ok=pieces is None or "".join(pieces) == text)
    if result["model"] != MODEL or result["status"] not in ("completed", "incomplete") or not row["delta_ok"]:
        raise ValueError("Invalid response")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frames", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--suite", choices=("base", "controls", "format", "schema"), default="base")
    parser.add_argument("--font", type=Path, default="/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    args = parser.parse_args()
    root = os.environ["GPUSTACK_URL"].rstrip("/")
    url = urlsplit(root)
    if (not url.hostname or url.username is not None or url.password is not None or url.path
            or url.query or url.fragment or not (url.scheme == "https" or
                (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")))):
        parser.error("Use GPUStack HTTPS or a loopback origin")
    jobs = [(name, ids, stream) for name, ids in cases(args.suite) for stream in (False, True)]
    random.Random(136).shuffle(jobs)
    totals = Counter()
    with requests.Session() as client, args.output.open("x", encoding="utf-8") as out:
        os.fchmod(out.fileno(), 0o600)
        client.trust_env = False
        client.headers["Authorization"] = "Bearer " + Path(os.environ["GPUSTACK_KEY_FILE"]).read_text().strip()
        for i, (name, ids, stream) in enumerate(jobs, 1):
            labels = ([ids[0]] * len(ids) if name == "same_label" else
                      [ids[0], ids[0] + 1] if name == "numbered_copy" else ids)
            images = [jpeg(args.frames / f"{n:03d}.jpg", name, label, args.font)
                      for n, label in zip(ids, labels)]
            body = payload(name, images, stream)
            row = dict(request=f"{args.output.stem}-{i:03d}", case=name, indices=ids,
                       expected=len(ids), stream=stream, image_sha256=[sha256(b).hexdigest() for b in images])
            start = time.monotonic()
            try:
                execute(client, root + "/v1/responses", body, row)
            except Exception as exc:
                row["error"] = type(exc).__name__
                raise SystemExit(f"Stopped at {i}: {row['error']}") from None
            finally:
                row["elapsed_s"] = round(time.monotonic() - start, 4)
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
            totals[(name, row["count"])] += 1
    print(len(jobs), totals)


if __name__ == "__main__":
    main()
