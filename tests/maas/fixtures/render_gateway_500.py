"""Render a 500-page boundary fixture using the production document payload.

Run with Python 3.11+ on Linux or macOS with Pillow, reportlab and pypdfium2 5.15.2.
Pass a completed PDF and a new output directory. The expected page markers
are in the fixture images. The PDF may have no embedded text layer.
"""
import argparse
import json
import os
import resource
import sys
import time
from importlib.metadata import version
from pathlib import Path

from make_long_document_probe import DPI, MODEL, file_hash, render_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    pdf_bytes = args.pdf.stat().st_size
    if not 96_000_000 <= pdf_bytes <= 100_000_000:
        parser.error("PDF must be within the 96 to 100 MB test range")
    args.directory.mkdir(mode=0o700)
    request = args.directory / "request.json"
    # Compute checksums outside the rendering timer.
    pdf_digest = file_hash(args.pdf)
    started = time.monotonic()
    cpu = time.process_time()
    pages = render_request(args.pdf, request, page_count=500, preview_pages=(1, 3, 4, 500),
                           check_text_layer=False)
    elapsed = time.monotonic() - started
    cpu_time = time.process_time() - cpu
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    summary = {
        "model": MODEL, "page_count": len(pages), "dpi": DPI,
        "pdf_bytes": pdf_bytes, "pdf_sha256": pdf_digest,
        "png_bytes_total": sum(page["png_bytes"] for page in pages),
        "total_rendered_pixels": sum(page["width"] * page["height"] for page in pages),
        "request_bytes": request.stat().st_size, "request_sha256": file_hash(request),
        "render_and_encode_seconds": round(elapsed, 4), "cpu_seconds": round(cpu_time, 4),
        "renderer_peak_rss_bytes": rss if sys.platform == "darwin" else 1024 * rss,
        "pypdfium2": version("pypdfium2"), "Pillow": version("Pillow"),
    }
    with (args.directory / "manifest.json").open("x") as out:
        json.dump({**summary, "pages": pages}, out)
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
