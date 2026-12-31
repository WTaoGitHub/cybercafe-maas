"""Export derived counts or audit the public paired CSV. See README.md."""
import argparse
import csv
import json
from pathlib import Path
import random

from summarize import counts, metrics

SIDES = ('old', 'ud35')


def export(run, metadata):
    """Recompute scores from private windows and judge votes before sharing counts."""
    from benchmark import GPU_MODELS
    from scoring import predictions, score, score_segments

    def records(path):
        return map(json.loads, path.read_text().splitlines())

    votes = {(g, p): v for g, p, v in records(run / 'votes.jsonl')}
    for meta, saved in zip(records(metadata), records(run / 'scores.jsonl'), strict=True):
        name = meta['clip_id']
        if saved['clip'] != name or not name.replace('_', '').isalnum():
            raise ValueError('unexpected clip or order')
        windows = sorted((json.loads(p.read_bytes()) for p in run.glob(name+'-*.json')),
                         key=lambda w: w['start'])
        if not windows or any(tuple(a['model'] for a in w['answers']) != GPU_MODELS or
                              len({a['usage']['input_tokens'] for a in w['answers']}) != 1 for w in windows):
            raise ValueError('unpaired window')
        row = dict(clip=name, source=meta['source_video_id'], windows=len(windows),
                   frames=windows[0]['count'], gold=len(meta['subtasks']))
        for side, prefix in enumerate(SIDES):
            answers = [w['answers'][side] for w in windows]
            values = score(meta, windows, side, votes)
            if values != saved[GPU_MODELS[side]] or values.pop('gold') != row['gold']:
                raise ValueError('score mismatch')
            valid = [predictions(w, side) for w in windows]
            checks = [a['check'] for a in answers]
            uses = [a['usage'] for a in answers]
            values.update(
                partial=score_segments(meta, sum(valid, []), votes)['psd'],
                raw_segments=sum(c['segments'] for c in checks),
                bad_windows=sum(not segments for segments in valid),
                input=sum(u['input_tokens'] for u in uses),
                output=sum(u['output_tokens'] for u in uses),
                schema_bad=sum(not c['schema_ok'] for c in checks),
                order_bad=sum(c['schema_ok'] and not c['ordered'] for c in checks),
                cached=sum(u['input_tokens_details']['cached_tokens'] for u in uses),
                reasoning=sum(u['output_tokens_details']['reasoning_tokens'] for u in uses))
            row.update({prefix+'_'+k: v for k, v in values.items()})
        yield row


def report(rows):
    sources = sorted({r['source'] for r in rows})
    if (len(rows) != 137 or len({r['clip'] for r in rows}) != 137 or len(sources) != 46 or
            [sum(int(r[k]) for r in rows) for k in ('windows', 'frames', 'gold')] != [704, 28865, 1924] or
            any(r['old_input'] != r['ud35_input'] for r in rows)):
        raise ValueError('incomplete or unpaired EgoHome data')
    groups, scores = [], []
    for side in SIDES:
        data = [dict(source=r['source'], gold=r['gold'],
                     **{k[len(side)+1:]: v for k, v in r.items() if k.startswith(side+'_')}) for r in rows]
        groups.append([counts([r for r in data if r['source'] == source]) for source in sources])
        total = counts(data)
        scores.append(metrics(total))
        print(side, 'predicted, boundaries, both', *total[3:], 'F1, joint, PSD', *scores[-1])
        print('partial PSD', sum(float(r['partial']) for r in data)*100/len(data),
              {k: sum(int(r[k]) for r in data) for k in ('bad_windows', 'schema_bad', 'order_bad',
                                                         'failed', 'input', 'output', 'cached', 'reasoning')})
    rng = random.Random(171)
    samples = []
    for _ in range(10000):
        ids = rng.choices(range(len(sources)), k=len(sources))
        old, new = [metrics(tuple(map(sum, zip(*(group[i] for i in ids))))) for group in groups]
        samples.append([b-a for a, b in zip(old, new)])
    for name, a, b, values in zip(('F1', 'joint', 'PSD'), *scores, zip(*samples)):
        col = sorted(values)
        print(name, f'{b-a:+.4f} [{col[249]:+.4f}, {col[9749]:+.4f}]')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('--run', type=Path)
    parser.add_argument('--metadata', type=Path)
    args = parser.parse_args()
    if bool(args.run) != bool(args.metadata):
        parser.error('provide both --run and --metadata for export')
    if args.run:
        rows = list(export(args.run, args.metadata))
        report(rows)
        with args.csv.open('x', newline='') as dest:
            writer = csv.DictWriter(dest, fieldnames=list(rows[0]), lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    else:
        with args.csv.open() as src:
            report(list(csv.DictReader(src)))
