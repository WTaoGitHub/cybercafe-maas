"""Make a 500-page A4 raster-only photo PDF, 96–100 MB (decimal).

Usage: python make_photo_scan_500.py OUTPUT.pdf --seeds DIRECTORY
Requires Pillow and ReportLab. Supply the four original PNGs from
https://raw.githubusercontent.com/scikit-image/scikit-image/v0.24.0/skimage/data/
in DIRECTORY. The files are verified before use. Photo credits and rights:
NASA (astronaut, public domain), Lav Varshney (camera, CC0), Stefan van der Walt
(chelsea, CC0), Rachel Michetti (coffee, CC0). See
https://scikit-image.org/docs/stable/api/skimage.data.html for attribution.

Each page has unique rasterized RECORD/CHECK markers and two photographic
panels cropped from these four original scenes. JPEG quality targets the size
boundary using visible image content. There is no invisible padding or text
layer. The 500 pages test image transport, page ordering and reconstruction;
they are not 500 independent source photographs.
"""
import argparse
import hashlib
import io
import json
import random
from pathlib import Path

import reportlab
from PIL import Image, ImageDraw, ImageFont, ImageOps
from reportlab import rl_config
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


HASHES = {
    "astronaut.png": "88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5",
    "camera.png": "b0793d2adda0fa6ae899c03989482bff9a42d3d5690fc7e3648f2795d730c23a",
    "chelsea.png": "596aa1e7cb875eb79f437e310381d26b338a81c2da23439704a73c4651e8c4bb",
    "coffee.png": "cc02f8ca188b167c775a7101b5d767d1e71792cf762c33d6fa15a4599b5a8de7",
}
PAGE_COUNT = 500


def read_photos(directory):
    photos = []
    for name, expected in HASHES.items():
        data = (directory / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"Seed photo differs from pinned public source: {name}")
        with Image.open(io.BytesIO(data)) as img:
            photos.append(img.convert("RGB"))
    return photos


def scan_page(number, photos, font):
    page = Image.new("RGB", (1000, 1414), (250, 249, 246))
    draw = ImageDraw.Draw(page)
    draw.text((45, 33), f"RECORD {number:03}", fill="#161616", font=font)
    draw.text((550, 33), f"CHECK {(691 * number + 1973) % 10000:04}", fill="#161616", font=font)
    draw.line((45, 117, 955, 117), fill="#363636", width=2)
    randomizer = random.Random(20261203 + number)
    upper = (number - 1) % len(photos)
    lower = (upper + 1 + (number // len(photos)) % (len(photos) - 1)) % len(photos)
    for source, top in ((photos[upper], 140), (photos[lower], 760)):
        width, height = source.size
        left, right = (int(width * randomizer.uniform(0, .14)) for _ in range(2))
        above, below = (int(height * randomizer.uniform(0, .11)) for _ in range(2))
        cropped = source.crop((left, above, width - right, height - below))
        with cropped, ImageOps.fit(cropped, (910, 590), method=Image.Resampling.LANCZOS) as panel:
            page.paste(panel, (45, top))
    return page


def encode_near(image, target):
    # The search changes actual JPEG quantization and never pads the PDF.
    low, high = 30, 100
    best = None
    while low <= high:
        quality = (low + high) // 2
        with io.BytesIO() as buffer:
            image.save(buffer, format="JPEG", quality=quality, subsampling=2)
            data = buffer.getvalue()
        if best is None or abs(len(data) - target) < abs(len(best) - target):
            best = data
        if len(data) < target:
            low = quality + 1
        else:
            high = quality - 1
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seeds", type=Path, required=True)
    args = parser.parse_args()
    photos = read_photos(args.seeds)
    font = ImageFont.truetype(str(Path(reportlab.__file__).parent / "fonts" / "VeraBd.ttf"), 52)
    rl_config.useA85 = 0
    jpeg_bytes = 0
    with args.output.open("xb") as output:
        document = Canvas(output, pagesize=A4, invariant=True, pageCompression=1)
        document.setTitle("Photo-scan page-order probe")
        for number in range(1, PAGE_COUNT + 1):
            target = (98_000_000 - jpeg_bytes) // (PAGE_COUNT - number + 1)
            with scan_page(number, photos, font) as page:
                jpeg = encode_near(page, target)
            jpeg_bytes += len(jpeg)
            with io.BytesIO(jpeg) as buffer:
                document.drawImage(ImageReader(buffer), 0, 0, *A4)
            document.showPage()
        document.save()
    size = args.output.stat().st_size
    if not 96_000_000 <= size <= 100_000_000:
        raise ValueError(f"Generated PDF outside fixture size range: {size} bytes")
    print(json.dumps({"pages": PAGE_COUNT, "jpeg_bytes": jpeg_bytes, "pdf_bytes": size,
                      "pdf_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__ == "__main__":
    main()
