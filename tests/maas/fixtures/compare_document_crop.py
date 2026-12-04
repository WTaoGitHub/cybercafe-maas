"""Build and score a four-page Chinese crop_mode comparison through GPUStack.

Use Python with requirements-maas.txt and requirements-document.txt plus a
Chinese TrueType font. The build command creates a fresh run directory and
renders one 150-DPI PDF with the production MaaS adapter. Run these commands
from the repository root, with RUN, ROUTE and CJK_FONT set by the caller:

  python -B tests/maas/fixtures/compare_document_crop.py build "$RUN" "$ROUTE" --font "$CJK_FONT"
  python -B tests/maas/fixtures/run_gateway_document_probe.py "$RUN/true.json" "$RUN/true-http"
  python -B tests/maas/fixtures/run_gateway_document_probe.py "$RUN/false.json" "$RUN/false-http"
  python -B tests/maas/fixtures/compare_document_crop.py score "$RUN" "$RUN/true-http/response.bin"
  python -B tests/maas/fixtures/compare_document_crop.py score "$RUN" "$RUN/false-http/response.bin"

The submitter requires the authorized GPUStack base URL and key in its
environment. This script performs no HTTP requests. Confirm both variants run
on the same warmed single replica before comparing latency and memory samples.

The first two pages use ordinary-size Chinese text and the next two use denser,
smaller text with one continuation table spanning the 3/4 page boundary. Scores
include page/window completeness, exact table cells, and normalized Han CER
(Levenshtein edit count / reference Han characters, ignoring punctuation and
formatting). The reported Han count unmatched in order includes substitutions
as well as omissions. CER counts insertions, unlike ordered character recall.
"""
import argparse
from collections import defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from maas_platform.document_ocr import DocumentOCRAdapter
from make_dense_zh_500 import paragraphs, table_truth
from verify_dense_zh_500 import NON_HAN, evaluate, ordered_matches, plain, processor

TITLE = '水环境断面观测报告'
TABLE_TITLE = '监测样本登记表'
TABLE_HEADERS = ('序号', '测点项目', '测点编号', '读数')
DPI = 150


def draw_page(page, font):
    image = Image.new('RGB', (1240, 1754), 'white')
    drawer = ImageDraw.Draw(image)
    label = ImageFont.truetype(font, 32)
    ordinary = page['density'] == 'ordinary'
    body = ImageFont.truetype(font, 27 if ordinary else 17)
    cell = ImageFont.truetype(font, 24 if ordinary else 17)
    drawer.text((85, 55), page['marker'], fill='black', font=label)
    drawer.text((870, 55), page['check'], fill='black', font=label)
    drawer.text((85, 126), TITLE, fill='black', font=label)
    y = 215
    chars_per_line = 37 if ordinary else 58
    for paragraph in page['body']:
        for start in range(0, len(paragraph), chars_per_line):
            line = paragraph[start:start + chars_per_line]
            assert drawer.textlength(line, font=body) <= 1070
            drawer.text((85, y), line, fill='black', font=body)
            y += 42 if ordinary else 28
        y += 16

    table = page['table']
    table_title = f'{TABLE_TITLE} {table["id"]}'
    if table['continuation']:
        table_title += '（续表）'
    top = y + 55
    drawer.text((85, top), table_title, fill='black', font=cell)
    top += 40
    lefts = (85, 230, 660, 932, 1145)
    rows = [TABLE_HEADERS] + [tuple(row[key] for key in ('sequence', 'label', 'station_code', 'value'))
                             for row in table['rows']]
    height = 43 if ordinary else 30
    assert top + height * len(rows) < image.height - 100
    for row_index, row in enumerate(rows):
        line_y = top + row_index * height
        drawer.line((lefts[0], line_y, lefts[-1], line_y), fill='black', width=2)
        for x, label_text in zip(lefts, row):
            drawer.text((x + 9, line_y + 4), label_text, fill='black', font=cell)
    end = top + height * len(rows)
    drawer.line((lefts[0], end, lefts[-1], end), fill='black', width=2)
    for x in lefts:
        drawer.line((x, top, x, end), fill='black', width=2)
    return image


def build(run_dir, route, font):
    truth = {'window_pages': 3, 'pages': []}
    pages = []
    for number in range(1, 5):
        page = {
            'number': number, 'marker': f'RECORD {number:03d}',
            'check': f'CHECK {(691 * number + 1973) % 10000:04d}',
            'density': 'ordinary' if number <= 2 else 'dense',
            'body': [text for _, text in paragraphs(number)[:2 if number <= 2 else 4]],
            'table': table_truth(number),
        }
        truth['pages'].append(page)
        pages.append(draw_page(page, font))

    with io.BytesIO() as target:
        pages[0].save(target, format='PDF', save_all=True, append_images=pages[1:], resolution=DPI, quality=95)
        pdf = target.getvalue()
    run_dir.mkdir(mode=0o700)
    tempfile.tempdir = str(run_dir.resolve())
    # The production renderer starts a fresh Python process.
    os.environ['PYTHONPATH'] = os.pathsep.join(filter(None, (str(REPO), os.environ.get('PYTHONPATH'))))
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    context = SimpleNamespace(
        read_input=lambda: (pdf, 'application/pdf'), task={'parameters': {'dpi': DPI}},
        model={'upstream_model': route}, check=lambda: None,
    )
    gundam, pages_metadata = DocumentOCRAdapter()._prepare(context)
    assert len(pages_metadata) == 4
    assert gundam.count(b'"crop_mode": true') == 1
    base = gundam.replace(b'"crop_mode": true', b'"crop_mode": false', 1)
    assert base.replace(b'"crop_mode": false', b'"crop_mode": true', 1) == gundam
    assert len(base) <= DocumentOCRAdapter.max_request_bytes
    (run_dir / 'sample.pdf').write_bytes(pdf)
    (run_dir / 'truth.json').write_text(json.dumps(truth, ensure_ascii=False, indent=2) + '\n')
    (run_dir / 'true.json').write_bytes(gundam)
    (run_dir / 'false.json').write_bytes(base)
    print(json.dumps({'page_pixels': [[p['width'], p['height']] for p in pages_metadata],
                      'expected_windows': 2, 'dpi': DPI,
                      'requests': {name: {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
                                   for name, raw in [('true', gundam), ('false', base)]}}, indent=2))


def edit_distance(reference, observed):
    previous = list(range(len(observed) + 1))
    for row, expected in enumerate(reference, 1):
        current = [row]
        for column, actual in enumerate(observed, 1):
            current.append(min(previous[column] + 1, current[-1] + 1,
                               previous[column - 1] + (actual != expected)))
        previous = current
    return previous[-1]


def score(truth, response):
    report, _ = evaluate(truth, response)
    anchors = report['anchors']
    complete = (anchors.get('finish_reason') == 'stop' and anchors.get('doc_split_complete') is True
                and anchors.get('doc_split_batches') == anchors['expected_windows']
                and anchors.get('returned_pages') == anchors['expected_pages'])
    report['complete_pages_and_windows'] = complete
    if not complete:
        return report

    text = response['choices'][0]['message']['content']
    observed_by_page = defaultdict(list)
    for block in processor._parse_blocks(text):
        label = processor._base_type(block['label'])
        if label == 'table' or label in processor.IMAGE_LABELS:
            continue
        content = processor.TR_RE.sub('', block['content'])
        for line in content.splitlines():
            if '|' not in line:
                observed_by_page[block['page']].append(NON_HAN.sub('', plain(line)))

    aggregate = defaultdict(lambda: {'han_reference': 0, 'han_edits': 0, 'han_not_matched_in_order': 0})
    page_scores = []
    for page in truth['pages']:
        expected = NON_HAN.sub('', plain(''.join(page['body'])))
        observed = ''.join(observed_by_page[page['number']])
        for heading in (TITLE, TABLE_TITLE + '续表', TABLE_TITLE, ''.join(TABLE_HEADERS)):
            observed = observed.replace(heading, '', 1)
        counts = {'han_reference': len(expected), 'han_edits': edit_distance(expected, observed),
                  'han_not_matched_in_order': len(expected) - ordered_matches(expected, observed)}
        page_scores.append({'page': page['number'], 'density': page['density'], **counts})
        for group in ('all', page['density']):
            for field, value in counts.items():
                aggregate[group][field] += value
    for totals in aggregate.values():
        totals['han_cer'] = totals['han_edits'] / totals['han_reference']
    report['cer'] = {'groups': aggregate, 'pages': page_scores}
    report['tables']['expected_cells'] = report['tables']['expected_rows'] * 4
    report['tables']['exact_cells'] = sum(report['tables']['cells_in_unique_numbered_rows'].values())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    builder = commands.add_parser('build')
    builder.add_argument('run_dir', type=Path)
    builder.add_argument('route')
    builder.add_argument('--font', type=Path, required=True)
    scorer = commands.add_parser('score')
    scorer.add_argument('run_dir', type=Path)
    scorer.add_argument('response', type=Path)
    args = parser.parse_args()
    if args.action == 'build':
        build(args.run_dir, args.route, args.font)
        return 0
    truth = json.loads((args.run_dir / 'truth.json').read_bytes())
    response = json.loads(args.response.read_bytes())
    report = score(truth, response)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['complete_pages_and_windows'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
