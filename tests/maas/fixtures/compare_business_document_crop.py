"""Build and score two-DPI crop comparisons for an annotated source PDF.

Install the MaaS and document requirements and run from the repository root.

  python -B tests/maas/fixtures/compare_business_document_crop.py prepare SOURCE.pdf TRUTH.json NEW_DIR ROUTE
  python -B tests/maas/fixtures/compare_business_document_crop.py score TRUTH.json RESPONSE.json

The truth file lists source_page (one-based) in submission order under pages.
For dense text give the verified body and its body_bbox in top-left 0–1000 page
coordinates. For financial rows give table_rows with label, values ordered by
source columns, and column_labels. Freeze the file before running inference.
The scorer compares normalized Han text inside the annotated regions and
amounts in the same labelled row and printed column position. Each table
panel can have one optional note cell between the label and amount columns.
"""
import argparse
from collections import defaultdict
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace

import pypdfium2

from compare_document_crop import edit_distance
from verify_dense_zh_500 import CELL, NON_HAN, plain, processor, row_cells
from maas_platform.document_ocr import DocumentOCRAdapter
from maas_platform.document_output import parse_document_output


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(source, truth, out_dir, route):
    out_dir.mkdir(mode=0o700)
    tempfile.tempdir = str(out_dir.resolve())
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    source_data = source.read_bytes()
    with pypdfium2.PdfDocument(source_data) as original, pypdfium2.PdfDocument.new() as selected:
        selected.import_pages(original, [p['source_page'] - 1 for p in truth['pages']])
        stream = BytesIO()
        selected.save(stream)
        pdf = stream.getvalue()
    (out_dir / 'selected.pdf').write_bytes(pdf)
    outputs = {}
    for dpi in (150, 200):
        ctx = SimpleNamespace(read_input=lambda: (pdf, 'application/pdf'),
                              task={'parameters': {'dpi': dpi}},
                              model={'upstream_model': route}, check=lambda: None)
        gundam, pages = DocumentOCRAdapter()._prepare(ctx)
        assert len(pages) == len(truth['pages']) and gundam.count(b'"crop_mode": true') == 1
        base = gundam.replace(b'"crop_mode": true', b'"crop_mode": false', 1)
        assert len(base) <= DocumentOCRAdapter.max_request_bytes
        sizes = [[p['width'], p['height']] for p in pages]
        for mode, raw in (('true', gundam), ('false', base)):
            name = f'{dpi}-{mode}.json'
            (out_dir / name).write_bytes(raw)
            outputs[name] = {'bytes': len(raw), 'sha256': digest(raw),
                             'page_pixels': sizes, 'total_pixels': sum(w*h for w, h in sizes)}
    return {'source_pdf_sha256': digest(source_data), 'selected_pdf_sha256': digest(pdf),
            'source_pages': [p['source_page'] for p in truth['pages']], 'requests': outputs}


def table_rows(blocks):
    for block in blocks:
        text = block['content']
        html_rows = processor.TR_RE.findall(text)
        for fragment in html_rows:
            cells = row_cells(CELL.findall(fragment))
            if cells:
                yield cells
        if not html_rows and processor._base_type(block['label']) == 'table':
            for line in text.splitlines():
                if '|' in line:
                    yield row_cells(line.strip().strip('|').split('|'))


def normalized_amount(value):
    value = re.sub(r'[\s,]', '', plain(str(value))).replace('−', '-')
    if value.startswith('(') and value.endswith(')'):
        value = '-' + value[1:-1]
    return '-' if value in ('—', '–', '-') else value


def score_table(page, blocks):
    labels = {row_cells([r['label']])[0] for r in page['table_rows']}
    lookup = defaultdict(list)
    for row in table_rows(blocks):
        for index, cell in enumerate(row):
            if cell in labels:
                lookup[cell].append(row[index + 1:])
    rows, correct = [], 0
    for record in page['table_rows']:
        label = row_cells([record['label']])[0]
        values = record['values']
        width = len(record['column_labels'])
        if width != len(values) or width == 0:
            raise ValueError('A financial row needs one label per value column')
        expected = list(map(normalized_amount, values))
        matches = lookup[label]
        actual = []
        if len(matches) == 1:
            # Each printed panel has at most one note cell before its amount columns.
            # A second panel can begin in the same HTML row.
            local = matches[0][:width + 1]
            for index, cell in enumerate(local):
                if cell in labels or (index and len(NON_HAN.sub('', cell)) >= 2):
                    local = local[:index]
                    break
            if len(local) >= width:
                actual = list(map(normalized_amount, local[-width:]))
        matched = [bool(actual) and a == actual[idx] for idx, a in enumerate(expected)]
        rows.append({'label': record['label'], 'matched_columns': matched,
                     'column_labels': record['column_labels'], 'expected': values,
                     'actual': actual, 'row_matches': len(matches)})
        correct += sum(matched)
    return {'key_cells_correct': correct, 'key_cells_total': sum(len(r['values']) for r in page['table_rows']),
            'rows': rows}


def score_body(page, blocks):
    x1, y1, x2, y2 = page['body_bbox']
    content, unknown = [], 0
    for block in blocks:
        label = processor._base_type(block['label'])
        if label == 'table' or label in processor.IMAGE_LABELS:
            continue
        bbox = block['bbox']
        if bbox is None:
            unknown += 1
            continue
        a, b, c, d = bbox
        if x1 <= (a+c)/2 <= x2 and y1 <= (b+d)/2 <= y2:
            content.append(NON_HAN.sub('', plain(block['content'])))
    expected = NON_HAN.sub('', plain(page['body']))
    actual = ''.join(content)
    return {'han_reference': len(expected), 'han_observed': len(actual),
            'han_edits': edit_distance(expected, actual), 'unlocalized_blocks': unknown}


def score(truth, envelope):
    source_pages = truth['pages']
    parsed = parse_document_output({'envelope': envelope, 'pages': [{} for _ in source_pages],
                                    'provenance': {}, 'parameters': {}})
    details = []
    for page, response in zip(source_pages, parsed['pages'], strict=True):
        blocks = response['blocks']
        result = {'source_page': page['source_page'], 'blocks': len(blocks)}
        if 'table_rows' in page:
            result.update(score_table(page, blocks))
        if 'body' in page:
            result.update(score_body(page, blocks))
        details.append(result)
    edits = sum(p.get('han_edits', 0) for p in details)
    reference = sum(p.get('han_reference', 0) for p in details)
    return {'pages': parsed['page_count'], 'windows': parsed['window_count'],
            'dense_han_edits': edits, 'dense_han_reference': reference,
            'dense_han_cer': edits/reference if reference else None,
            'key_cells_correct': sum(p.get('key_cells_correct', 0) for p in details),
            'key_cells_total': sum(p.get('key_cells_total', 0) for p in details), 'details': details}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    builder = commands.add_parser('prepare')
    builder.add_argument('source', type=Path)
    builder.add_argument('truth', type=Path)
    builder.add_argument('out_dir', type=Path)
    builder.add_argument('route')
    scorer = commands.add_parser('score')
    scorer.add_argument('truth', type=Path)
    scorer.add_argument('response', type=Path)
    args = parser.parse_args()
    truth = json.loads(args.truth.read_bytes())
    if args.command == 'prepare':
        result = prepare(args.source, truth, args.out_dir, args.route)
    else:
        result = score(truth, json.loads(args.response.read_bytes()))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
