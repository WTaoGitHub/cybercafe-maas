"""Send a prepared document plan to GPUStack, sequentially, once per part.

Usage: python -B run_segmented_gateway_probe.py PARTS_DIR NEW_HTTP_ROOT
Use the same GPUSTACK_BASE_URL and GPUSTACK_API_KEY as run_gateway_document_probe.
After a client interruption use --resume only on the original output directory.
An unknown or rejected attempt blocks further submissions. Each part keeps its
raw response and transport timings; state.json gives the document-level view.
"""
import argparse
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys

from run_gateway_document_probe import submit, utc


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def product_summary(response):
    try:
        envelope = json.loads(response.read_bytes())
        choice, = envelope['choices']
        content = choice['message']['content']
        if not isinstance(content, str):
            raise ValueError('Missing text response')
        metadata = envelope.get('metadata') or {}
        return dict(returned_pages=content.count('<PAGE>'), finish_reason=choice.get('finish_reason'),
                    doc_split_complete=metadata.get('doc_split_complete'),
                    doc_split_batches=metadata.get('doc_split_batches'))
    except (KeyError, ValueError, TypeError, AttributeError):
        return dict(returned_pages=None, finish_reason=None, doc_split_complete=None, doc_split_batches=None)


def part_summary(directory, part):
    value = {key: part[key] for key in ('part', 'first_page', 'last_page', 'page_count')}
    statefile = directory / 'state.json'
    if not statefile.is_file():
        return {**value, 'transport_confirmed': False, 'phase': 'missing_transport_record'}
    state = json.loads(statefile.read_bytes())
    value.update({k: state.get(k) for k in ('phase', 'http_status', 'elapsed_seconds', 'start_utc', 'end_utc',
                                             'request_bytes', 'request_sha256', 'response_bytes', 'response_sha256',
                                             'client_posts', 'body_bytes_sent')})
    response = directory / 'response.bin'
    confirmed = (state['phase'] == 'finished' and state.get('client_posts') == 1
                 and 200 <= state.get('http_status', 0) < 300
                 and state.get('request_sha256') == part['request_sha256']
                 and response.is_file() and digest(response) == state.get('response_sha256'))
    if confirmed:
        value.update(product_summary(response))
    return {**value, 'transport_confirmed': confirmed}


def run(source, root, url, key, timeout, resume=False):
    plan_file = source / 'plan.json'
    plan_hash = digest(plan_file)
    plan = json.loads(plan_file.read_bytes())
    next_page = 1
    for index, p in enumerate(plan['parts'], 1):
        if (p['part'] != index or p['filename'] != f'part-{index:03}.json' or p['first_page'] != next_page
                or p['last_page'] != next_page + p['page_count'] - 1 or p['page_count'] < 1
                or not 0 < p['request_bytes'] <= plan['max_bytes']):
            raise ValueError('Invalid part plan')
        path = source / p['filename']
        if path.stat().st_size != p['request_bytes'] or digest(path) != p['request_sha256']:
            raise ValueError('Input checksum mismatch')
        next_page = p['last_page'] + 1
    if not plan['parts'] or next_page != plan['page_count'] + 1:
        raise ValueError('Incomplete part plan')
    if not resume:
        root.mkdir(mode=0o700)
    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        summary_file = root / 'state.json'
        start = utc()
        if resume:
            prior = json.loads(summary_file.read_bytes())
            if prior['plan_sha256'] != plan_hash:
                raise ValueError('Resume plan has changed')
            start = prior['start_utc']
        state = dict(pid=os.getpid(), plan_sha256=plan_hash, start_utc=start, resumed=resume,
                     planned_parts=len(plan['parts']), active_part=None, parts=[])

        def save(phase):
            now = utc()
            state.update(phase=phase, updated_utc=now,
                         wall_seconds=round((datetime.fromisoformat(now)-datetime.fromisoformat(start)).total_seconds(), 3),
                         http_seconds=round(sum(p.get('elapsed_seconds') or 0 for p in state['parts']), 3))
            tmp = root / 'state.pending'
            tmp.write_text(json.dumps(state, indent=2) + '\n', encoding='utf-8')
            tmp.replace(summary_file)

        # A crashed process can leave an active directory without a confirmed
        # HTTP response. Never replay it, even when the root summary is stale.
        saved = [root / f'part-{p["part"]:03}' for p in plan['parts']]
        if any(b.exists() and not a.exists() for a, b in zip(saved, saved[1:])):
            raise ValueError('Part directories do not form a contiguous prefix')
        save('running')
        for p, directory in zip(plan['parts'], saved):
            state['active_part'] = p['part']
            save('running')
            if not directory.exists():
                try:
                    submit(source / p['filename'], directory, url, key, timeout)
                except (OSError, ValueError) as exc:
                    state['error_type'] = type(exc).__name__
                    save('stopped')
                    return 2
            result = part_summary(directory, p)
            state['parts'].append(result)
            if not result['transport_confirmed']:
                save('stopped')
                return 2
        state['active_part'] = None
        save('finished')
        return 0
    finally:
        os.close(lock)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('parts_directory', type=Path)
    parser.add_argument('http_root', type=Path)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--timeout-seconds', type=float, default=10800)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = run(args.parts_directory, args.http_root, os.environ['GPUSTACK_BASE_URL'],
                     os.environ['GPUSTACK_API_KEY'], args.timeout_seconds, args.resume)
    except (KeyError, ValueError, OSError) as exc:
        print(f'Unable to submit the validated plan: {type(exc).__name__}', file=sys.stderr)
        sys.exit(1)
    sys.exit(result)
