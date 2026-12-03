"""Create two visually identical synthetic 500-page PDF fixtures near 50/90 MB.

Run from the project root with ReportLab and Pillow installed:
  python -B make_matrix_500.py OUT --font /path/to/chinese-truetype.ttf

Input sizes differ by lossless compression of visible synthetic gray images.
No page contents are used as padding. OCR truth is shared between both PDFs.
"""
import argparse
import hashlib
import json
from pathlib import Path
import zlib

from PIL import Image
from reportlab import rl_config
from reportlab.lib.pagesizes import A3, A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from make_dense_zh_500 import draw_table, paragraphs, table_truth


PAGE_COUNT = 500
IMAGE_WIDTH, IMAGE_HEIGHT = 426, 418
SIZES = {"A4": A4, "A3": A3}


def source_image(page):
    # One deterministic synthetic instrument image with three visible gray bands.
    entropy = hashlib.shake_256(f"uocr-document-matrix-v1/{page}".encode()).digest(
        IMAGE_WIDTH * IMAGE_HEIGHT)
    levels = 12 if page % 3 == 0 else 14
    palettes = [
        bytes(start + (value % levels) * 9 for value in range(256))
        for start in (30, 60, 90)
    ]
    width = IMAGE_WIDTH
    return b"".join(entropy[i:i + width].translate(palettes[(i // width // 139) % 3])
                    for i in range(0, len(entropy), width))


def page_truth(page):
    position = (page - 1) % 24
    dense = position < 6
    size = "A4" if position < 3 or 6 <= position < 15 else "A3"
    table = table_truth(page) if dense else {
        "id": None, "continuation": False, "crosses_page_break": False, "rows": [],
    }
    if dense and position in (0, 5):
        # Only pages 3/4 of each cycle share a source table. On page 6 the
        # following page has a different layout and should stay independent.
        table = {**table, "id": f"T{page:03d}", "continuation": False,
                 "crosses_page_break": False}
    return {
        "number": page, "marker": f"RECORD {page:03d}",
        "check": f"CHECK {(691 * page + 1973) % 10000:04d}",
        "size": size, "density": "dense" if dense else "sparse", "table": table,
        "body": [text for _, text in paragraphs(page)[:2]] if dense else [],
    }


def draw_image(document, pixels, x, y, extent, compressed):
    with Image.frombytes("L", (IMAGE_WIDTH, IMAGE_HEIGHT), pixels) as image:
        document.drawImage(ImageReader(image), x, y, width=extent,
                           height=extent * IMAGE_HEIGHT / IMAGE_WIDTH)
    name = document._doc.getXObjectName(document._formsinuse[-1])
    obj = document._doc.idToObject[name]
    assert obj.colorSpace == "DeviceGray"
    obj._filters = ("FlateDecode",) if compressed else ()
    obj.streamContent = zlib.compress(pixels) if compressed else pixels


def draw_page(doc, info, pixels, compressed):
    width, height = SIZES[info["size"]]
    doc.setPageSize((width, height))
    table = info["table"]
    doc.setFillColorRGB(.08, .1, .12)
    doc.setFont("Helvetica-Bold", 16)
    doc.drawString(42, height - 39, info["marker"])
    doc.drawRightString(width - 43, height - 39, info["check"])
    if not table["rows"]:
        draw_image(doc, pixels, 42, height - 390, min(270, width - 84), compressed)
        return
    doc.setFont("CJK", 16)
    doc.drawString(42, height - 70, "水环境断面观测报告")
    if table["continuation"]:
        draw_table(doc, table, height - 100)
    y = height - (215 if table["continuation"] else 105)
    doc.setFont("CJK", 9)
    for body in info["body"]:
        for index in range(0, len(body), 46):
            doc.drawString(42, y, body[index:index + 46])
            y -= 13
        y -= 8
    draw_image(doc, pixels, 42, y - 150, 142, compressed)
    if not table["continuation"]:
        draw_table(doc, table, 120)


def make(output, font):
    rl_config.useA85 = 0
    pdfmetrics.registerFont(TTFont("CJK", str(font)))
    if missing := {char for n in (1, 2, 3, 4, 5, 6, 25, 26, 27, 28, 29, 30)
                   for text in page_truth(n)["body"] for char in text
                   if ord(char) not in pdfmetrics.getFont("CJK").face.charWidths}:
        raise ValueError(f"The CJK font does not cover all sampled text: {''.join(sorted(missing))}")
    files = [output / name for name in ("pdf-50mb.pdf", "pdf-90mb.pdf")]
    truth = output / "truth.json"
    manifest = output / "inputs.json"
    if any(path.exists() for path in (*files, truth, manifest)):
        raise FileExistsError("Expected a fresh output directory")
    pages = [page_truth(n) for n in range(1, PAGE_COUNT + 1)]
    with files[0].open("xb") as small_out, files[1].open("xb") as large_out:
        docs = [Canvas(out, pagesize=A4, pageCompression=1, invariant=True)
                for out in (small_out, large_out)]
        for doc in docs:
            doc.setTitle("Synthetic OCR matrix: mixed page sizes and densities")
        for info in pages:
            pixels = source_image(info["number"])
            for doc, compressed in zip(docs, (True, False)):
                draw_page(doc, info, pixels, compressed)
                doc.showPage()
        for doc in docs:
            doc.save()

    fingerprints = []
    for path, max_bytes in zip(files, (50_000_000, 90_000_000)):
        size = path.stat().st_size
        if not max_bytes - 2_000_000 <= size <= max_bytes:
            raise ValueError(f"{path.name} misses the requested tier: {size}")
        with path.open("rb") as inp:
            fingerprints.append({"name": path.name, "max_bytes": max_bytes, "pdf_bytes": size,
                                 "pdf_sha256": hashlib.file_digest(inp, "sha256").hexdigest()})
    truth.write_text(json.dumps({"pages": pages, "window_pages": 3}, ensure_ascii=False),
                     encoding="utf-8")
    manifest.write_text(json.dumps({"pdfs": fingerprints}, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(fingerprints), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(mode=0o700, exist_ok=True)
    make(args.output, args.font)
