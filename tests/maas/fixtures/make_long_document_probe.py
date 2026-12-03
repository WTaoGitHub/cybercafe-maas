"""Create the synthetic 301-page GPUStack input; no network calls or credentials.

Run: python -B make_long_document_probe.py /path/to/private-run-directory
Requires Python 3.11+, reportlab, Pillow and requirements-document.txt. The
directory receives probe.pdf, request.json, manifest.json and three preview PNGs.
Use fresh output filenames. Submit the JSON separately to the authorized model
route. Each page has two independent readable markers and a visible grayscale
test patch; this probes routing, page order and size with deliberately short text.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import random
import time
from importlib.metadata import version
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image
from reportlab import rl_config
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


PAGE_COUNT = 301
DPI = 150
MODEL = "unlimited-ocr-2-nfs"


def markers(number):
    return f"RECORD {number:03}", f"CHECK {(691 * number + 1973) % 10000:04}"


def make_pdf(path):
    # Store compressed image bytes directly, without ReportLab's ASCII85 wrapper.
    rl_config.useA85 = 0
    random_pixels = random.Random(20261202)
    with path.open("xb") as output:
        doc = Canvas(output, pagesize=A4, pageCompression=1, invariant=True)
        doc.setTitle("Synthetic long-document page-order probe")
        for number in range(1, PAGE_COUNT + 1):
            record, check = markers(number)
            doc.setFont("Helvetica-Bold", 34)
            doc.drawString(76, 640, record)
            doc.setFont("Helvetica", 29)
            doc.drawString(76, 580, check)
            # A different visible lossless grayscale target on each page keeps
            # the fixture close to 10 MB without attaching unrelated padding.
            patch = Image.frombytes("L", (184, 172), random_pixels.randbytes(184 * 172))
            doc.drawImage(ImageReader(patch), 76, 437, 184 * 72 / DPI, 172 * 72 / DPI)
            patch.close()
            doc.showPage()
        doc.save()
    size = path.stat().st_size
    if not 9_500_000 <= size <= 10_000_000:
        raise ValueError(f"Unexpected probe PDF size: {size} bytes")


def render_request(pdf_path, request_path, *, page_count=PAGE_COUNT,
                   preview_pages=(1, 151, 301), check_text_layer=True):
    # Match document_ocr.py's messages, image order, prompt, model and budgets.
    # Write image items one at a time to avoid retaining 301 PNG/base64 copies.
    pages = []
    with pdfium.PdfDocument(pdf_path) as document, request_path.open("xb") as out:
        if len(document) != page_count:
            raise ValueError("Unexpected number of source pages")
        out.write(b'{"model": ' + json.dumps(MODEL).encode() +
                  b', "stream": false, "messages": [{"role": "user", "content": [')
        for index in range(page_count):
            number = index + 1
            record, check = markers(number)
            page = document[index]
            try:
                if check_text_layer:
                    textpage = page.get_textpage()
                    try:
                        printed_text = textpage.get_text_bounded()
                        if record not in printed_text or check not in printed_text:
                            raise ValueError(f"Missing source markers on page {number}")
                    finally:
                        textpage.close()
                bitmap = page.render(scale=DPI / 72, rev_byteorder=True)
                try:
                    with bitmap.to_pil() as image, io.BytesIO() as png:
                        image.save(png, format="PNG")
                        pixels = png.getvalue()
                        width, height = image.size
                finally:
                    bitmap.close()
            finally:
                page.close()
            if number in preview_pages:
                with (request_path.parent / f"preview-{number:03}.png").open("xb") as preview:
                    preview.write(pixels)
            pages.append({"number": number, "marker": record, "check": check,
                          "width": width, "height": height, "png_bytes": len(pixels),
                          "png_sha256": hashlib.sha256(pixels).hexdigest()})
            out.write(b'{"type": "image_url", "image_url": {"url": "data:image/png;base64,')
            out.write(base64.b64encode(pixels))
            out.write(b'"}}, ')
        prompt = "<PAGE><image>" * page_count + "Multi page parsing."
        out.write(json.dumps({"type": "text", "text": prompt}).encode() + b"]}], ")
        parameters = {
            "max_tokens": 20000 * page_count, "temperature": 0, "skip_special_tokens": False,
            "images_config": {"crop_mode": True},
            "custom_logit_processor": "maas.unlimited-ocr-2.ngram.v1",
            "custom_params": {"ngram_size": 35, "window_size": 1024, "page_token_id": 128827,
                              "eos_token_id": 1, "max_page_tokens": 20000},
        }
        out.write(json.dumps(parameters).encode()[1:])
    return pages


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    os.umask(0o077)
    directory.mkdir(parents=True, exist_ok=True)
    pdf_path, request_path = directory / "probe.pdf", directory / "request.json"
    started = time.perf_counter()
    make_pdf(pdf_path)
    rendered_at = time.perf_counter()
    pages = render_request(pdf_path, request_path)
    completed = time.perf_counter()
    payload = {
        "model": MODEL, "page_count": PAGE_COUNT, "dpi": DPI,
        "pdf_bytes": pdf_path.stat().st_size, "pdf_sha256": file_hash(pdf_path),
        "png_bytes_total": sum(p["png_bytes"] for p in pages),
        "request_bytes": request_path.stat().st_size, "request_sha256": file_hash(request_path),
        "pdf_creation_seconds": round(rendered_at - started, 4),
        "render_and_encode_seconds": round(completed - rendered_at, 4),
        "pypdfium2": version("pypdfium2"), "Pillow": version("Pillow"),
        "reportlab": version("reportlab"),
    }
    with (directory / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump({**payload, "pages": pages}, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
