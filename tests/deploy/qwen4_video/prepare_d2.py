"""Prepare and verify the 60-frame Qwen4 D2 soak payloads. See README.md."""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path

from PIL import Image, ImageOps

from measure_responses import BASE_MODEL, verify_150


def prepare(folder, dest):
    verify_150(folder)
    dest.mkdir(mode=0o700)
    manifest = []
    for index in range(150):
        body = json.loads((folder / f"{index}.json").read_bytes())
        content = body["input"][0]["content"]
        if len(content) != 61:
            continue
        if body["model"] != BASE_MODEL or content[0]["type"] != "input_text":
            raise ValueError("Unexpected route or prompt")
        size = 0
        for item in content[1:]:
            prefix, data = item["image_url"].split(",", 1)
            if prefix != "data:image/jpeg;base64" or item["type"] != "input_image":
                raise ValueError("Expected an embedded JPEG")
            with Image.open(io.BytesIO(base64.b64decode(data, validate=True))) as frame:
                if frame.size != (768, 504):
                    raise ValueError("Unexpected frame size")
                result = ImageOps.pad(frame.convert("RGB"), (1024, 736),
                                      method=Image.Resampling.LANCZOS, color="black")
                buf = io.BytesIO()
                result.save(buf, "JPEG", quality=85, subsampling=2)
            size += buf.tell()
            item["image_url"] = prefix + "," + base64.b64encode(buf.getvalue()).decode("ascii")
        body["max_output_tokens"] = 3072
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        if size > 10 * 2**20 or len(raw) > 20 * 2**20:
            raise ValueError(f"Window {index + 1} exceeds request size limits")
        (dest / f"{index}.json").write_bytes(raw)
        manifest.append(dict(window=index + 1, image_bytes=size, body_bytes=len(raw),
                             sha256=hashlib.sha256(raw).hexdigest()))
    if len(manifest) != 68:
        raise ValueError("Expected 68 complete windows")
    (dest / "manifest.json").write_text(json.dumps(manifest))
    print("Prepared", len(manifest), "windows, max JPEG bytes", max(x["image_bytes"] for x in manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.input, args.output)
