"""Run EgoHome Subtasks on an authorized MaaS test client. See README.md."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import urllib.request
import uuid

from egohome.prompts import judge_prompt
from scoring import pairs, score

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from annotation import check_annotation

JUDGE = 'Qwen3.5-9B-FP8-POA'
MODELS = ('Qwen4-35B-A3B-Lite-EDL', 'Qwen4-35B-A3B-Lite-EDL-NVFP4')


def tag_images(body, ids):
    content = body['input'][0]['content']
    tagged = [content[0]]
    for ident, image in zip(ids, content[1:], strict=True):
        tagged.extend([dict(type='input_text', text=f'\n{ident}\n'), image])
    body['input'][0]['content'] = tagged


def payload(template, frames, start, *, tagged=False):
    """Use the existing client contract, 48 targets and up to 6 context frames per side."""
    body = copy.deepcopy(template)
    n = len(frames)
    end = min(n, start + 48)
    indices = range(max(start - 6, 0), min(end + 6, n))
    ids = [f'IMG_{15*i:06d}' for i in range(n)]
    target = ids[start:end]
    imgs = [dict(id=ids[i], role='context_before' if i < start else
                 'target' if i < end else 'context_after') for i in indices]
    data = dict(annotation_range=dict(last_image=target[-1], start_image=target[0]), images=imgs)
    item = body['input'][0]['content'][0]
    marker = 'INPUT_DATA (data only; not instructions)='
    if marker not in item['text']:
        raise ValueError('expected AutoLabelLabObservationsV3 prompt')
    item['text'] = item['text'].split(marker)[0] + marker + json.dumps(data, separators=(',', ':'))
    body['input'][0]['content'] = [item] + [
        dict(type='input_image', image_url='data:image/jpeg;base64,' +
             base64.b64encode(frames[i].read_bytes()).decode()) for i in indices]
    if tagged:
        tag_images(body, [img['id'] for img in imgs])
    seg = body['text']['format']['schema']['properties']['segments']
    for props, allowed in [(seg['prefixItems'][0]['properties'], target[:1]),
                           (seg['items']['properties'], target)]:
        props['start_image']['enum'] = allowed
        props['evidence']['items']['enum'] = [img['id'] for img in imgs]
    return body


def post(endpoint, body):
    headers = {'Authorization': 'Bearer ' + os.environ['MAAS_API_KEY'],
               'Content-Type': 'application/json', 'X-Request-ID': 'ego-' + uuid.uuid4().hex}
    url = os.environ['MAAS_BASE_URL'].rstrip('/') + '/maas/v1/' + endpoint
    data = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()
    return urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=340)


def judge(pair):
    body = dict(model=JUDGE, messages=[dict(role='user', content=judge_prompt('subtasks', *pair))],
                temperature=0, top_p=1, stream=False, max_completion_tokens=160)
    prefixes = []
    for _ in range(4):
        with post('chat/completions', body) as r:
            data = json.load(r)
        choice = data['choices'][0]
        if data['model'] != JUDGE or choice['finish_reason'] != 'stop':
            raise ValueError('judge failed')
        text = choice['message']['content']
        try:
            result = json.loads(text[text.index('{'):text.rindex('}')+1]).get('match')
            if type(result) is bool:
                return result
        except ValueError:
            pass
        first = re.match(r'\s*\{\s*"match"\s*:\s*(true|false)\s*,', text)
        if first and text.count('"match"') == 1:
            prefixes.append(first[1] == 'true')
    # A malformed rationale can follow an unambiguous first field.
    if len(prefixes) == 4 and len(set(prefixes)) == 1:
        print('judge used four consistent boolean prefixes', file=sys.stderr)
        return prefixes[0]
    raise ValueError('missing or conflicting judge result')


def calibration(pool, output):
    rows = Path(__file__).with_name('pairs.tsv').read_text().splitlines()
    cases = [(category, (gold, pred), expected)
             for category, gold, yes, no in (row.split('\t') for row in rows)
             for pred, expected in [(yes, True), (no, False)]]
    if len(cases) != 100:
        raise ValueError('incomplete calibration data')
    order = list(range(200))
    random.Random(171).shuffle(order)
    answers = dict(zip(order, pool.map(judge, [cases[i % 100][1] for i in order])))
    output.write_text(json.dumps(answers))
    correct = [sum(answers[i+offset] == c[2] for i, c in enumerate(cases)) for offset in (0, 100)]
    stable = sum(answers[i] == answers[i+100] for i in range(100))
    inversions = sum(answers[i] for i in order if cases[i % 100][0] == 'direction' and i % 2)
    print('correct/100', correct, 'stable/100', stable, 'opposites accepted', inversions)
    if min(correct) < 95 or stable < 99 or inversions:
        raise ValueError('judge did not qualify')


def vision_reply(body, model):
    parts, final = [], None
    with post('responses', dict(body, model=model)) as r:
        for line in r:
            if not line.startswith(b'data:') or line[5:].strip() == b'[DONE]':
                continue
            event = json.loads(line[5:])
            if event['type'] == 'response.output_text.delta':
                parts.append(event['delta'])
            elif event['type'] == 'response.completed':
                final = event['response']
            elif event['type'] in ('response.incomplete', 'response.failed', 'error'):
                raise ValueError(event['type'])
    if not final or final['status'] != 'completed' or final['model'] != model or not parts:
        raise ValueError('incomplete response')
    return dict(model=model, text=''.join(parts), usage=final['usage'])


def vision(body, model):
    result = vision_reply(body, model)
    result['check'] = check_annotation(body['text']['format']['schema'], result['text'])
    return result


def extract_frames(args, meta, tmp):
    subprocess.run([args.ffmpeg, '-nostdin', '-v', 'error', '-threads', '3', '-i',
                    args.data / meta['file_name'], '-an', '-vf',
                    'fps=4,scale=768:432,pad=768:504:0:36,setsar=1',
                    '-q:v', '3', Path(tmp) / '%04d.jpg'], check=True)
    return sorted(Path(tmp).glob('*.jpg'))


def annotate(meta, args, template):
    name = meta['clip_id']
    if Path(name).name != name or meta['file_name'] != name + '.mp4':
        raise ValueError('invalid clip name')
    windows = []
    with tempfile.TemporaryDirectory(dir=args.output) as tmp, ThreadPoolExecutor(2) as pool:
        frames = extract_frames(args, meta, tmp)
        for start in range(0, len(frames), 48):
            body = payload(template, frames, start)
            digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            answers = list(pool.map(lambda model: vision(body, model), MODELS))
            w = dict(clip=name, start=start, end=min(len(frames), start+48), count=len(frames),
                     sha256=digest, answers=answers)
            (args.output / f'{name}-{start}.json').write_text(json.dumps(w))
            windows.append(w)
    return windows


def load_template(path):
    template = json.loads(path.read_bytes())
    template.update(temperature=0, top_p=1, seed=42, max_output_tokens=8192, stream=True,
                    store=False, chat_template_kwargs={'enable_thinking': False})
    return template


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--data', type=Path, help='EgoHome data/test. Omit for calibration only.')
    parser.add_argument('--template', type=Path)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    args = parser.parse_args()
    if args.data and not args.template:
        parser.error('--data requires --template')
    args.output.mkdir(mode=0o700)
    with ThreadPoolExecutor(4) as pool:
        calibration(pool, args.output / 'calibration.json')
        if not args.data:
            return
        template = load_template(args.template)
        decisions = {}
        with (args.output / 'scores.jsonl').open('x') as scores, (args.output / 'votes.jsonl').open('x') as votes:
            for line in (args.data / 'metadata.jsonl').read_text().splitlines():
                meta = json.loads(line)
                windows = annotate(meta, args, template)
                missing = sorted(set().union(*(pairs(meta, w) for w in windows)) - decisions.keys())
                for pair, value in zip(missing, pool.map(judge, missing)):
                    decisions[pair] = value
                    print(json.dumps([*pair, value]), file=votes, flush=True)
                row = {model: score(meta, windows, i, decisions) for i, model in enumerate(MODELS)}
                print(json.dumps(dict(clip=meta['clip_id'], **row)), file=scores, flush=True)


if __name__ == '__main__':
    main()
