"""Split a render_gateway_500.py input by the exact serialized JSON byte budget.

Usage: python -B segment_gateway_500.py RENDERED_DIR NEW_PARTS_DIR --max-bytes N
Each part is a complete GPUStack request. The image bytes come directly from the
original request. Nonfinal parts end at a three-page window boundary, including
when this leaves some unused space. plan.json records inclusive 1-based ranges.
For paired controls, --control-boundaries 120 240 360 480 extracts three pages
on each side of each named break. Submit these part files individually.
"""

import argparse
import base64
import hashlib
import json
import os
import time
from pathlib import Path


IMAGE_START = b'{"type": "image_url", "image_url": {"url": "data:image/png;base64,'
IMAGE_END = b'"}}, '
WINDOW_PAGES = 3


def request_tail(count, per_page_tokens, parameters):
    prompt = {'type': 'text', 'text': '<PAGE><image>' * count + 'Multi page parsing.'}
    parameters = {**parameters, 'max_tokens': count * per_page_tokens}
    return json.dumps(prompt).encode() + b']}], ' + json.dumps(parameters).encode()[1:]


def segment(rendered, directory, limit, control_boundaries=()):
    started = time.monotonic()
    manifest = json.loads((rendered / 'manifest.json').read_bytes())
    pages, count = manifest['pages'], manifest['page_count']
    if count != len(pages) or not count or limit <= 0:
        raise ValueError('Invalid page count or byte limit')
    prefix = (b'{"model": ' + json.dumps(manifest['model']).encode() +
              b', "stream": false, "messages": [{"role": "user", "content": [')
    offsets = [0]
    for number, page in enumerate(pages, start=1):
        if page['number'] != number or page['png_bytes'] < 1:
            raise ValueError('Invalid page manifest')
        encoded_bytes = 4 * ((page['png_bytes'] + 2) // 3)
        offsets.append(offsets[-1] + len(IMAGE_START) + encoded_bytes + len(IMAGE_END))

    # Read the small JSON suffix first to retain all policy fields and check the
    # input format before creating output. Never load the complete request.
    with (rendered / 'request.json').open('rb') as source:
        size = os.fstat(source.fileno()).st_size
        tail_size = size - len(prefix) - offsets[-1]
        if size != manifest['request_bytes'] or not 0 < tail_size <= 1_048_576:
            raise ValueError('Source byte counts disagree with manifest')
        source.seek(size - tail_size)
        footer = source.read(tail_size)
        envelope = json.loads(prefix + footer)
        parameters = {k: v for k, v in envelope.items() if k not in ('model', 'stream', 'messages')}
        tokens, remainder = divmod(parameters['max_tokens'], count)
        if remainder or tokens <= 0 or request_tail(count, tokens, parameters) != footer:
            raise ValueError('Unrecognized full-document prompt or generation budget')

        def part_bytes(first, end):
            return len(prefix) + offsets[end] - offsets[first] + len(request_tail(end-first, tokens, parameters))

        ranges = []
        for boundary in control_boundaries:
            first, end = boundary - WINDOW_PAGES, boundary + WINDOW_PAGES
            if (boundary % WINDOW_PAGES or first < 0 or end > count
                    or (ranges and first < ranges[-1][1]) or part_bytes(first, end) > limit):
                raise ValueError('Control requires two windows within budget, in increasing disjoint ranges')
            ranges.append((first, end))
        first = count if control_boundaries else 0
        while first < count:
            end = first
            while end < count and part_bytes(first, end+1) <= limit:
                end += 1
            if end < count:
                end -= (end-first) % WINDOW_PAGES
            if end == first:
                raise ValueError(f'Next window at page {first+1} exceeds the byte budget')
            ranges.append((first, end))
            first = end

        source.seek(0)
        if source.read(len(prefix)) != prefix:
            raise ValueError('Unrecognized source request prefix')
        full_digest = hashlib.sha256(prefix)

        def hash_through(position):
            # Unselected pages in a control still contribute to the original
            # request checksum, so hash skipped bytes without saving a second copy.
            while source.tell() < position:
                chunk = source.read(min(1024 * 1024, position - source.tell()))
                if not chunk:
                    raise ValueError('Source ended before the requested page')
                full_digest.update(chunk)

        parts = []
        directory.mkdir(mode=0o700)
        created = []
        try:
            for index, (first, end) in enumerate(ranges, start=1):
                hash_through(len(prefix) + offsets[first])
                path = directory / f'part-{index:03d}.json'
                digest = hashlib.sha256(prefix)
                with path.open('xb') as out:
                    created.append(path)
                    out.write(prefix)
                    for page in pages[first:end]:
                        # Keep memory bounded to one rendered page; independently
                        # verify the copied PNG against the original render manifest.
                        length = 4 * ((page['png_bytes'] + 2) // 3)
                        item = source.read(len(IMAGE_START) + length + len(IMAGE_END))
                        if not item.startswith(IMAGE_START) or not item.endswith(IMAGE_END):
                            raise ValueError(f'Invalid image item for page {page["number"]}')
                        data = base64.b64decode(memoryview(item)[len(IMAGE_START):-len(IMAGE_END)], validate=True)
                        if len(data) != page['png_bytes'] or hashlib.sha256(data).hexdigest() != page['png_sha256']:
                            raise ValueError(f'PNG checksum mismatch for page {page["number"]}')
                        out.write(item)
                        digest.update(item)
                        full_digest.update(item)
                    tail = request_tail(end-first, tokens, parameters)
                    out.write(tail)
                    digest.update(tail)
                    written = out.tell()
                if written != part_bytes(first, end) or written > limit:
                    raise ValueError('Written request violates its byte plan')
                parts.append(dict(part=index, first_page=first+1, last_page=end, page_count=end-first,
                                  filename=path.name, request_bytes=written, request_sha256=digest.hexdigest()))
                if control_boundaries:
                    parts[-1]['target_break_after_page'] = control_boundaries[index-1]
            hash_through(size - tail_size)
            if source.read(tail_size + 1) != footer:
                raise ValueError('Source changed while splitting')
            full_digest.update(footer)
            if full_digest.hexdigest() != manifest['request_sha256']:
                raise ValueError('Source request checksum mismatch')
            plan = dict(page_count=count, max_bytes=limit, source_pdf_sha256=manifest['pdf_sha256'],
                        source_request_sha256=full_digest.hexdigest(), source_request_bytes=size,
                        segmentation_seconds=round(time.monotonic() - started, 4), parts=parts)
            if control_boundaries:
                plan['control_boundaries'] = list(control_boundaries)
            plan_path = directory / 'plan.json'
            with plan_path.open('x', encoding='utf-8') as out:
                created.append(plan_path)
                json.dump(plan, out, indent=2)
                out.write('\n')
        except BaseException:
            for path in created:
                path.unlink()
            directory.rmdir()
            raise
    return plan


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rendered_directory', type=Path)
    parser.add_argument('new_parts_directory', type=Path)
    parser.add_argument('--max-bytes', type=int, required=True)
    parser.add_argument('--control-boundaries', nargs='+', type=int, default=(),
                        help='Extract two consecutive three-page windows per named last page before a break')
    args = parser.parse_args()
    os.umask(0o077)
    result = segment(args.rendered_directory, args.new_parts_directory, args.max_bytes, args.control_boundaries)
    print(json.dumps(result), flush=True)
