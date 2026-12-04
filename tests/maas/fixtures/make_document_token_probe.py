"""Generate synthetic Unlimited-OCR-2 token probes through the MaaS adapter.

From the repository root, use a local environment with requirements-maas.txt
and requirements-document.txt. Install ReportLab 5.1.3 for this fixture only.
The renderer uses PDFium 5.15.2 through pypdfium2 and Pillow 13.0.0.

    PYTHONPATH=. python -B tests/maas/fixtures/make_document_token_probe.py \
        PROBE_DIR --model GPUSTACK_LOGICAL_MODEL

Choose a new output directory. Set TMPDIR to a registered scratch directory
if needed for the adapter's rendering subprocess. The command writes PDFs,
request JSON files, and a manifest with relative names, payload hashes, and
expected page markers. The model argument is the GPUStack logical model name
placed in the production request. The command does not submit any requests.

The matrix contains 1 to 10 repeats of one page at 150 DPI, A4/A3 reorders at
150 and 200 DPI, and a smaller page moved from page 3 to page 4 at 150 DPI.
"""
import argparse
import base64
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import struct
from types import SimpleNamespace

from reportlab.lib.pagesizes import A3, A4
from reportlab.pdfgen.canvas import Canvas

from maas_platform.document_ocr import DocumentOCRAdapter, MAX_RENDERED_REQUEST_BYTES
from maas_platform.document_render import MAX_PAGE_PIXELS, MAX_TOTAL_PIXELS
from maas_platform.documents import MAX_PDF_BYTES

ADAPTER = DocumentOCRAdapter()


def write_pdf(path, page_specs):
    pdf = Canvas(str(path), pageCompression=1, invariant=True)
    for size, marker in page_specs:
        pdf.setPageSize(size)
        pdf.setFont('Helvetica-Bold', 30)
        pdf.drawString(40, size[1] - 85, marker)
        pdf.setFont('Helvetica', 21)
        pdf.drawString(40, size[1] - 130, 'CHECK 2048')
        pdf.showPage()
    pdf.save()
    assert 0 < path.stat().st_size <= MAX_PDF_BYTES


def build_request(output, case, pdf, dpi, markers, model):
    context = SimpleNamespace(
        read_input=lambda: (pdf, 'application/pdf'),
        check=lambda: None,
        task={'parameters': {'dpi': dpi}},
        model={'upstream_model': model},
    )
    body, pages = ADAPTER._prepare(context)
    parsed = json.loads(body)
    content = parsed['messages'][0]['content']
    assert parsed['model'] == model and parsed['images_config'] == {'crop_mode': True}
    assert len(pages) == len(markers) == len(content) - 1
    assert content[-1] == {'type': 'text', 'text': '<PAGE><image>' * len(pages) + 'Multi page parsing.'}
    assert all(page['width'] * page['height'] <= MAX_PAGE_PIXELS for page in pages)
    total_pixels = sum(page['width'] * page['height'] for page in pages)
    assert total_pixels <= MAX_TOTAL_PIXELS
    assert 0 < len(body) <= MAX_RENDERED_REQUEST_BYTES
    for page, item, marker in zip(pages, content, markers):
        prefix, raw = item['image_url']['url'].split(',', 1)
        assert prefix == 'data:image/png;base64'
        image = base64.b64decode(raw, validate=True)
        assert image[12:16] == b'IHDR'
        assert struct.unpack('>II', image[16:24]) == (page['width'], page['height'])
        page['image_sha256'] = sha256(image).hexdigest()
        page['marker'] = marker
    path = output / f'{case}.json'
    path.write_bytes(body)
    return {
        'case': case, 'dpi': dpi, 'page_count': len(pages), 'pixels': total_pixels,
        'request': path.name, 'request_bytes': len(body), 'request_sha256': sha256(body).hexdigest(),
        'pdf': pdf.name, 'pdf_bytes': pdf.stat().st_size,
        'pdf_sha256': sha256(pdf.read_bytes()).hexdigest(), 'pages': pages,
    }


def build_reorders(output, model, prefix, different_page, dpi_values):
    a4_pages = [(A4, 'RECORD BRAVO'), (A4, 'RECORD CHARLIE'), (A4, 'RECORD DELTA')]
    variants = {
        'before': [*a4_pages[:2], different_page, a4_pages[-1]],
        'after': [*a4_pages, different_page],
    }
    by_position = {}
    for position, specs in variants.items():
        pdf = output / f'{prefix}-{position}.pdf'
        write_pdf(pdf, specs)
        markers = [marker for _, marker in specs]
        by_position[position] = [
            build_request(output, f'{prefix}-{position}-{dpi}', pdf, dpi, markers, model)
            for dpi in dpi_values
        ]

    for before, after in zip(by_position['before'], by_position['after']):
        assert {p['marker']: p['image_sha256'] for p in before['pages']} == {
            p['marker']: p['image_sha256'] for p in after['pages']
        }

    return [*by_position['before'], *by_position['after']]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--model', required=True, help='GPUStack logical model name')
    args = parser.parse_args()
    pdfium_version = version('pypdfium2')
    if pdfium_version != '5.15.2':
        parser.error('pypdfium2 5.15.2 is required to match the document profile')
    try:
        args.output.mkdir(parents=True)
    except FileExistsError:
        parser.error('output directory must be new')

    cases = []
    repeated_page = ((420, 595), 'RECORD ALPHA')
    for page_count in range(1, 11):
        case = f'scale-{page_count:02}-150'
        pdf = args.output / f'{case}.pdf'
        write_pdf(pdf, [repeated_page] * page_count)
        cases.append(build_request(args.output, case, pdf, 150, [repeated_page[1]] * page_count, args.model))
        expected = cases[0]['pages'][0]['image_sha256']
        assert all(page['image_sha256'] == expected for page in cases[-1]['pages'])

    cases.extend(build_reorders(args.output, args.model, 'mix-a3', (A3, 'RECORD ECHO'), (150, 200)))
    cases.extend(build_reorders(
        args.output, args.model, 'contrast-small', ((300, 300), 'RECORD ECHO'), (150,),
    ))

    manifest = {
        'model': args.model, 'pypdfium2': pdfium_version, 'cases': cases,
        'repeat_requests': ['scale-04-150', 'mix-a3-after-200'],
    }
    (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(args.output / 'manifest.json')


if __name__ == '__main__':
    main()
