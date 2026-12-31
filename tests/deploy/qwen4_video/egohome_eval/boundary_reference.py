"""Simulate the timing constraints of the business protocol on EgoHome references."""

import csv
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

from scoring import segment_counts


def project(gold, duration, fps=0, width=0, fill=False):
    """Snap to nearest frame, force window splits and optionally retain explicit gap segments."""
    pieces = []
    for start, end, _ in gold:
        if fps:
            start = math.floor(start * fps + 0.5) / fps
            end = math.floor(end * fps + 0.5) / fps
        if fill:
            end = min(end, duration)
        if start >= end:
            continue
        if fill:
            last = pieces[-1][1] if pieces else 0
            if start > last:
                pieces.append((last, start, 'gap'))
        pieces.append((start, end, 'action'))
    if fill and (not pieces or pieces[-1][1] < duration):
        pieces.append((pieces[-1][1] if pieces else 0, duration, 'gap'))
    if not width:
        return pieces
    out = []
    for a, b, name in pieces:
        cut = (math.floor(a / width) + 1) * width
        while cut < b:
            out.append((a, cut, name))
            a = cut
            cut += width
        out.append((a, b, name))
    return out


def strict(gold, pred):
    n = segment_counts(gold, pred, lambda *_: True)[0]
    return Counter(gold=len(gold), pred=len(pred), hit=n)


def f1(c):
    return round(200 * c['hit'] / (c['gold'] + c['pred']), 3)


def analyze(metadata, clips):
    refs = {
        g['clip_id']: [(s['start'], s['end'], 'action') for s in g['subtasks']]
        for g in map(json.loads, Path(metadata).read_text().splitlines())
    }
    by_mode = defaultdict(Counter)
    rows = list(csv.DictReader(Path(clips).read_text().splitlines()))
    assert len(rows) == len(refs) == 137
    cuts = crossing = spans = gaps = 0
    variants = {
        'exact': (),
        'grid2': (2,),
        'grid4': (4,),
        'grid6': (6,),
        'grid8': (8,),
        'window': (0, 12),
        'grid4+window': (4, 12),
        'full': (4, 12, True),
        'short': (4, 6, True),
        'no_cut': (4, 0, True),
    }
    for r in rows:
        gold = refs[r['clip']]
        assert len(gold) == int(r['gold'])
        assert all(a < b for a, b, _ in gold)
        assert all(x[1] <= y[0] for x, y in itertools.pairwise(gold))
        gaps += sum(x[1] < y[0] for x, y in itertools.pairwise(gold))
        n = int(r['windows'])
        duration = int(r['frames']) / 4
        cuts += n - 1
        crossing += sum(any(a < t < b for a, b, _ in gold) for t in range(12, n * 12, 12))
        spans += sum(any(a < t < b for t in range(12, n * 12, 12)) for a, b, _ in gold)
        for key, args in variants.items():
            pred = project(gold, duration, *args)
            by_mode[key].update(strict(gold, pred))
        trivial = [(12 * j, min(12 * j + 12, duration), 'all') for j in range(n)]
        by_mode['one_per_window'].update(strict(gold, trivial))
        for key in ('q4', 'nv'):
            if int(r[key + '_failed']):
                continue
            p = int(r[key + '_predicted'])
            h = int(r[key + '_boundaries'])
            by_mode[key].update(
                gold=len(gold),
                pred=p,
                hit=h,
                windows=n,
                clips=1,
                under=int(p < len(gold)),
                single=int(p == n),
                single_min=max(0, 2 * n - p),
            )
    print('window cuts / inside actions / affected actions / gaps', cuts, crossing, spans, gaps)
    for k, v in by_mode.items():
        print(k, dict(v), f1(v))
    return by_mode


def best(gold, frames, count, width=48):
    # dp[b][k] is the most hits in [0,b) with exactly k positive-length segments.
    # Disjoint references and predictions with IoU > 1/2 cannot have duplicate matches.
    assert (frames + width - 1) // width <= count <= frames
    assert all(x['end'] <= y['start'] for x, y in itertools.pairwise(gold))
    dp = [[-frames * 2] * (count + 1) for _ in range(frames + 1)]
    dp[0][0] = 0
    for b in range(1, frames + 1):
        left = ((b - 1) // width) * width
        nearby = [
            (s['start'] * 4, s['end'] * 4) for s in gold if s['end'] * 4 > left and s['start'] * 4 < b
        ]
        for a in range(left, b):
            hit = int(any(min(b, y) - max(a, x) >= 0.75 * (max(b, y) - min(a, x)) for x, y in nearby))
            for k in range(1, min(b, count) + 1):
                dp[b][k] = max(dp[b][k], dp[a][k - 1] + hit)
    return dp[-1][count]


def bounds(metadata, clips):
    refs = {
        g['clip_id']: g['subtasks'] for g in map(json.loads, Path(metadata).read_text().splitlines())
    }
    rows = list(csv.DictReader(Path(clips).read_text().splitlines()))
    for model in ('q4', 'nv'):
        upper = 0
        segments = 0
        for row in rows:
            if int(row[model + '_failed']):
                continue
            gold = refs[row['clip']]
            n = int(row[model + '_predicted'])
            hits = best(gold, int(row['frames']), n)
            assert int(row[model + '_boundaries']) <= hits <= min(n, len(gold))
            segments += n
            upper += hits
        print(model, 'best', upper, 200 * upper / (sum(len(g) for g in refs.values()) + segments))


if __name__ == '__main__':
    analyze(*sys.argv[1:])
    bounds(*sys.argv[1:])
