"""Exercise one actual Chat or Responses generation without printing content or retrying.

Use only on an isolated test project. See README.md for setup and reconciliation.
"""
import argparse
import json
import os
from pathlib import Path
import random
import time

import httpx


MODEL = 'Qwen4-35B-A3B-Lite-EDL'
PROMPT = (
    'Write a full 80-chapter original travel novel. Start immediately with Chapter 1. '
    'Each chapter must contain at least 600 words of continuous, vivid, varied narrative '
    'and original dialogue. Each chapter explores a different city and a different craft. '
    'Do not summarize, outline, ask questions, offer to continue, or stop between chapters. '
    'Continue writing the full book until the output limit. The starting setting is '
)


TOWNS = (
    'Write 500 original fictional town records in JSON lines, one record per line, each containing a unique '
    'name, country, history of at least three detailed sentences and local cuisine. Start with record 1, '
    'no introduction, continue consecutively without stopping, no ellipses. Begin in '
)


def measure(client, endpoint, stream, setting, temperature, long_input, tokens=8192, towns=False):
    prompt = (TOWNS if towns else PROMPT) + setting
    if long_input:
        words = 'red green blue black white gold cold hot light day night sun rain glass air sea water wind'
        notes = random.Random(setting).choices(words.split(), k=23000)
        prompt = 'Notes on local colors and weather:\n' + ' '.join(notes) + '\n\n' + prompt
    chat = endpoint == 'chat/completions'
    body = dict(model=MODEL, stream=stream, temperature=temperature)
    if chat:
        body.update(messages=[dict(role='user', content=prompt)], max_completion_tokens=tokens)
        if stream:
            body['stream_options'] = {'include_usage': True}
    else:
        body.update(input=prompt, max_output_tokens=tokens)
    start = time.monotonic()
    first = last = None
    gap = chunks = 0
    usage = finish = None
    with client.stream('POST', endpoint, json=body) as r:
        r.raise_for_status()
        if stream:
            done = False
            for line in r.iter_lines():
                if not line.startswith('data:'):
                    continue
                data = line[5:].strip()
                if chat and data == '[DONE]':
                    done = True
                    break
                event = json.loads(data)
                if 'error' in event or event.get('type') == 'error':
                    raise ValueError('Error event, check the test project before any new request')
                if chat:
                    delta = ''
                    for choice in event['choices']:
                        delta = choice['delta'].get('content')
                        finish = choice.get('finish_reason') or finish
                    usage = event.get('usage') or usage
                elif event['type'] in ('response.completed', 'response.incomplete'):
                    final = event['response']
                    usage, finish, done = final['usage'], final['status'], True
                    if finish == 'incomplete':
                        finish = final['incomplete_details']['reason']
                    break
                else:
                    delta = event.get('delta') if event['type'] == 'response.output_text.delta' else None
                if delta:
                    now = time.monotonic()
                    first = first or now
                    gap = max(gap, now - (last or now))
                    last = now
                    chunks += 1
            if not done or not chunks:
                raise ValueError('Missing stream output or terminal event')
        else:
            final = json.loads(r.read())
            usage = final['usage']
            if chat:
                finish = final['choices'][0]['finish_reason']
                if not final['choices'][0]['message']['content']:
                    raise ValueError('Empty Chat output')
            else:
                finish = final['status']
                if finish == 'incomplete':
                    finish = final['incomplete_details']['reason']
                if not any(p.get('text') for item in final['output'] for p in item.get('content', [])):
                    raise ValueError('Empty Responses output')
    elapsed = time.monotonic() - start
    if not usage or finish not in (('length', 'stop') if chat else ('completed', 'max_output_tokens')):
        raise ValueError('Unexpected termination or missing usage')
    return dict(endpoint=endpoint, stream=stream, status=r.status_code, finish=finish,
                tokens=usage['completion_tokens' if chat else 'output_tokens'], seconds=round(elapsed, 3),
                first_s=round(first - start, 3) if stream else None,
                max_gap_s=round(gap, 3) if stream else None, chunks=chunks)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('endpoint', choices=['chat/completions', 'responses'])
    parser.add_argument('--towns', action='store_true', help='Generate fictional town records instead of a novel')
    parser.add_argument('--tokens', type=int, default=8192, help='Requested output token budget')
    parser.add_argument('--stream', action='store_true')
    parser.add_argument('--long-input', action='store_true', help='Prefix 23,000 synthetic words')
    parser.add_argument('--setting', default='a coastal clockmaker workshop')
    parser.add_argument('--temperature', type=float, default=1.15)
    args = parser.parse_args()
    key = Path(os.environ['INFERENCE_KEY_FILE']).read_text().strip()
    with httpx.Client(base_url=os.environ['MAAS_BASE_URL'].rstrip('/') + '/maas/v1/',
                      headers={'Authorization': 'Bearer ' + key}, trust_env=False, timeout=350) as client:
        print(json.dumps(measure(client, **vars(args))))
