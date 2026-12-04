"""Count the unsplit prompt for synthetic Unlimited-OCR-2 request fixtures.

Install fastokens==0.3.2 and Pillow==12.3.0 in a local test environment. Use
tokenizer.json from Baidu's fixed Unlimited-OCR-2 model revision
0480966938291445591f69f08a13b041c073a96a on Hugging Face. The script verifies
the tokenizer digest.

    python -B tests/maas/fixtures/count_unlimited_ocr_input.py \
        --tokenizer /path/to/tokenizer.json PROBE_DIR/scale-*.json

Each input JSON yields one JSON line. The counting rules mirror the
unlimited-ocr chat template and visual slot expansion from the SGLang dev13
wheel pinned in deploy/unlimited-ocr-2/Dockerfile. This fixture accepts the
MaaS PDF prompt with inline PNGs and crop_mode=true. It counts one unsplit
logical prompt and does not generate a receipt or send a network request.
"""
import argparse
import base64
from hashlib import sha256
from io import BytesIO
import json
from math import prod
from pathlib import Path

from fastokens import Tokenizer
from PIL import Image

TOKENIZER_SHA256 = "c55c165e32c5a67830362a53e1f548c8930dcc8469efa30ff3252a982799c589"
TILE_SIZE = 640
TILE_GRIDS = sorted({
    (columns, rows)
    for limit in range(2, 17)
    for columns in range(1, limit + 1)
    for rows in range(1, limit + 1)
    if 2 <= columns * rows <= 16
}, key=prod)


def tile_grid(width, height):
    """Follow dynamic_preprocess and find_closest_aspect_ratio in the pinned wheel."""
    if width <= TILE_SIZE and height <= TILE_SIZE:
        return (1, 1)

    aspect_ratio = width / height
    area = width * height
    best_difference = float("inf")
    best_grid = (1, 1)
    for columns, rows in TILE_GRIDS:
        difference = abs(aspect_ratio - columns / rows)
        if difference < best_difference or (
            difference == best_difference
            and area > 0.5 * TILE_SIZE**2 * columns * rows
        ):
            best_difference = difference
            best_grid = (columns, rows)
    return best_grid


def page_tokens(data_url):
    prefix, separator, encoded = data_url.partition(",")
    if not separator or prefix != "data:image/png;base64":
        raise ValueError("expected an inline PNG data URL")
    pixels = base64.b64decode(encoded, validate=True)
    with Image.open(BytesIO(pixels)) as image:
        width, height = image.size

    columns, rows = tile_grid(width, height)
    # The 16 × 16 global view includes row separators and an end separator.
    count = 16 * 17 + 1
    if columns != 1 or rows != 1:
        # Each 640-pixel local tile contributes a 10 × 10 visual grid, plus row separators.
        count += (10 * columns + 1) * (10 * rows)
    return {
        "width": width,
        "height": height,
        "image_sha256": sha256(pixels).hexdigest(),
        "tile_grid": [columns, rows],
        "image_tokens": count,
    }


def count_request(path, tokenizer):
    raw = path.read_bytes()
    body = json.loads(raw)
    message, = body["messages"]
    *images, instruction = message["content"]
    images_config = body["images_config"]
    if (
        message["role"] != "user" or not images
        or set(images_config) != {"crop_mode"} or images_config["crop_mode"] is not True
        or any(part["type"] != "image_url" for part in images)
        or instruction != {"type": "text", "text": "<PAGE><image>" * len(images) + "Multi page parsing."}
    ):
        raise ValueError("expected the MaaS document prompt and image configuration")

    # The named SGLang conversation template leaves this prompt intact. The
    # processor inserts one BOS and removes the EOS again for inference.
    text_splits = instruction["text"].split("<image>")
    non_image_tokens = 1 + sum(
        len(tokenizer.encode(part, add_special_tokens=False).ids) for part in text_splits
    )
    pages = [page_tokens(part["image_url"]["url"]) for part in images]
    image_tokens = sum(page["image_tokens"] for page in pages)
    return {
        "payload": path.name,
        "request_sha256": sha256(raw).hexdigest(),
        "crop_mode": True,
        "page_count": len(pages),
        "logical_prompt_tokens": image_tokens + non_image_tokens,
        "image_tokens": image_tokens,
        "non_image_tokens": non_image_tokens,
        "pages": pages,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("payloads", type=Path, nargs="+")
    args = parser.parse_args()
    if sha256(args.tokenizer.read_bytes()).hexdigest() != TOKENIZER_SHA256:
        parser.error("tokenizer.json does not match the pinned model revision")
    tokenizer = Tokenizer.from_file(str(args.tokenizer))
    if (
        tokenizer.encode("<PAGE>", add_special_tokens=False).ids != [128827]
        or tokenizer.encode("Multi page parsing.", add_special_tokens=False).ids != [37460, 4366, 76466, 16]
    ):
        parser.error("tokenizer does not reproduce the pinned page marker and instruction")
    for payload in args.payloads:
        print(json.dumps(count_request(payload, tokenizer)))


if __name__ == "__main__":
    main()
