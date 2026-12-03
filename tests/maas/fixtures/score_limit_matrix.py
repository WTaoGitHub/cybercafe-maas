"""Score mixed-size OCR matrix requests against their original absolute source pages.

Usage: python -B score_limit_matrix.py TRUTH_JSON PLAN_JSON HTTP_ROOT
Keep this script in tests/maas/fixtures or set PYTHONPATH to that directory.
The plan uses the same part fields as the segmented GPUStack probe, with DPI
on each part or at the plan level. Gaps in source ranges are allowed. Exit 1
means an incomplete or misordered result. Accuracy metrics have no preset gate.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path

from verify_dense_zh_500 import COLUMNS, NON_HAN, numbered_rows, ordered_matches, plain, processor, table_index
from verify_long_document_probe import verify
from verify_segmented_500 import read_attempt


def group_key(dpi, page):
    return f'{dpi}/{page["size"]}/{page["density"]}'


def exact_page_content(page, blocks, counts):
    rows, body = [], []
    for block in blocks:
        content = block['content']
        rows.extend(numbered_rows(content))
        if processor._base_type(block['label']) != 'table':
            body.extend(line for line in processor.TR_RE.sub('', content).splitlines() if '|' not in line)
    reference = [NON_HAN.sub('', plain(paragraph)) for paragraph in page['body']]
    observed = NON_HAN.sub('', plain(''.join(body)))
    if reference:
        gold = ''.join(reference)
        counts.update(expected_han=len(gold), ordered_matched_han=ordered_matches(gold, observed))
        counts.update(expected_paragraphs=len(reference), exact_paragraphs=sum(p in observed for p in reference))
    gold_rows = [tuple(row[key] for key in COLUMNS) for row in page['table']['rows']]
    unique_rows = defaultdict(list)
    for row in rows:
        unique_rows[row[0]].append(row)
    counts.update(expected_rows=len(gold_rows), correctly_ordered_table_pages=int(bool(gold_rows) and
                  [r[0] for r in rows] == [r[0] for r in gold_rows]))
    for gold in gold_rows:
        candidates = unique_rows[gold[0]]
        counts.update(expected_cells=len(COLUMNS))
        if len(candidates) == 1:
            row = candidates[0]
            counts.update(exact_rows=int(row == gold),
                          exact_cells=sum(a == b for a, b in zip(row, gold)),
                          exact_station_codes=int(len(row) > 2 and row[2] == gold[2]),
                          exact_numeric_values=int(len(row) > 3 and row[3] == gold[3]))
    return gold_rows, rows


def evaluate(truth, plan, get_attempt):
    pages = truth['pages']
    parts = plan['parts']
    if plan['page_count'] != len(pages) or not parts:
        raise ValueError('Source page count differs from the plan')
    if truth.get('pdf_sha256') and plan.get('source_pdf_sha256') != truth['pdf_sha256']:
        raise ValueError('Plan points to a different PDF')
    if [page['number'] for page in pages] != list(range(1, len(pages) + 1)):
        raise ValueError('Expected original source page order in truth')

    groups = defaultdict(Counter)
    received, outcomes, clocks = {}, [], []
    last = 0
    for index, part in enumerate(parts, 1):
        first, previous_last = part['first_page'], last
        last, count = part['last_page'], part['page_count']
        if part['part'] != index or not previous_last < first <= last <= len(pages) or count != last - first + 1:
            raise ValueError('Expected ordered, nonoverlapping source ranges')
        if not 0 < part['request_bytes'] <= plan['max_bytes']:
            raise ValueError('Part exceeds planned byte budget')
        dpi = part.get('dpi', plan.get('dpi'))
        if type(dpi) is not int or dpi < 1:
            raise ValueError('Part DPI missing')
        source = pages[first - 1:last]
        membership = Counter(group_key(dpi, page) for page in source)
        for group, size in membership.items():
            groups[group]['expected_pages'] += size

        status, response, state = get_attempt(part)
        entry = dict(part=part['part'], source_pages=[first, last], groups=membership, dpi=dpi, status=status,
                     seconds=state.get('elapsed_seconds'), http_status=state.get('http_status'),
                     request_bytes=part['request_bytes'], request_sha256=part['request_sha256'],
                     response_bytes=state.get('response_bytes'), response_sha256=state.get('response_sha256'))
        outcomes.append(entry)
        if state.get('start_utc') and state.get('end_utc'):
            clocks.append(tuple(datetime.fromisoformat(state[key]) for key in ('start_utc', 'end_utc')))
        if status != 'received':
            continue
        marks = verify({'pages': source}, response, first_page=first)
        entry['native_and_markers'] = marks
        windows = marks['expected_windows']
        split_ok = (marks.get('doc_split_complete') is True and marks.get('doc_split_batches') == windows) or (
            windows == 1 and marks.get('doc_split_complete') is None and marks.get('doc_split_batches') is None)
        entry['native_complete'] = split_ok and marks.get('finish_reason') == 'stop' and marks.get('returned_pages') == count
        if not entry['native_complete']:
            entry['status'] = 'native_incomplete'
            continue
        entry['status'] = 'complete'
        if len(membership) == 1 and entry['seconds'] is not None:
            group = next(iter(membership))
            groups[group].update(homogeneous_http_parts=1, homogeneous_http_pages=count,
                                 homogeneous_http_seconds=entry['seconds'])
        text = response['choices'][0]['message']['content']
        # Count/output placement uses original unmodified text. Ignore any
        # unsupported preamble separately so it cannot shift scoring by a page.
        page_text = text[text.index('<PAGE>'):]
        blocks = defaultdict(list)
        for block in processor._parse_blocks(page_text, page_base=first):
            blocks[block['page']].append(block)
        tables = table_index(processor.convert(page_text))
        bad_markers = set(marks['incorrect_marker_positions'])
        bad_codes = set(marks['incorrect_check_positions'])
        for page in source:
            number = page['number']
            totals = groups[group_key(dpi, page)]
            totals.update(scored_pages=1, records_in_position=int(number not in bad_markers),
                          checks_in_position=int(number not in bad_codes),
                          both_markers_in_position=int(number not in bad_markers and number not in bad_codes))
            gold, observed = exact_page_content(page, blocks[number], totals)
            received[number] = (part['part'], first, tables, gold, observed)

    continuations = []
    for first, second in zip(pages, pages[1:]):
        if not second['table']['continuation']:
            continue
        if first['table']['id'] != second['table']['id']:
            raise ValueError('Source continuation has inconsistent table IDs')
        left = received.get(first['number'])
        right = received.get(second['number'])
        if not left or not right:
            continue
        across_requests = left[0] != right[0]
        across_windows = (second['number'] - left[1]) % 3 == 0
        expected = left[3] + right[3]
        candidates = left[2].get(tuple(row[0] for row in expected), [])
        continuations.append(dict(pages=[first['number'], second['number']],
            mode=('across_requests' if across_requests else 'across_windows' if across_windows else 'same_window'),
            rows_complete_in_position=left[3] == left[4] and right[3] == right[4],
            single_table_correct_sequence=not across_requests and len(candidates) == 1,
            single_table_exact=not across_requests and len(candidates) == 1 and candidates[0] == expected))
    for totals in groups.values():
        if 'homogeneous_http_seconds' in totals:
            totals['homogeneous_http_seconds'] = round(totals['homogeneous_http_seconds'], 3)
    return dict(source_pages=len(pages), native_complete_parts=sum(p.get('native_complete', False) for p in outcomes),
                planned_parts=len(parts), planned_pages=sum(p['page_count'] for p in parts), scored_pages=len(received),
                all_planned_pages_in_order=all(p.get('native_complete') and
                    p['native_and_markers']['page_order_correct'] and
                    not p['native_and_markers']['anchors_before_first_page'] for p in outcomes),
                first_post_to_last_response_seconds=round(
                    (max(end for _, end in clocks) - min(start for start, _ in clocks)).total_seconds(), 3)
                    if len(clocks) == len(parts) else None,
                groups=dict(sorted(groups.items())), parts=outcomes, continuations=continuations)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('truth', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('http_root', type=Path)
    args = parser.parse_args()
    report = evaluate(json.loads(args.truth.read_bytes()), json.loads(args.plan.read_bytes()),
                      lambda p: read_attempt(args.http_root / f"part-{p['part']:03d}", p))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report['all_planned_pages_in_order'] else 1)
