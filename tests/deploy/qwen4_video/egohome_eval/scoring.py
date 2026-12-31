"""Convert the deployed video annotation contract to EgoHome Subtasks."""
import json
from egohome.metrics import as_segments, label_pairs, permissible_subsegment_dice


def predictions(record, side):
    answer = record['answers'][side]
    if not all(answer.get('check', {}).get(field) for field in
               ('ordered', 'schema_ok', 'bilingual', 'evidence_present')):
        return []
    segs = json.loads(answer['text'])['segments']
    starts = [int(s['start_image'].removeprefix('IMG_')) / 60 for s in segs]
    ends = starts[1:] + [record['end'] / 4]
    return [(start, end, seg['description_en'].strip())
            for start, end, seg in zip(starts, ends, segs)]


def pairs(meta, record):
    gold = {'t': as_segments(meta['subtasks'])}
    return {pair for i in range(2)
            for pair in label_pairs(gold, {'t': predictions(record, i)})
            if all(pair) and pair[0].lower() != pair[1].lower()}


def segment_counts(gold, pred, accept):
    # With non-overlapping segments on each timeline at most one IoU >= .75
    # match is possible per segment. Enforce one-to-one matching explicitly.
    candidates = []
    for i, (a, b, _) in enumerate(gold):
        for j, (x, y, _) in enumerate(pred):
            overlap = min(b, y) - max(a, x)
            if overlap > 0 and overlap >= .75 * (max(b, y) - min(a, x)):
                candidates.append((overlap / (max(b, y) - min(a, x)), i, j))
    used, taken = set(), set()
    matched = 0
    for _, i, j in sorted(candidates, reverse=True):
        if i not in used and j not in taken:
            used.add(i)
            taken.add(j)
            g, p = gold[i][2], pred[j][2]
            matched += int(g.lower() == p.lower() or accept(g, p))
    return len(used), matched


def timelines(meta, windows, side):
    windows = sorted(windows, key=lambda w: w['start'])
    if (not windows or windows[0]['start'] != 0 or
            windows[-1]['end'] != windows[0]['count'] or
            any(w['clip'] != meta['clip_id'] or w['count'] != windows[0]['count']
                or w['end'] != min(w['start']+48, w['count']) for w in windows) or
            any(w['end'] != following['start'] for w, following in zip(windows, windows[1:]))):
        raise ValueError('incomplete or mismatched clip')
    parts = [predictions(w, side) for w in windows]
    return parts if all(parts) else []


def score(meta, windows, side, decisions):
    return score_segments(meta, sum(timelines(meta, windows, side), []), decisions)


def score_segments(meta, pred, decisions):
    gold = as_segments(meta['subtasks'])
    if not pred:
        return dict(psd=0, gold=len(gold), predicted=0, boundaries=0, both=0, failed=1)

    def accept(g, p):
        return decisions[g, p]

    psd, _ = permissible_subsegment_dice({'t': gold}, {'t': pred}, accept)
    boundaries, both = segment_counts(gold, pred, accept)
    return dict(psd=psd, gold=len(gold), predicted=len(pred), boundaries=boundaries,
                both=both, failed=0)
