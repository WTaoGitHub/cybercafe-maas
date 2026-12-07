"""Approved layout parsing; no external files, image links or invented confidence."""
import re
from . import _unlimited_postprocess as upstream
from .errors import ServiceError

POSTPROCESSOR_REVISION = '64e6f066023b305ab03860603a9cf358a8b70148'
POSTPROCESSOR_SHA256 = 'fb38738cd5f09625fb1095d201533b6059a85820bca99c4262347cc7b078a782'
PAGES_PER_WINDOW = 3


def markdown(text):
    # No crop artifacts are produced; remove only the upstream converter's placeholder links.
    return re.sub(r'!\[\]\(page\d+_\d+_\d+_\d+_\d+\.jpg\)', '[image omitted]', upstream.convert(text))


def _empty_blank_fragment(fragment):
    if not upstream.STRAY_TOKEN_RE.sub('', fragment).strip():
        return True
    blocks = upstream._parse_blocks('<PAGE>' + fragment)
    return bool(blocks) and all(block['label'] in upstream.IMAGE_LABELS
                               and not upstream.STRAY_TOKEN_RE.sub('', block['content']).strip() for block in blocks)


def _blank_slots_match(blank, fragments):
    return all(_empty_blank_fragment(body) for is_blank, body in zip(blank, fragments) if is_blank)


def _trimmed_blank_prefix(metadata, window, blank):
    if metadata.get('doc_split_implementation') != 'contiguous-pages-v3':
        return 0
    reused = window in metadata.get('doc_split_reused_batches', [])
    if window and not reused and metadata.get('doc_split_overlap_pages') != 0:
        return 0
    evidence = list(zip(metadata.get('doc_split_batch_marker_counts', []),
                        metadata.get('doc_split_batch_page_counts', []),
                        metadata.get('doc_split_batch_heads', [])))
    if window >= len(evidence):
        return 0
    markers, bodies, head = evidence[window]
    # The owned body count is after SGLang trims leading empties. A reused
    # window opens with a real body whose preceding marker was hidden.
    trimmed = markers + int(reused) - bodies
    prefix_markers = trimmed + 1 - int(reused)
    if (bodies >= len(blank) and 0 < trimmed < len(blank) and all(blank[:trimmed])
            and re.match(rf'(?:<PAGE>\s*){{{prefix_markers}}}', head.lstrip())):
        return trimmed
    return 0


def _align_blank_pages(text, marks, pages, metadata):
    if not any(page.get('_rendered_blank') is True for page in pages):
        return text
    ends = [mark.start() for mark in marks[1:]] + [len(text)]
    aligned = []
    for start in range(0, len(pages), PAGES_PER_WINDOW):
        stop = start + PAGES_PER_WINDOW
        blank = [page.get('_rendered_blank') is True for page in pages[start:stop]]
        if not any(blank):
            aligned.extend(text[mark.start():end] for mark, end in zip(marks[start:stop], ends[start:stop]))
            continue
        fragments = [text[mark.end():end] for mark, end in zip(marks[start:stop], ends[start:stop])]
        if not _blank_slots_match(blank, fragments):
            trimmed = _trimmed_blank_prefix(metadata, start // PAGES_PER_WINDOW, blank)
            # Undo only the measured leading trim, without stealing another window's content.
            if not trimmed or any(upstream.STRAY_TOKEN_RE.sub('', body).strip() for body in fragments[-trimmed:]):
                raise ValueError('ambiguous blank page alignment')
            fragments = [''] * trimmed + fragments[:-trimmed]
            if not _blank_slots_match(blank, fragments) or any(
                not upstream.STRAY_TOKEN_RE.sub('', body).strip()
                for is_blank, body in zip(blank, fragments) if not is_blank
            ):
                raise ValueError('incomplete blank page alignment')
        aligned.extend('<PAGE>' + ('' if is_blank else body) for is_blank, body in zip(blank, fragments))
    return ''.join(aligned)


def parse_document_output(value):
    envelope, pages = value['envelope'], value['pages']
    try:
        choices = envelope['choices']
        if len(choices) != 1 or choices[0]['finish_reason'] != 'stop':
            raise ValueError('incomplete document')
        text = choices[0]['message']['content']
        if not isinstance(text, str) or not text or len(text.encode()) > 4 * 1024**2:
            raise ValueError('output limit')
        marks = list(upstream.PAGE_SPLIT_RE.finditer(text))
        if len(marks) != len(pages) or upstream.STRAY_TOKEN_RE.sub('', text[:marks[0].start()]).strip():
            raise ValueError('page count mismatch')
        metadata = envelope.get('metadata') or {}
        expected_windows = (len(pages) + PAGES_PER_WINDOW - 1) // PAGES_PER_WINDOW
        if expected_windows > 1 and metadata.get('doc_split_complete') is not True:
            raise ValueError('missing window completion evidence')
        if 'doc_split_complete' in metadata and metadata['doc_split_complete'] is not True:
            raise ValueError('incomplete windows')
        windows = metadata.get('doc_split_batches', 1)
        planned_windows = metadata.get('doc_split_planned_batches', expected_windows)
        if (type(windows) is not int or windows != expected_windows
                or type(planned_windows) is not int or planned_windows != expected_windows):
            raise ValueError('invalid window count')
        if any(metadata.get(key, []) != [] for key in ('doc_split_unstarted_batches', 'doc_split_incomplete_batches')):
            raise ValueError('incomplete windows')
        ordered_text = _align_blank_pages(text, marks, pages, metadata)
        if ordered_text != text:
            marks = list(upstream.PAGE_SPLIT_RE.finditer(ordered_text))
        blocks = upstream._parse_blocks(ordered_text)
        if len(blocks) > 10000:
            raise ValueError('block limit')
        output_pages = [{**{k: v for k, v in page.items() if k != '_rendered_blank'}, 'blocks': []}
                        for page in pages]
        for block in blocks:
            number = block['page']
            if not 1 <= number <= len(pages):
                raise ValueError('invalid page reference')
            bbox = block['bbox']
            if bbox is not None:
                if not (len(bbox) == 4 and all(0 <= n <= 1000 for n in bbox)
                        and bbox[0] <= bbox[2] and bbox[1] <= bbox[3]):
                    raise ValueError('invalid layout coordinates')
                block['bbox'] = list(bbox)
            block = {k: v for k, v in block.items() if k != 'page'}
            output_pages[number - 1]['blocks'].append(block)
        for index, page in enumerate(output_pages):
            end = marks[index + 1].start() if index + 1 < len(marks) else len(ordered_text)
            page['markdown'] = markdown(ordered_text[marks[index].start():end])
        return {'schema_version': 'unlimited-ocr-2.document.v1', 'provenance': value['provenance'],
            'parameters': value['parameters'], 'page_count': len(pages), 'pages': output_pages,
            'coordinate_space': 'normalized_0_1000_on_rendered_page',
            'raw_output': text, 'markdown': markdown(ordered_text), 'image_extraction': False,
            'window_count': windows}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ServiceError('OUTPUT_INVALID', 'Document output is incomplete or has invalid layout', 422) from None
