"""Verify the ordered RECORD/CHECK anchors in a native GPUStack Chat response.

Run with Python 3: python verify_long_document_probe.py manifest.json response.json
Use '-' for a response on stdin. Prints only counts, page numbers and completion
status. Exit 0 requires every anchor and the engine's completion evidence.
"""
import argparse
import json
import re
import sys
from collections import Counter


def find_ids(label, width, text):
    # OCR may add Markdown emphasis, whitespace or table separators to an anchor.
    pattern = rf'(?<![a-z0-9]){label}[\s*_`|:.-]*([0-9]{{{width}}})(?![a-z0-9])'
    return re.findall(pattern, text, re.IGNORECASE)


def verify(manifest, response, window_pages=3, *, first_page=1):
    pages = manifest['pages']
    if not pages or window_pages < 1:
        raise ValueError('Expected input pages and a positive window size')
    checks = {}
    for number, page in enumerate(pages, start=first_page):
        if page['number'] != number or page['marker'] != f'RECORD {number:03d}':
            raise ValueError('Invalid manifest page order or marker')
        match = re.fullmatch(r'CHECK ([0-9]{4})', page['check'])
        if not match:
            raise ValueError('Invalid manifest check value')
        checks[number] = match[1]
    if len(set(checks.values())) != len(pages):
        raise ValueError('Manifest check values must be unique')

    windows = (len(pages) + window_pages - 1) // window_pages
    report = {'verified': False, 'expected_pages': len(pages), 'expected_windows': windows}
    if not isinstance(response, dict) or response.get('error') is not None:
        return {**report, 'error': 'upstream_error_or_invalid_envelope'}
    choices = response.get('choices')
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return {**report, 'error': 'expected_one_choice'}
    choice = choices[0]
    reason = choice.get('finish_reason')
    report['finish_reason'] = reason if reason in ('stop', 'length', 'abort', 'content_filter', None) else 'other'
    metadata = response.get('metadata')
    metadata = metadata if isinstance(metadata, dict) else {}
    complete, batches = metadata.get('doc_split_complete'), metadata.get('doc_split_batches')
    report['doc_split_complete'] = complete if type(complete) is bool else None
    report['doc_split_batches'] = batches if type(batches) is int else None
    message = choice.get('message')
    if not isinstance(message, dict) or not isinstance(message.get('content'), str):
        return {**report, 'error': 'missing_choice_content'}

    prefix, *segments = message['content'].split('<PAGE>')
    prefix_has_anchor = bool(find_ids('RECORD', 3, prefix) or find_ids('CHECK', 4, prefix))
    seen = Counter()
    marker_errors, check_errors = [], []
    matched_pages = 0
    for position, segment in enumerate(segments, start=first_page):
        markers = find_ids('RECORD', 3, segment)
        seen.update(int(marker) for marker in markers)
        marker_ok = position in checks and markers == [f'{position:03d}']
        check_ok = position in checks and find_ids('CHECK', 4, segment) == [checks[position]]
        if not marker_ok:
            marker_errors.append(position)
        if not check_ok:
            check_errors.append(position)
        if marker_ok and check_ok:
            matched_pages += 1

    order_ok = len(segments) == len(pages) and not marker_errors
    # An unsplit document normally has no doc_split metadata; a long one must have both fields.
    windows_ok = (windows == 1 and complete is None and batches is None) or (
        complete is True and type(batches) is int and batches == windows)
    report.update(
        returned_pages=len(segments), page_order_correct=order_ok,
        check_order_correct=(len(segments) == len(pages) and not check_errors),
        anchors_before_first_page=prefix_has_anchor,
        pages_with_both_anchors_in_position=matched_pages,
        missing_record_ids=sorted(checks.keys() - seen.keys()),
        duplicated_record_ids=sorted(number for number, count in seen.items() if count > 1),
        unexpected_record_ids=sorted(seen.keys() - checks.keys()),
        incorrect_marker_positions=marker_errors, incorrect_check_positions=check_errors,
        verified=(reason == 'stop' and windows_ok and order_ok and not prefix_has_anchor
                  and matched_pages == len(pages)),
    )
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=argparse.FileType('r', encoding='utf-8'))
    parser.add_argument('response', type=argparse.FileType('r', encoding='utf-8'))
    parser.add_argument('--window-pages', type=int, default=3)
    args = parser.parse_args()
    try:
        manifest = json.load(args.manifest)
        envelope = json.load(args.response)
        result = verify(manifest, envelope, args.window_pages)
    except (ValueError, TypeError, KeyError):
        result = {'verified': False, 'error': 'invalid_json_or_fixture'}
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result['verified'] else 1)
