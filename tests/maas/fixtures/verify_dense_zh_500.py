"""Score dense fixture OCR against truth.json, using only the standard library.

Run: python -B verify_dense_zh_500.py truth.json response.bin [--details NEW.json]
Stdout is a summary. Details include all pages and window boundaries. A nonzero
exit indicates missing inference completion/page evidence or invalid input; the
continuous content scores have no preset release threshold.
"""

import argparse
from collections import Counter, defaultdict
import html
import json
from pathlib import Path
import re
import sys
import unicodedata

from verify_long_document_probe import verify as verify_anchors

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from maas_platform import _unlimited_postprocess as processor


TABLE = re.compile(r'<table\b[^>]*>.*?</table\s*>', re.I | re.S)
CELL = re.compile(r'<t[dh]\b[^>]*>(.*?)</t[dh]\s*>', re.I | re.S)
TAGS = re.compile(r'<[^>]*>')
NON_HAN = re.compile(r'[^\u3400-\u4dbf\u4e00-\u9fff]')
COLUMNS = ('sequence', 'label', 'station_code', 'value')


def plain(value):
    return unicodedata.normalize('NFKC', html.unescape(TAGS.sub('', value)))


def row_cells(cells):
    return tuple(''.join(plain(cell).split()) for cell in cells)


def numbered_rows(text):
    rows = [row_cells(CELL.findall(tr)) for tr in processor.TR_RE.findall(text)]
    for line in processor.TR_RE.sub('', text).splitlines():
        if '|' in line:
            rows.append(row_cells(line.strip().strip('|').split('|')))
    return [row for row in rows if row and re.fullmatch(r'[0-9]+', row[0])]


def ordered_matches(expected, actual):
    """Length of an exact longest common subsequence, via bit-parallel DP."""
    masks = {}
    for index, char in enumerate(expected):
        masks[char] = masks.get(char, 0) | (1 << index)
    bits = 0
    for char in actual:
        x = masks.get(char, 0) | bits
        bits = x & ~(x - ((bits << 1) | 1))
    return bin(bits).count('1')


def evaluate(truth, response):
    anchors = verify_anchors(truth, response, truth['window_pages'])
    if 'returned_pages' not in anchors:
        return {'anchors': anchors, 'content_assessed': False}, {}
    summary, details = score_content(truth, response['choices'][0]['message']['content'])
    return {'anchors': anchors, **summary}, details


def table_index(markdown):
    """Index numbered rows independently for each table in the delivered Markdown."""
    tables = defaultdict(list)
    for fragment in TABLE.findall(markdown):
        rows = numbered_rows(fragment)
        tables[tuple(row[0] for row in rows)].append(rows)
    return tables


def score_content(truth, text):
    summary = {}
    page_blocks = defaultdict(list)
    for block in processor._parse_blocks(text):
        page_blocks[block['page']].append(block)

    # Look inside each rendered HTML table independently. Concatenated row text or
    # two neighboring tables must not pass as one joined table.
    tables_by_sequence = table_index(processor.convert(text))

    expected_rows, totals = {}, Counter()
    page_details, boundaries = [], []
    for page in truth['pages']:
        number = page['number']
        pieces, rows, labels = [], [], []
        for block in page_blocks[number]:
            content = block['content']
            rows.extend(numbered_rows(content))
            if processor._base_type(block['label']) == 'table':
                labels.append(block['label'])
            else:
                # Unlabelled Markdown/HTML tables must not count as body text.
                remaining = processor.TR_RE.sub('', content)
                pieces.extend(line for line in remaining.splitlines() if '|' not in line)
        actual = NON_HAN.sub('', plain(''.join(pieces)))
        paragraphs = [NON_HAN.sub('', plain(body)) for body in page['body']]
        expected = ''.join(paragraphs)
        matched = ordered_matches(expected, actual)
        exact_paragraphs = sum(paragraph in actual for paragraph in paragraphs)
        gold = [tuple(row[key] for key in COLUMNS) for row in page['table']['rows']]
        expected_rows[number] = gold
        by_number = defaultdict(list)
        for row in rows:
            by_number[row[0]].append(row)
        matched_cells = Counter()
        exact_rows = 0
        for row in gold:
            candidates = by_number[row[0]]
            if len(candidates) == 1:
                candidate = candidates[0]
                exact_rows += candidate == row
                for key, a, b in zip(COLUMNS, row, candidate):
                    matched_cells[key] += a == b
        totals.update(matched_cells)
        totals.update(expected_han=len(expected), matched_han=matched,
                      paragraphs=len(paragraphs), exact_paragraphs=exact_paragraphs,
                      rows=len(gold), exact_rows=exact_rows, exact_table_pages=rows == gold)
        page_details.append(dict(page=number, expected_han=len(expected), matched_han=matched,
                                 ordered_recall=round(matched / len(expected), 6),
                                 exact_paragraphs=exact_paragraphs, exact_rows=exact_rows,
                                 row_sequence_correct=[r[0] for r in rows] == [r[0] for r in gold],
                                 page_table_exact=rows == gold, native_table_labels=labels,
                                 matched_cells=dict(matched_cells)))
        if rows != gold:
            page_details[-1]['expected_rows'] = gold
            page_details[-1]['observed_numbered_rows'] = [
                tuple(cell[:80] for cell in row[:6]) for row in rows[:6]]

        if page['table']['continuation']:
            prior = truth['pages'][number - 2]
            if number <= 1 or (number - 1) % truth['window_pages'] or prior['table']['id'] != page['table']['id']:
                raise ValueError('Continuation is not a shared table across native windows')
            pair = expected_rows[number - 1] + gold
            found = tables_by_sequence[tuple(row[0] for row in pair)]
            left, right = page_details[-2:]
            boundaries.append(dict(
                table=page['table']['id'], pages=[number-1, number],
                per_page_rows_and_order_exact=left['page_table_exact'] and right['page_table_exact'],
                native_cross_append=(left['native_table_labels'] == ['cross_table']
                                     and right['native_table_labels'] == ['append_table']),
                postprocessed_single_table_correct_sequence=len(found) == 1,
                postprocessed_single_table_exact=len(found) == 1 and found[0] == pair))

    boundary_keys = ('per_page_rows_and_order_exact', 'native_cross_append',
                     'postprocessed_single_table_correct_sequence', 'postprocessed_single_table_exact')
    summary.update(
        content_assessed=True,
        body=dict(expected_han=totals['expected_han'], ordered_matched_han=totals['matched_han'],
                  ordered_recall=round(totals['matched_han'] / totals['expected_han'], 6),
                  paragraphs=totals['paragraphs'], exact_contiguous_paragraphs=totals['exact_paragraphs'],
                  lowest_page_examples=sorted([(p['page'], p['ordered_recall']) for p in page_details],
                                              key=lambda item: item[1])[:5]),
        tables=dict(expected_rows=totals['rows'], exact_rows=totals['exact_rows'],
                    exact_pages_including_order=totals['exact_table_pages'],
                    cells_in_unique_numbered_rows={key: totals[key] for key in COLUMNS}),
        boundaries=dict(expected=len(boundaries),
                        **{k: sum(b[k] for b in boundaries) for k in boundary_keys},
                        examples=[b for b in boundaries if not b['postprocessed_single_table_exact']][:5]),
        scoring='Body is ordered Han-character recall (LCS over the four source paragraphs). '
                'Formatting, punctuation, anchor numbers and insertions are unscored. '
                'Tables compare normalized HTML/pipe-delimited numbered cells in source page positions. '
                'Joined tables require one HTML table in the pinned full-document Markdown with exactly '
                'the six expected numbered rows in order.')
    return summary, dict(pages=page_details, boundaries=boundaries)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('truth', type=Path)
    parser.add_argument('response', type=Path)
    parser.add_argument('--details', type=Path)
    args = parser.parse_args()
    try:
        report, details = evaluate(json.loads(args.truth.read_bytes()), json.loads(args.response.read_bytes()))
        if args.details:
            with args.details.open('x', encoding='utf-8') as out:
                json.dump(details, out, ensure_ascii=False)
                out.write('\n')
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        parser.exit(2, f'Unable to score fixture: {type(exc).__name__}\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report['anchors']['verified'] else 1)
