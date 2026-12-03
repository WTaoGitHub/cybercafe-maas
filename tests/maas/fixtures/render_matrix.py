"""Render a matrix arm into bounded request files for GPUStack."""
import argparse
import base64
from importlib.metadata import version
import hashlib
import io
import json
import time
from pathlib import Path

import pypdfium2 as pdfium
from segment_gateway_500 import IMAGE_START, IMAGE_END, request_tail
from make_long_document_probe import MODEL, file_hash

CAP = 96 * 2**20
PARAMETERS = {
    "max_tokens": 20000, "temperature": 0, "skip_special_tokens": False,
    "images_config": {"crop_mode": True},
    "custom_logit_processor": "maas.unlimited-ocr-2.ngram.v1",
    "custom_params": {"ngram_size": 35, "window_size": 1024, "page_token_id": 128827,
                      "eos_token_id": 1, "max_page_tokens": 20000},
}
PREFIX = b'{"model": ' + json.dumps(MODEL).encode() + b', "stream": false, "messages": [{"role": "user", "content": ['


def render_arm(pdf, truth_file, out, dpi, short=False):
    truth = json.loads(truth_file.read_bytes())
    out.mkdir(mode=0o700)
    input_hash = file_hash(pdf)
    selected = [(1, 3), (4, 6), (7, 9), (16, 18)] if short else [
        (first, min(first + 2, 500)) for first in range(1, 501, 3)]
    parts, images, chunks = [], [], []
    payload_bytes = 0
    start = time.monotonic()

    def size(n, encoded_image_bytes):
        return len(PREFIX) + encoded_image_bytes + len(request_tail(n, 20000, PARAMETERS))

    def flush():
        nonlocal payload_bytes
        if not chunks:
            return
        n = len(parts) + 1
        path = out / f"part-{n:03}.json"
        with path.open("xb") as dst:
            dst.write(PREFIX)
            dst.writelines(payload for _, payload in chunks)
            dst.write(request_tail(len(chunks), 20000, PARAMETERS))
        assert path.stat().st_size == size(len(chunks), payload_bytes) <= CAP
        parts.append(dict(part=n, filename=path.name, first_page=chunks[0][0], last_page=chunks[-1][0],
                          page_count=len(chunks), request_bytes=path.stat().st_size,
                          request_sha256=file_hash(path), dpi=dpi))
        chunks.clear()
        payload_bytes = 0

    with pdfium.PdfDocument(pdf) as document:
        assert len(document) == len(truth["pages"]) == 500
        for first, last in selected:
            group = []
            for number in range(first, last + 1):
                gold = truth["pages"][number - 1]
                assert gold["number"] == number
                page = document[number - 1]
                try:
                    textpage = page.get_textpage()
                    try:
                        source_text = textpage.get_text_bounded()
                        assert gold["marker"] in source_text and gold["check"] in source_text
                    finally:
                        textpage.close()
                    bitmap = page.render(scale=dpi / 72, rev_byteorder=True)
                    try:
                        with bitmap.to_pil() as rendered, io.BytesIO() as buf:
                            rendered.save(buf, format="PNG")
                            pixels = buf.getvalue()
                            width, height = rendered.size
                    finally:
                        bitmap.close()
                finally:
                    page.close()
                if short and number in (1, 4, 7, 16):
                    (out / f"preview-{number:03}.png").write_bytes(pixels)
                images.append(dict(page=number, width=width, height=height, png_bytes=len(pixels),
                                   png_sha256=hashlib.sha256(pixels).hexdigest()))
                group.append((number, IMAGE_START + base64.b64encode(pixels) + IMAGE_END))
            incoming = sum(len(payload) for _, payload in group)
            if len(chunks) + len(group) > 30 or size(len(chunks) + len(group), payload_bytes + incoming) > CAP:
                flush()
            if size(len(group), incoming) > CAP:
                raise ValueError(f"Page group {first}-{last} exceeds the test budget")
            chunks.extend(group)
            payload_bytes += incoming
            if short:
                flush()
        flush()
    manifest = dict(dpi=dpi, pdf_bytes=pdf.stat().st_size, source_pdf_sha256=input_hash,
                    page_count=500, max_bytes=CAP, parts=parts,
                    render_seconds=round(time.monotonic() - start, 4), rendered_pages=images,
                    pypdfium2=version("pypdfium2"), Pillow=version("Pillow"))
    (out / "plan.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({**{k: v for k, v in manifest.items() if k not in ('parts', 'rendered_pages')},
                      'requests': len(parts), 'max_request_bytes': max(p['request_bytes'] for p in parts)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("truth", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--dpi", type=int, choices=[150, 200, 300], required=True)
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    render_arm(args.pdf, args.truth, args.output, args.dpi, args.short)
