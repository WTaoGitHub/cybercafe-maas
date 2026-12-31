"""Validate the full eight-row-per-clip table and report paired source-level intervals."""
import argparse
from collections import defaultdict
import csv
import random

ARMS = (('base', 0), ('tag', 0), ('base', 1), ('tag', 1))
CONTRASTS = {'tag-base': (-1, 1, 0, 0), 'merge-base': (-1, 0, 1, 0),
             'both-base': (-1, 0, 0, 1), 'both-tag': (0, -1, 0, 1),
             'interaction': (1, -1, -1, 1)}


def validate(rows):
    groups = defaultdict(dict)
    for r in rows:
        group = groups[r['clip']]
        key = r['model'], (r['variant'], int(r['merged']))
        if key in group:
            raise ValueError('duplicate arm')
        group[key] = r
    required = {(m, a) for m in ('q4', 'nv') for a in ARMS}
    for group in groups.values():
        if group.keys() != required or any(len({r[k] for r in group.values()}) != 1
                                           for k in ('source', 'windows', 'frames', 'gold')):
            raise ValueError('unpaired clips')
        for (model, (variant, merged)), r in group.items():
            raw = group[model, (variant, 0)]
            expected = 0 if int(r['failed']) or not merged else int(r['windows'])-1
            if (any(r[k] != raw[k] for k in ('failed', 'input_tokens', 'output_tokens'))
                    or int(r['candidates']) != expected
                    or not 0 <= int(r['removed']) <= expected
                    or int(r['predicted']) + int(r['removed']) != int(raw['predicted'])
                    or not 0 <= int(r['both']) <= int(r['boundaries']) <= int(r['predicted'])):
                raise ValueError('inconsistent scores')
    first = [next(iter(g.values())) for g in groups.values()]
    if (len(groups), len({r['source'] for r in first}),
            *(sum(int(r[k]) for r in first) for k in ('windows', 'frames', 'gold'))) != (
                137, 46, 704, 28865, 1924):
        raise ValueError('expected full pinned EgoHome test split')


def counts(rows):
    return (len(rows), sum(float(r['psd']) for r in rows),
            *(sum(int(r[k]) for r in rows) for k in ('gold', 'predicted', 'boundaries', 'both')))


def metrics(c):
    n, psd, gold, predicted, boundaries, both = c
    return (200*boundaries/(gold+predicted), 200*both/(gold+predicted), 100*psd/n)


def deltas(values):
    return {name: tuple(sum(x*w for x, w in zip(axis, weights)) for axis in zip(*values))
            for name, weights in CONTRASTS.items()}


def report(rows, rounds=10000):
    sources = sorted({r['source'] for r in rows})
    by_source = []
    overall = []
    for arm in ARMS:
        subset = [r for r in rows if (r['variant'], int(r['merged'])) == arm]
        by_source.append([counts([r for r in subset if r['source'] == s]) for s in sources])
        total = counts(subset)
        overall.append(metrics(total))
        print(arm, 'predicted, boundaries, both', *total[3:], 'F1, joint, PSD',
              *(f'{v:.4f}' for v in overall[-1]),
              {k: sum(int(r[k]) for r in subset) for k in
               ('failed', 'candidates', 'removed', 'input_tokens', 'output_tokens')})
    rng = random.Random(171)
    samples = defaultdict(list)
    for _ in range(rounds):
        ids = rng.choices(range(len(sources)), k=len(sources))
        scores = [metrics(tuple(map(sum, zip(*(arm[i] for i in ids))))) for arm in by_source]
        for name, values in deltas(scores).items():
            samples[name].append(values)
    for name, values in deltas(overall).items():
        intervals = [sorted(col) for col in zip(*samples[name])]
        print(name, *(f'{v:+.4f} [{col[rounds//40-1]:+.4f},{col[rounds*39//40-1]:+.4f}]'
                      for v, col in zip(values, intervals)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=argparse.FileType('r'))
    records = list(csv.DictReader(parser.parse_args().csv))
    validate(records)
    for model in ('q4', 'nv'):
        print(model)
        report([r for r in records if r['model'] == model])
