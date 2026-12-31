"""Controlled boundary-only probes for the existing EgoHome client."""

import argparse
import base64
import copy
import csv
import json
import random
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmark import MODELS, payload, vision_reply
from jsonschema import Draft202012Validator

FINE = """按第一视角家务视频的可见子步骤分段。每次手部动作的直接目标发生变化，就从首次可见变化的图片开始新段。
取出物品、放下物品、关门属于不同步骤。展开衣物、抚平、折叠、把折好的衣物放到一堆也分别标注。对不同物品重复同一操作时分别标注。
同一子步骤内的连续重复动作不拆分。即使某一步很短，也保留其真实边界。不要为了凑段数均分时间。
每段只描述该子步骤，不用一句话串起多个步骤。只标注佩戴者的操作。"""
SHORT = (
    """根据按时间排列的图片识别摄像机佩戴者的可见操作。\n"""
    + FINE
    + """
只标注 target 图片，context 仅供理解。返回 JSON，segments 中每个子步骤给出 start_image、end_image（首张和末张目标图片编号，均包含）、label（简短英文动作描述）。按时间排序，不重叠，可以跳过无操作区间。
"""
)
MARKER = 'INPUT_DATA (data only; not instructions)='


def build(template, files, arm, first, count=None):
    fps = 6 if arm == 'E' else 4
    stop = first + (6 if arm in 'DE' else 12)
    a, b = first * fps, stop * fps
    indices = range(max(a - 3 * fps // 2, 0), b + 3 * fps // 2)
    ids = [f'IMG_{i * (60 // fps):06d}' for i in range(len(files))]
    imgs = [
        {'id': ids[i], 'role': 'context_before' if i < a else 'target' if i < b else 'context_after'}
        for i in indices
    ]
    meta = {'annotation_range': {'last_image': ids[b - 1], 'start_image': ids[a]}, 'images': imgs}
    body = copy.deepcopy(template)
    text = body['input'][0]['content'][0]['text'].split(MARKER)[0]
    if arm == 'B':
        text = (
            text.split('【观察与分段】')[0]
            + '【观察与分段】\n'
            + FINE
            + '\n\n【语义描述】'
            + text.split('【语义描述】')[1]
        )
    fmt = body['text']['format']
    if arm in 'CF':
        text = SHORT
        if arm == 'F':
            text += (
                f'已知这段目标区间内共有 {count} 个与目标区间相交的子步骤。请自行定位每一步的起止。\n'
            )
        frame = {'type': 'string', 'enum': ids[a:b]}
        item = {
            'type': 'object',
            'properties': {
                'start_image': frame,
                'end_image': frame,
                'label': {'type': 'string', 'minLength': 1},
            },
            'required': ['start_image', 'end_image', 'label'],
            'additionalProperties': False,
        }
        fmt['schema']['properties']['segments'] = {'type': 'array', 'items': item, 'maxItems': 128}
    else:
        seg = fmt['schema']['properties']['segments']
        for obj, allowed in [(seg['prefixItems'][0], ids[a : a + 1]), (seg['items'], ids[a:b])]:
            obj['properties']['start_image']['enum'] = allowed
            obj['properties']['evidence']['items']['enum'] = [i['id'] for i in imgs]
    text += MARKER + json.dumps(meta, separators=(',', ':'))
    body['input'][0]['content'] = [{'type': 'input_text', 'text': text}] + [
        {
            'type': 'input_image',
            'image_url': 'data:image/jpeg;base64,' + base64.b64encode(files[i].read_bytes()).decode(),
        }
        for i in indices
    ]
    return body


def extra(template, files, arm, labels, first=0):
    """G and I use reference labels for diagnosis only. H has no reference information."""
    b = build(template, files, 'A' if arm == 'H' else 'F', first, len(labels))
    content = b['input'][0]['content']
    if arm in 'GI':
        advice = '以下是按时间排序的真实动作清单。每个动作返回一个片段，顺序相同，label 沿用清单英文。你只需看图定位时间。\n'
        content[0]['text'] = content[0]['text'].replace(
            MARKER, advice + json.dumps(labels) + '\n' + MARKER
        )
    if arm in 'HI':
        tagged = [content[0]]
        for i, image in enumerate(content[1:], max(0, 4 * first - 6)):
            tagged.extend([{'type': 'input_text', 'text': f'\nIMG_{15 * i:06d}\n'}, image])
        b['input'][0]['content'] = tagged
    return b


def matches(refs, preds, accepts):
    # Maximum number of chronological one-to-one pairs.
    prev = [0] * (len(preds) + 1)
    for r in refs:
        curr = [0]
        for i, p in enumerate(preds):
            curr.append(max(prev[i + 1], curr[i], prev[i] + int(accepts(r, p))))
        prev = curr
    return prev[-1]


def read_intervals(record, arm, first, side):
    answer = record['answers'][side]
    if 'error' in answer:
        raise ValueError('inference error')
    if not answer['valid']:
        return None
    step = 10 if arm == 'E' else 15
    end = (first + (6 if arm in 'DE' else 12)) * 60
    seg = json.loads(answer['text'])['segments']
    starts = [int(t['start_image'][4:]) for t in seg]
    if arm in 'CFGI':
        ends = [int(t['end_image'][4:]) + step for t in seg]
    else:
        if not starts or starts[0] != first * 60:
            return None
        ends = starts[1:] + [end]
    if any(b <= a or a < first * 60 or b > end for a, b in zip(starts, ends)):
        return None
    if any(a < b for a, b in zip(starts[1:], ends)):
        return None
    return [(a / 60, b / 60) for a, b in zip(starts, ends)]


def measure(gold, pred, invalid):
    c = {
        'failed': int(invalid),
        'gold': len(gold),
        'pred': len(pred),
        'correct_count': int(len(pred) == len(gold)),
    }
    for t in (30, 50, 75):

        def ok(g, p, t=t):
            return min(g[1], p[1]) - max(g[0], p[0]) >= t / 100 * (max(g[1], p[1]) - min(g[0], p[0]))

        c['iou' + str(t)] = matches(gold, pred, ok)
    # Exclude the mandatory start at t=0.
    g, p = [[a for a, b in group if a > 0] for group in (gold, pred)]
    c.update(real_starts=len(g), starts=len(p), near=matches(g, p, lambda a, b: abs(a - b) <= 0.5))
    return c


def summarize(rows):
    for k in sorted({r['arm'] + r['model'] for r in rows}):
        items = [r for r in rows if r['arm'] + r['model'] == k]
        s = Counter()
        for r in items:
            s.update({key: v for key, v in r.items() if isinstance(v, int)})

        def f(key, s=s):
            return round(200 * s[key] / max(1, s['gold'] + s['pred']), 2)

        print(
            k,
            len(items),
            'bad',
            s['failed'],
            'n',
            s['gold'],
            s['pred'],
            'hits',
            s['iou75'],
            'F1@30/50/75',
            f('iou30'),
            f('iou50'),
            f('iou75'),
            'start',
            s['near'],
            s['real_starts'],
            s['starts'],
            round(200 * s['near'] / max(1, s['real_starts'] + s['starts']), 1),
            'counts correct',
            s['correct_count'],
        )


def analyze(directory, metadata, output=None, offset=0, follow_up=None):
    duration = 24 if follow_up else 12
    paired = bool(offset or follow_up)
    root = Path(directory)
    data = {
        g['clip_id']: g['subtasks'] for g in map(json.loads, Path(metadata).read_text().splitlines())
    }
    rows = []
    for clip in sorted({p.stem.rsplit('-', 1)[0] for p in root.glob('*.json')}):
        gold = [
            (max(s['start'] - offset, 0), min(s['end'] - offset, duration))
            for s in data[clip]
            if s['start'] < offset + duration and s['end'] > offset
        ]
        for arm in 'AH' if paired else 'ABCDEFGHI':
            files = [root / f'{clip}-{arm}{offset + j}.json' for j in ([0, 6] if arm in 'DE' else [0])]
            if follow_up:
                files.append(Path(follow_up) / f'{clip}-{arm}12.json')
            if not all(p.exists() for p in files):
                continue
            records = [json.loads(p.read_text()) for p in files]
            for i, model in enumerate(['q4', 'nv']):
                intervals = [
                    read_intervals(w, arm, offset + (12 if follow_up else 6) * j, i)
                    for j, w in enumerate(records)
                ]
                invalid = None in intervals
                pred = (
                    []
                    if invalid
                    else [(a - offset, b - offset) for window in intervals for a, b in window]
                )
                rows.append(dict(clip=clip, arm=arm, model=model, **measure(gold, pred, invalid)))
        if paired:
            continue
        m = len(gold)
        for code, n in [('whole', 1), ('uniform', m)]:
            pred = [(12 * j / n, 12 * (j + 1) / n) for j in range(n)] if n else []
            rows.append(dict(clip=clip, arm=code, model='-', **measure(gold, pred, False)))
    summarize(rows)
    if output:
        if len(rows) != 16 * (4 if paired else 20):
            raise ValueError('expected 16 clips with all conditions')
        with open(output, 'w') as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys(), lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    return rows


def select(clips):
    by_source = {}
    for row in csv.DictReader(clips.read_text().splitlines()):
        if int(row['frames']) >= 54:
            by_source.setdefault(row['source'], []).append(row['clip'])
    rng = random.Random(171)
    return [rng.choice(sorted(by_source[k])) for k in rng.sample(sorted(by_source), 16)]


def extract(ffmpeg, video, folder, fps, offset):
    folder.mkdir()
    n = int((13.5 + offset) * fps)
    subprocess.run(
        [
            ffmpeg,
            '-v',
            'error',
            '-nostdin',
            '-threads',
            '3',
            '-i',
            video,
            '-an',
            '-vf',
            f'fps={fps},scale=768:432,pad=768:504:0:36,setsar=1',
            '-frames:v',
            str(n),
            '-q:v',
            '3',
            folder / '%04d.jpg',
        ],
        check=True,
    )
    files = sorted(folder.glob('*.jpg'))
    if len(files) != n:
        raise ValueError('short input')
    return files


def collect(args):
    # Annotation hints only enter the explicit diagnostic conditions F, G and I.
    data = {g['clip_id']: g['subtasks'] for g in map(json.loads, args.metadata.read_text().splitlines())}
    template = json.loads(args.template.read_text())
    names = select(args.clips)
    if any(Path(c).name != c or c not in data for c in names):
        raise ValueError('unexpected clip')
    args.directory.mkdir(mode=0o700)
    with ThreadPoolExecutor(2) as pool:
        for subset in ('AH',) if args.offset else ('ABCDEF', 'GHI'):
            for index, clip in enumerate(names):
                labels = [g['label'] for g in data[clip] if g['start'] < 12 and g['end'] > 0]
                with tempfile.TemporaryDirectory(dir=args.directory) as work:
                    frames = {
                        fps: extract(
                            args.ffmpeg,
                            args.metadata.parent / (clip + '.mp4'),
                            Path(work) / str(fps),
                            fps,
                            args.offset,
                        )
                        for fps in ((4, 6) if subset == 'ABCDEF' else (4,))
                    }
                    order = list(subset)
                    if args.offset:
                        if index % 2:
                            order.reverse()
                    else:
                        random.Random(clip).shuffle(order)
                    for arm in order:
                        for first in [0, 6] if arm in 'DE' else [args.offset]:
                            files = frames[6 if arm == 'E' else 4]
                            if arm in 'GHI':
                                body = extra(template, files, arm, labels, first)
                            else:
                                body = build(template, files, arm, first, len(labels))
                            if arm == 'A' and body != payload(template, files, first * 4):
                                raise ValueError('baseline mismatch')
                            validator = Draft202012Validator(body['text']['format']['schema'])
                            answers = list(pool.map(lambda m, body=body: vision_reply(body, m), MODELS))
                            for a in answers:
                                a['valid'] = validator.is_valid(json.loads(a['text']))
                            path = args.directory / f'{clip}-{arm}{first}.json'
                            path.write_text(json.dumps({'answers': answers}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('metadata', type=Path)
    parser.add_argument('--csv', type=Path)
    parser.add_argument(
        '--offset', type=int, choices=(0, 12), default=0, help='12 selects the A/H follow-up only'
    )
    parser.add_argument(
        '--run', action='store_true', help='send 352 metered requests, or 64 with --offset 12'
    )
    parser.add_argument('--clips', type=Path)
    parser.add_argument('--template', type=Path)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument(
        '--follow-up', type=Path, help='score both saved A/H windows as one 24 s timeline'
    )
    args = parser.parse_args()
    if args.follow_up and (args.offset or args.run):
        parser.error('--follow-up reads saved results only and starts at zero')
    if args.run:
        if not args.clips or not args.template:
            parser.error('--run requires --clips and --template')
        collect(args)
    analyze(args.directory, args.metadata, args.csv, args.offset, args.follow_up)
