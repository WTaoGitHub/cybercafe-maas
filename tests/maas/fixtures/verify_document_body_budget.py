"""Measure the actual MaaS document JSON using reproducible noisy RGB PDF pages.

From the repository root, run with the MaaS document dependencies and ReportLab:
    PYTHONPATH=. python -B tests/maas/fixtures/verify_document_body_budget.py NEW_DIR

This fixture calls the real PDF renderer and body builder. It replaces upload
admission and spies on dispatch so it needs no database, credential or network.
"""
import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import time
from types import SimpleNamespace
from unittest.mock import patch
import zlib

import pypdfium2
from PIL import Image, features
from reportlab.lib.pagesizes import A3, A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from maas_platform import document_ocr
from maas_platform.document_render import MAX_RENDER_BYTES, pdf_pages
from maas_platform.errors import ServiceError

MODEL = "unlimited-ocr-2-nfs"
PIXEL_LIMIT = 21_770_000
BODY_LIMIT = document_ocr.MAX_RENDERED_REQUEST_BYTES
MIX_150 = (A4, A3, A4, A4, A3, A4, A4, A4)
MIX_200 = (A4, A3, A3)
CROPS_200 = ((1547, 794), (1548, 774))


def pixel_dimensions(points, dpi):
    return tuple(math.ceil(side * dpi / 72) for side in points)


def make_pdf(path, dpi, full_pages, crops, *, noise=True):
    with path.open("xb") as stream:
        doc = Canvas(stream, pagesize=A4, pageCompression=1, invariant=True)
        specs = [(size, None) for size in full_pages] + [(A4, crop) for crop in crops]
        for number, (size, crop) in enumerate(specs, start=1):
            doc.setPageSize(size)
            # Stay clear of exact point-to-pixel rounding ties in the PDF.
            visible = tuple((side - 0.2) * 72 / dpi for side in crop) if crop else size
            doc.setCropBox((0, 0, *visible) if crop else None)
            if noise:
                width, height = crop or pixel_dimensions(size, dpi)
                seed = f"maas-ocr-body-budget/{dpi}/{number}/{width}x{height}".encode()
                pixels = hashlib.shake_256(seed).digest(width * height * 3)
                with Image.frombytes("RGB", (width, height), pixels) as image:
                    doc.drawImage(ImageReader(image), 0, 0, *visible)
            doc.showPage()
        doc.save()


def inspect_render(output, metadata):
    details = []
    for page in metadata["pages"]:
        png = output / page["filename"]
        with Image.open(png) as image:
            assert image.mode == "RGB"
            assert image.size == (page["width"], page["height"])
        with png.open("rb") as stream:
            header = stream.read(26)
            assert header[12:16] == b"IHDR" and header[24:26] == bytes((8, 2))
        details.append(dict(width=page["width"], height=page["height"],
                            png_bytes=png.stat().st_size))
    return details


def measure(directory, meta, dpi, target_bytes=None):
    @contextmanager
    def use_render(*args, **kwargs):
        yield directory, meta

    def serialize(value):
        body = json.dumps(value)
        if target_bytes is not None:
            assert len(body.encode()) <= target_bytes
            # Trailing JSON whitespace preserves the complete original object.
            body = body.ljust(target_bytes)
        return body

    adapter = document_ocr.DocumentOCRAdapter()
    sends = []

    def begin_backend(task, *, validate_route):
        validate_route(MODEL)
        sends.append(task)
        return MODEL

    context = SimpleNamespace(read_input=lambda: (b"", "application/pdf"),
                              check=lambda: None, model={"upstream_model": MODEL}, identity=None,
                              deadline=time.monotonic() + 60,
                              task={"parameters": {"dpi": dpi},
                                    "deadline": datetime.now(timezone.utc) + timedelta(seconds=60)},
                              service=SimpleNamespace(auth=SimpleNamespace(key_for=lambda _: None),
                                                      begin_backend=begin_backend))
    with (patch.object(document_ocr, "prepare_document", use_render),
          patch.object(document_ocr, "json", SimpleNamespace(dumps=serialize)),
          patch.object(adapter, "_infer", return_value=b"") as infer,
          patch.object(adapter, "_decode", return_value=None)):
        try:
            asyncio.run(adapter.execute_async(context))
        except ServiceError as exc:
            assert not sends and not infer.called
            return dict(status=exc.status, error=exc.code, sends=0)
        assert len(sends) == infer.await_count == 1
        body = infer.await_args.args[2]
        assert body.startswith(b'{"model": "unlimited-ocr-2-nfs",')
        return dict(bytes=len(body), status="within_budget", simulated_sends=1,
                    request_sha256=hashlib.sha256(body).hexdigest())


def run(output):
    output.mkdir(mode=0o700)
    arms = [
        ("a4-a3-150", 150, MIX_150, (), 21_763_632),
        ("a4-a3-200", 200, MIX_200, (), 19_343_530),
        ("pixel-limit-200", 200, MIX_200, CROPS_200, PIXEL_LIMIT),
    ]
    measured = []
    for name, dpi, pages, crops, target_pixels in arms:
        folder = output / name
        folder.mkdir()
        pdf = folder / "source.pdf"
        make_pdf(pdf, dpi, pages, crops)
        meta = pdf_pages(pdf, folder, dpi, False)
        rendered = inspect_render(folder, meta)
        expected = [pixel_dimensions(p, dpi) for p in pages] + list(crops)
        assert [(p["width"], p["height"]) for p in rendered] == expected
        pixel_count = sum(p["width"] * p["height"] for p in rendered)
        assert pixel_count == target_pixels <= PIXEL_LIMIT
        png_bytes = sum(p["png_bytes"] for p in rendered)
        assert 0.995 <= png_bytes / (3 * pixel_count) <= 1.01
        assert png_bytes <= MAX_RENDER_BYTES
        payload = measure(folder, meta, dpi)
        assert payload["status"] == "within_budget"
        base64_bytes = sum(4 * ((p["png_bytes"] + 2) // 3) for p in rendered)
        assert 0 < payload["bytes"] - base64_bytes < 2048
        with pdf.open("rb") as source:
            pdf_sha256 = hashlib.file_digest(source, "sha256").hexdigest()
        measured.append(dict(case=name, dpi=dpi, pdf_bytes=pdf.stat().st_size, pdf_sha256=pdf_sha256,
                             crop_dimensions_px=crops, rendered_pages=rendered,
                             total_pixels=pixel_count, total_png_bytes=png_bytes,
                             png_over_rgb_ratio=round(png_bytes / (3 * pixel_count), 6),
                             png_headroom_bytes=MAX_RENDER_BYTES - png_bytes,
                             base64_bytes=base64_bytes, json_bytes=payload["bytes"],
                             json_sha256=payload["request_sha256"],
                             json_overhead_bytes=payload["bytes"] - base64_bytes,
                             json_headroom_bytes=BODY_LIMIT - payload["bytes"]))

    # The over-limit case checks geometry only, so it needs no embedded images.
    over = output / "one-pixel-over.pdf"
    over_crops = ((1547, 793), (1548, 775))
    make_pdf(over, 200, MIX_200, over_crops, noise=False)
    with pypdfium2.PdfDocument(over) as pdf:
        over_pixels = sum(math.prod(pixel_dimensions(pdf.get_page_size(i), 200)) for i in range(len(pdf)))
    assert over_pixels == PIXEL_LIMIT + 1

    at_limit = measure(folder, meta, 200, BODY_LIMIT)
    one_over = measure(folder, meta, 200, BODY_LIMIT + 1)
    assert at_limit["bytes"] == BODY_LIMIT and at_limit["simulated_sends"] == 1
    assert one_over == dict(status=413, error="DOCUMENT_RENDER_SIZE", sends=0)
    return dict(pixel_limit=PIXEL_LIMIT, png_limit_bytes=MAX_RENDER_BYTES,
                json_limit_bytes=BODY_LIMIT, model=MODEL,
                runtime=dict(platform=platform.system(), arch=platform.machine(),
                             pdfium=importlib.metadata.version("pypdfium2"),
                             pillow=importlib.metadata.version("Pillow"),
                             reportlab=importlib.metadata.version("reportlab"),
                             pillow_zlib=features.version_codec("zlib"),
                             python_zlib=zlib.ZLIB_RUNTIME_VERSION),
                cases=measured, exact_pixel_negative=over_pixels,
                padded_json_boundaries=[dict(target_bytes=BODY_LIMIT, **at_limit),
                                        dict(target_bytes=BODY_LIMIT + 1, **one_over)],
                network_requests=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(run(args.directory), indent=2))
