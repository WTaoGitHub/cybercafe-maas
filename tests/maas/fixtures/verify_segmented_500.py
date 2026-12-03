"""Score independently submitted GPUStack requests in original PDF page order.

Run: python -B verify_segmented_500.py PLAN MANIFEST HTTP_ROOT [--truth TRUTH]
         [--details NEW_FILE]
HTTP_ROOT/part-001/{state.json,response.bin} holds one client attempt per part.
Stdout is a summary. Exit 0 requires all native completions, page counts and
both strict source markers in position. Text and table scores are independent.
Plans with control_boundaries score only the middle pair of each six-page
request, after applying the pinned converter to that one native response.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata

from verify_dense_zh_500 import COLUMNS, numbered_rows, processor, score_content, table_index
from verify_long_document_probe import find_ids, verify as verify_part


def validate_plan(plan, manifest):
    pages = manifest['pages']
    if (plan['page_count'] != len(pages) or not pages
            or plan['source_request_sha256'] != manifest['request_sha256']
            or plan['source_request_bytes'] != manifest['request_bytes']):
        raise ValueError('Plan does not refer to this rendered PDF')
    controls = plan.get('control_boundaries')
    if controls is not None:
        if not controls or len(controls) != len(plan['parts']) or len(set(controls)) != len(controls):
            raise ValueError('Each control must identify one distinct original page break')
        for index, (left, part) in enumerate(zip(controls, plan['parts']), 1):
            if (left % 3 or left < 3 or left + 3 > len(pages)
                    or part['part'] != index or part['target_break_after_page'] != left
                    or (part['first_page'], part['last_page'], part['page_count']) != (left - 2, left + 3, 6)
                    or not 0 < part['request_bytes'] <= plan['max_bytes']):
                raise ValueError('Expected three original pages on either side of the target break')
        return
    next_page = 1
    for index, part in enumerate(plan['parts'], 1):
        if (part['part'] != index or part['first_page'] != next_page
                or not 1 <= part['page_count'] == part['last_page'] - next_page + 1
                or not 0 < part['request_bytes'] <= plan['max_bytes']
                or (index < len(plan['parts']) and part['page_count'] % 3)):
            raise ValueError('Plan has a gap, overlap, misaligned boundary or oversized part')
        next_page = part['last_page'] + 1
    if next_page != len(pages) + 1:
        raise ValueError('Plan does not cover the original page count')


def read_attempt(directory, part):
    state_file = directory / 'state.json'
    if not state_file.is_file():
        return 'no_client_state', None, {}
    state = json.loads(state_file.read_bytes())
    if state['request_bytes'] != part['request_bytes'] or state['client_posts'] not in (0, 1):
        raise ValueError('Client state differs from the planned request')
    if state['phase'] != 'finished':
        return 'unknown_completion', None, state
    if state['client_posts'] != 1:
        raise ValueError('Finished client did not record exactly one POST')
    raw = (directory / 'response.bin').read_bytes()
    if len(raw) != state['response_bytes'] or hashlib.sha256(raw).hexdigest() != state['response_sha256']:
        raise ValueError('Response differs from the transport record')
    if state['http_status'] != 200:
        return 'http_error', None, state
    if (state['body_bytes_sent'] != part['request_bytes']
            or state['request_sha256'] != part['request_sha256']):
        raise ValueError('Successful request differs from the planned bytes')
    try:
        return 'received', json.loads(raw), state
    except ValueError:
        return 'invalid_response', None, state


def diagnostic_ids(fragment, label, width):
    # Only typographical normalizations and omitted leading zeros. Never guess
    # digits from similar-looking OCR characters, other pages, or neighbor order.
    visible = processor.BLOCK_RE.sub(' ', unicodedata.normalize('NFKC', fragment))
    pattern = rf'(?<![a-z]){label}[\s*_|`.:=\-]*([0-9]{{1,{width}}})(?![0-9])'
    return [value.zfill(width) for value in re.findall(pattern, visible, re.I)]


def inspect_markers(pages, content, checks_by_id):
    prefix, *fragments = processor.PAGE_SPLIT_RE.split(content)
    counters = Counter()
    examples = []
    for truth, fragment in zip(pages, fragments):
        number, check = truth['number'], truth['check'].split()[1]
        ids = diagnostic_ids(fragment, 'RECORD', 3)
        codes = diagnostic_ids(fragment, 'CHECK', 4)
        record_ok = set(ids) == {f'{number:03d}'}
        check_ok = set(codes) == {check}
        conflicting = (any(int(n) != number for n in ids)
                       or any(code in checks_by_id and checks_by_id[code] != number for code in codes))
        counters.update(record_correct=record_ok, check_correct=check_ok,
                        both_correct=record_ok and check_ok,
                        either_correct_without_known_conflict=(record_ok or check_ok) and not conflicting)
        if not record_ok or not check_ok:
            examples.append({'page': number, 'expected_check': check, 'record_ids': ids[:4],
                             'check_codes': codes[:4], 'known_conflict': conflicting})
    return {'returned_page_markers': len(fragments), 'counts': dict(counters),
            'anchors_before_first_page': bool(diagnostic_ids(prefix, 'RECORD', 3)
                                              or diagnostic_ids(prefix, 'CHECK', 4)),
            'mismatch_examples': examples[:5]}, examples


def score_boundaries(truth, contents, segment_ends, details):
    # Parsing each delivered Markdown independently avoids inventing a join
    # between adjacent HTML fragments from separate requests.
    tables = defaultdict(list)
    for content in contents:
        for row_ids, candidates in table_index(processor.convert(content)).items():
            tables[row_ids].extend(candidates)
    groups = {'across_requests': [], 'inside_request_across_windows': []}
    for boundary in details['boundaries']:
        left, right = boundary['pages']
        rows = [tuple(row[key] for key in COLUMNS)
                for page in truth['pages'][left - 1:right] for row in page['table']['rows']]
        candidates = tables.get(tuple(row[0] for row in rows), [])
        boundary['per_request_markdown_single_table_exact'] = len(candidates) == 1 and candidates[0] == rows
        boundary['per_request_markdown_single_table_correct_sequence'] = len(candidates) == 1
        group = 'across_requests' if left in segment_ends else 'inside_request_across_windows'
        groups[group].append(boundary)
    summary = {}
    for key, boundaries in groups.items():
        counts = {field: sum(b[field] for b in boundaries) for field in (
            'per_page_rows_and_order_exact', 'native_cross_append',
            'postprocessed_single_table_correct_sequence', 'postprocessed_single_table_exact',
            'per_request_markdown_single_table_correct_sequence', 'per_request_markdown_single_table_exact')}
        examples = [b for b in boundaries if not b['postprocessed_single_table_exact']]
        summary[key] = {'expected': len(boundaries), **counts, 'failure_examples': examples[:5]}
        if key == 'across_requests':
            summary[key]['all_boundaries'] = boundaries
    return summary


def evaluate_controls(plan, manifest, get_attempt, truth):
    if not truth:
        raise ValueError('Dense document truth is required for the paired table controls')
    groups = []
    for item in plan['parts']:
        first, last, left = item['first_page'], item['last_page'], item['target_break_after_page']
        pair = truth['pages'][left-1:left+1]
        if not pair[1]['table']['continuation'] or pair[0]['table']['id'] != pair[1]['table']['id']:
            raise ValueError('Control does not refer to a known continued source table')
        status, response, state = get_attempt(item)
        group = {'part': item['part'], 'source_pages': [first, last], 'target_pages': [left, left+1],
                 'source_table': pair[0]['table']['id'], 'status': status, 'verified': False,
                 'http_status': state.get('http_status'), 'seconds': state.get('elapsed_seconds'),
                 'request_sha256': state.get('request_sha256'), 'response_sha256': state.get('response_sha256'),
                 'target_assessed': False}
        groups.append(group)
        if status != 'received':
            continue
        anchors = verify_part({'pages': manifest['pages'][first-1:last]}, response, first_page=first)
        group['native_and_strict_anchors'] = anchors
        if 'returned_pages' not in anchors:
            group['status'] = 'invalid_ocr_envelope'
            continue
        group['native_complete'] = (anchors['finish_reason'] == 'stop' and anchors['doc_split_complete'] is True
                                    and anchors['doc_split_batches'] == 2)
        group['status'] = 'complete' if group['native_complete'] else 'native_incomplete'
        group['verified'] = anchors['verified']
        if anchors['returned_pages'] != 6:
            continue
        text = response['choices'][0]['message']['content']
        blocks = processor._parse_blocks(text, page_base=first)
        gold, raw = [], []
        for page in pair:
            page_blocks = [b for b in blocks if b['page'] == page['number']]
            rows = [row for block in page_blocks for row in numbered_rows(block['content'])]
            expected = [tuple(row[key] for key in COLUMNS) for row in page['table']['rows']]
            gold.extend(expected)
            raw.append({'page': page['number'], 'table_labels': [b['label'] for b in page_blocks
                        if processor._base_type(b['label']) == 'table'],
                        'row_sequence_ok': [row[0] for row in rows] == [row[0] for row in expected],
                        'four_columns_and_order_exact': rows == expected})
        tables = table_index(processor.convert(text))
        matches = tables.get(tuple(row[0] for row in gold), [])
        group.update(target_assessed=True, raw_page_results=raw,
                     correct_row_sequence_on_both_pages=all(p['row_sequence_ok'] for p in raw),
                     four_columns_and_order_on_both_pages=all(p['four_columns_and_order_exact'] for p in raw),
                     single_table_correct_sequence=len(matches) == 1,
                     single_table_four_columns_exact=len(matches) == 1 and matches[0] == gold)

    return {'mode': 'six_page_paired_controls', 'controls_planned': len(groups), 'controls': groups,
            'native_complete_controls': sum(g.get('native_complete', False) for g in groups),
            'verified_all_parts': all(g['verified'] for g in groups),
            'assessed_controls': sum(g['target_assessed'] for g in groups),
            'single_table_correct_sequence': sum(g.get('single_table_correct_sequence', False) for g in groups),
            'single_table_four_columns_exact': sum(g.get('single_table_four_columns_exact', False) for g in groups)}, {}


def evaluate(plan, manifest, get_attempt, truth=None):
    validate_plan(plan, manifest)
    pages = manifest['pages']
    if truth and (truth.get('window_pages') != 3
                  or [(p['number'], p['marker'], p['check']) for p in truth['pages']]
                  != [(p['number'], p['marker'], p['check']) for p in pages]):
        raise ValueError('Content truth and PDF page manifest differ')
    if 'control_boundaries' in plan:
        return evaluate_controls(plan, manifest, get_attempt, truth)
    parts, texts, diagnostics, clock_times = [], [], [], []
    marker_totals = Counter()
    record_ids = Counter()
    checks_by_id = {p['check'].split()[1]: p['number'] for p in pages}
    completed_http_seconds = 0.
    for item in plan['parts']:
        first, last = item['first_page'], item['last_page']
        source = pages[first-1:last]
        status, response, state = get_attempt(item)
        part = {'part': item['part'], 'first': first, 'last': last, 'status': status,
                'http_status': state.get('http_status'), 'seconds': state.get('elapsed_seconds')}
        parts.append(part)
        if state.get('phase') == 'finished':
            completed_http_seconds += state['elapsed_seconds']
        if state.get('start_utc') and state.get('end_utc'):
            clock_times.append(tuple(datetime.fromisoformat(state[k]) for k in ('start_utc', 'end_utc')))
        if status != 'received':
            continue
        result = verify_part({'pages': source}, response, first_page=first)
        part['native_and_strict_anchors'] = result
        if 'returned_pages' not in result:
            part['status'] = 'invalid_ocr_envelope'
            continue
        windows = result['expected_windows']
        split_ok = result['doc_split_complete'] is True and result['doc_split_batches'] == windows
        if windows == 1 and result['doc_split_complete'] is None and result['doc_split_batches'] is None:
            split_ok = True
        part['native_complete'] = split_ok and result['finish_reason'] == 'stop'
        part['status'] = 'complete' if part['native_complete'] else 'native_incomplete'
        text = response['choices'][0]['message']['content']
        for fragment in text.split('<PAGE>')[1:]:
            record_ids.update(int(value) for value in find_ids('RECORD', 3, fragment))
        markers, errors = inspect_markers(source, text, checks_by_id)
        marker_totals.update(markers['counts'])
        diagnostics.extend(errors)
        part['normalized_anchor_diagnostics'] = markers
        if markers['returned_page_markers'] == len(source):
            texts.append(text)

    all_parts = len(parts)
    native = [p['native_and_strict_anchors'] for p in parts if 'native_and_strict_anchors' in p]
    complete = sum(p.get('native_complete', False) for p in parts)
    received_all = len(native) == all_parts and all('returned_pages' in v for v in native)
    expected_ids = {p['number'] for p in pages}
    detailed = {}
    summary = {
        'expected_pages': len(pages), 'planned_parts': all_parts, 'native_complete_parts': complete,
        'reported_ocr_parts': sum('returned_pages' in v for v in native),
        'observed_strict_page_markers': sum(v.get('returned_pages', 0) for v in native),
        'strict_two_anchors_in_position': sum(v.get('pages_with_both_anchors_in_position', 0) for v in native),
        'missing_record_ids': sorted(expected_ids - record_ids.keys()) if received_all else None,
        'duplicated_record_ids_in_observed_responses': sorted(n for n, count in record_ids.items() if count > 1),
        'unexpected_record_ids_in_observed_responses': sorted(record_ids.keys() - expected_ids),
        'verified_all_parts': len(native) == all_parts and all(v['verified'] for v in native),
        'all_record_ids_in_order': len(native) == all_parts and all(v.get('page_order_correct') for v in native),
        'all_check_codes_in_order': len(native) == all_parts and all(v.get('check_order_correct') for v in native),
        'normalized_marker_totals': dict(marker_totals), 'marker_mismatch_examples': diagnostics[:5],
        'sum_completed_http_seconds': round(completed_http_seconds, 3),
        'parts': parts, 'dense_content_assessed': False,
    }
    if len(clock_times) == all_parts:
        summary['first_post_to_last_response_seconds'] = round(
            (max(end for _, end in clock_times) - min(start for start, _ in clock_times)).total_seconds(), 3)
    if truth and len(texts) == all_parts:
        # This is text-only assembly. Native completion remains per real request.
        content, detailed = score_content(truth, '\n'.join(texts))
        segment_ends = {p['last'] for p in parts[:-1]}
        summary.update(dense_content_assessed=True, body=content['body'], tables=content['tables'],
                       scoring=content['scoring'],
                       boundary_results=score_boundaries(truth, texts, segment_ends, detailed),
                       row_error_examples=[p for p in detailed['pages'] if not p['page_table_exact']][:3])
    detailed['all_marker_mismatches'] = diagnostics
    return summary, detailed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('http_root', type=Path)
    parser.add_argument('--truth', type=Path)
    parser.add_argument('--details', type=Path)
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_bytes())
        manifest = json.loads(args.manifest.read_bytes())
        truth = json.loads(args.truth.read_bytes()) if args.truth else None
        report, details = evaluate(plan, manifest,
                                   lambda p: read_attempt(args.http_root / f"part-{p['part']:03d}", p), truth)
        if args.details:
            with args.details.open('x', encoding='utf-8') as f:
                json.dump(details, f, indent=2, ensure_ascii=False)
                f.write('\n')
    except (KeyError, TypeError, ValueError, IndexError, OSError) as error:
        parser.exit(2, f'Unable to score this run: {error}\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report['verified_all_parts'] else 1)
