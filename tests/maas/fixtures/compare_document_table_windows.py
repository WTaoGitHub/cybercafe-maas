"""Compare a true table continuation inside and across a three-page window.

Run from the repository root with the MaaS and document requirements.

  python -B tests/maas/fixtures/compare_document_table_windows.py prepare SOURCE.pdf TRUTH.json OUT_DIR SAMPLE ROUTE
  python -B tests/maas/fixtures/compare_document_table_windows.py score TRUTH.json same RESPONSE.json
  python -B tests/maas/fixtures/compare_document_table_windows.py score TRUTH.json cross RESPONSE.json

The three source pages are A1, A2, and an independent but similar B. Keep them
in order and move one context page from the end to before A1 for the cross
case. Give two non-table source page numbers via --context-pages. Without
context page numbers, prepare inserts two blanks for a separate diagnostic.
This puts the A2/B negative control on the other kind of boundary.
For blank-page regression, save the prepare JSON and pass it to score with
--prepared. The scorer then checks the restored page slots and their content.
Freeze ordered row anchors and expected cells for groups a1, a2 and b before
inference. The score validates the real service output and measures structural
merges in final document Markdown separately from per-page OCR.
"""
import argparse
from collections import Counter
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace

import pypdfium2

from compare_business_document_crop import normalized_amount, table_rows
from verify_dense_zh_500 import TABLE, plain, processor, row_cells
from maas_platform.document_ocr import DocumentOCRAdapter
from maas_platform.document_output import parse_document_output

LAYOUTS = {'same': ('n1', 'a1', 'a2', 'b', 'n2'),
           'cross': ('n1', 'n2', 'a1', 'a2', 'b')}
SOURCE_GROUPS = ('a1', 'a2', 'b')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(source, truth, out, sample, route, context_pages=(None, None)):
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    tempfile.tempdir = str(out.resolve())
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    source_data = source.read_bytes()
    assert digest(source_data) == truth['source_pdf_sha256']
    pages = dict(zip(SOURCE_GROUPS, truth['source_pages'], strict=True))
    pages.update(zip(('n1', 'n2'), context_pages, strict=True))
    proofs, images = {}, {}
    with pypdfium2.PdfDocument(source_data) as original:
        blank_size = original[pages['a1'] - 1].get_size()
        for case, layout in LAYOUTS.items():
            with pypdfium2.PdfDocument.new() as selected:
                for group in layout:
                    if pages[group] is None:
                        selected.new_page(*blank_size)
                    else:
                        selected.import_pages(original, [pages[group] - 1])
                stream = BytesIO()
                selected.save(stream)
            pdf = stream.getvalue()
            ctx = SimpleNamespace(read_input=lambda: (pdf, 'application/pdf'),
                                  task={'parameters': {'dpi': 150}},
                                  model={'upstream_model': route}, check=lambda: None)
            raw, metas = DocumentOCRAdapter()._prepare(ctx)
            payload = json.loads(raw)
            assert len(metas) == 5 and payload['images_config'] == {'crop_mode': True}
            items = payload['messages'][0]['content']
            images[case] = {group: items[i]['image_url']['url'] for i, group in enumerate(layout)}
            (out / f'{sample}-{case}.json').write_bytes(raw)
            proofs[case] = {'page_map': [pages.get(k) for k in layout], 'request_sha256': digest(raw),
                            'request_bytes': len(raw), 'page_dimensions': [[p['width'], p['height']] for p in metas],
                            'prepared_pages': metas}
    assert images['same'] == images['cross'], 'Paired requests changed source or context pixel bytes'
    return {'source_sha256': digest(source_data), 'dpi': 150, 'inputs': proofs,
            'page_image_sha256': {k: digest(v.encode()) for k, v in images['same'].items()}}


def label_key(text):
    name = row_cells([text])[0].lstrip('-—–').rstrip(':：')
    return re.sub(r'^(?:[加减][:：]|[一二三四五六七八九十]+[、.]|\([一二三四五六七八九十]+\))', '', name)


def references(truth):
    result = {}
    for page in truth['anchors']:
        group = page['group']
        if group in result or not page['rows']:
            raise ValueError('Each group needs an ordered anchor list')
        result[group] = []
        for row in page['rows']:
            values = tuple(map(normalized_amount, row['values']))
            if not values or len(values) != len(row['column_labels']):
                raise ValueError('Each value needs a column label')
            result[group].append((label_key(row['label']), values, row['label']))
    if set(result) != set(SOURCE_GROUPS):
        raise ValueError('Expected a1, a2 and b')
    identities = [(key, values) for rows in result.values() for key, values, _ in rows]
    if len(identities) != len(set(identities)):
        raise ValueError('Two anchors have the same label and values')
    return result


def match_groups(groups, tables):
    refs = [(group, i, row) for group, rows in groups.items() for i, row in enumerate(rows)]
    label_counts = Counter(key for _, _, (key, _, _) in refs)
    keys = set(label_counts)
    lookup = {key: [] for key in keys}
    for table_idx, table in enumerate(tables):
        for row_idx, row in enumerate(table):
            for col_idx, label in enumerate(row):
                key = label_key(label)
                if key in lookup:
                    lookup[key].append(((table_idx, row_idx, col_idx), row[col_idx + 1:]))
    found = {group: [] for group in groups}
    for group, index, (key, values, label) in refs:
        width = len(values)
        candidates = []
        for location, cells in lookup[key]:
            local = cells[:width + 1]
            for i, cell in enumerate(local):
                if label_key(cell) in keys:
                    local = local[:i]
                    break
            actual = tuple(map(normalized_amount, local[-width:])) if len(local) >= width else ()
            candidates.append((location, actual))
        exact = [candidate for candidate in candidates if candidate[1] == values]
        match = exact[0] if len(exact) == 1 else None
        if not exact and label_counts[key] == 1 and len(candidates) == 1:
            match = candidates[0]
        actual = match[1] if match else ()
        found[group].append({'anchor': label, 'ordinal': index, 'position': match[0] if match else None,
                             'key_fields_correct': sum(a == b for a, b in zip(values, actual)),
                             'key_fields_total': width, 'observed': actual})
    return found


def summarize(groups):
    result = {}
    for group, matches in groups.items():
        positions = [match['position'] for match in matches if match['position'] is not None]
        result[group] = {'anchors_found': len(positions), 'anchors_total': len(matches),
                         'order_of_visible_anchors': len(positions) >= 2 and positions == sorted(set(positions)),
                         'tables': sorted({p[0] for p in positions}),
                         'key_fields_correct': sum(m['key_fields_correct'] for m in matches),
                         'key_fields_total': sum(m['key_fields_total'] for m in matches)}
    return result


def document_tables(md):
    return [list(table_rows([{'label': 'table', 'content': markup}]))
            for markup in TABLE.findall(md)]


def rendered_table_page_groups(raw):
    """Trace source pages contributing rows to a single rendered HTML table."""
    blocks = processor._merge_adjacent_titles(processor._parse_blocks(raw))
    groups = []
    for members in processor._build_groups(blocks):
        tables = [blocks[index] for index in members
                  if processor._base_type(blocks[index]['label']) == 'table']
        pages = sorted({table['page'] for table in tables if processor.TR_RE.search(table['content'])})
        if len(pages) > 1:
            rendered = processor._render_blocks(blocks, [members])
            if sum(len(TABLE.findall(fragment)) for fragment in rendered) == 1:
                groups.append(pages)
    return groups


def score(truth, case, envelope, prepared_pages=None):
    layout = LAYOUTS[case]
    refs = references(truth)
    parsed = parse_document_output({'envelope': envelope,
                                    'pages': prepared_pages if prepared_pages is not None else [{} for _ in layout],
                                    'provenance': {}, 'parameters': {}})
    raw, native_tags = {}, {}
    for group in SOURCE_GROUPS:
        blocks = [b for b in parsed['pages'][layout.index(group)]['blocks']
                  if processor._base_type(b['label']) == 'table']
        raw[group] = match_groups({group: refs[group]}, [list(table_rows([block])) for block in blocks])[group]
        native_tags[group] = [block['label'] for block in blocks]
    tables = document_tables(parsed['markdown'])
    merged = match_groups(refs, tables)
    final = summarize(merged)
    # Raw marker indices can be shifted when scoring a restored blank layout.
    page_groups = [] if prepared_pages is not None else rendered_table_page_groups(parsed['raw_output'])
    a1, a2, b = (set(final[key]['tables']) for key in SOURCE_GROUPS)
    enough = all(final[key]['anchors_found'] >= min(3, final[key]['anchors_total'])
                 for key in ('a1', 'a2'))
    if enough:
        shared = a1 & a2
        positive = 'merged' if len(a1 | a2) == 1 else 'partial' if shared else 'missed'
    else:
        positive = 'unresolved'
    all_positions = [row['position'] for group in SOURCE_GROUPS for row in merged[group]
                     if row['position'] is not None]
    left = layout.index('a1') + 1
    right = layout.index('a2') + 1
    independent = layout.index('b') + 1
    joined_independent = any(independent in pages and ({left, right} & set(pages)) for pages in page_groups)
    if (a1 | a2) & b or joined_independent:
        negative = 'false_merge'
    elif enough and final['b']['anchors_found'] >= min(3, final['b']['anchors_total']):
        negative = 'separate'
    else:
        negative = 'unresolved'
    return {'pages': parsed['page_count'], 'windows': parsed['window_count'],
            'blank_slots': [i for i, p in enumerate(parsed['pages'], 1) if not p['blocks'] and not p['markdown']],
            'positive_boundary': [left, right], 'negative_boundary': [right, independent],
            'positive': positive, 'negative': negative, 'native_tags': native_tags,
            'rendered_table_page_groups': page_groups,
            'raw_pages': summarize(raw), 'markdown': final, 'markdown_table_count': len(tables),
            'markdown_anchor_order': len(all_positions) >= 2 and all_positions == sorted(set(all_positions)),
            'raw_details': raw, 'markdown_details': merged}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('prepare')
    build.add_argument('source', type=Path)
    build.add_argument('truth', type=Path)
    build.add_argument('out', type=Path)
    build.add_argument('sample')
    build.add_argument('route')
    build.add_argument('--context-pages', nargs=2, type=int, default=(None, None))
    measure = commands.add_parser('score')
    measure.add_argument('truth', type=Path)
    measure.add_argument('case', choices=LAYOUTS)
    measure.add_argument('response', type=Path)
    measure.add_argument('--prepared', type=Path)
    args = parser.parse_args()
    truth = json.loads(args.truth.read_bytes())
    if args.command == 'prepare':
        result = prepare(args.source, truth, args.out, args.sample, args.route, args.context_pages)
    else:
        pages = json.loads(args.prepared.read_bytes())['inputs'][args.case]['prepared_pages'] if args.prepared else None
        result = score(truth, args.case, json.loads(args.response.read_bytes()), pages)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
