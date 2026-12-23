"""Time one authorized KC request through its terminal event. See README.md."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from time import monotonic

import httpx

from verify_long_output import MODEL, TOWNS


def measure(client, endpoint, stream, tokens, setting):
    chat = endpoint == 'chat/completions'
    prompt = TOWNS + setting
    body = dict(model=MODEL, stream=stream, temperature=0.9)
    if chat:
        body.update(messages=[dict(role='user', content=prompt)], max_tokens=tokens)
        if stream:
            body['stream_options'] = {'include_usage': True}
    else:
        body.update(input=prompt, max_output_tokens=tokens)

    result = dict(endpoint=endpoint, stream=stream, requested=tokens,
                  started=datetime.now(timezone.utc).isoformat(), chunks=0)
    start = monotonic()
    last = None
    gap = 0
    try:
        with client.stream('POST', endpoint, json=body) as r:
            result.update(status=r.status_code, request_id=r.headers.get('x-request-id'),
                          headers_s=round(monotonic() - start, 3))
            if r.status_code != 200:
                result['error'] = 'HTTP'
                if 'application/json' in r.headers.get('content-type', ''):
                    result['code'] = (json.loads(r.read()).get('error') or {}).get('code')
                return result
            if not stream:
                data = json.loads(r.read())
                if chat:
                    choice = data['choices'][0]
                    if choice['message'].get('content'):
                        result['finish'] = choice['finish_reason']
                elif any(p.get('text') for item in data.get('output', []) for p in item.get('content', [])):
                    result['finish'] = (data.get('incomplete_details') or {}).get('reason') or data['status']
                result['usage'] = data.get('usage')
            else:
                for line in r.iter_lines():
                    if not line.startswith('data:'):
                        continue
                    raw = line[5:].strip()
                    if chat and raw == '[DONE]':
                        result['terminal'] = raw
                        break
                    event = json.loads(raw)
                    kind = event.get('type')
                    if event.get('error') or kind in ('error', 'response.failed'):
                        error = event.get('error') or (event.get('response') or {}).get('error') or event
                        result.update(error='stream', code=error.get('code'))
                        break
                    if chat:
                        if event.get('usage'):
                            result['usage'] = event['usage']
                        delta = ''
                        for choice in event.get('choices', []):
                            delta += choice['delta'].get('content') or ''
                            if choice.get('finish_reason'):
                                result['finish'] = choice['finish_reason']
                    elif kind in ('response.completed', 'response.incomplete'):
                        data = event['response']
                        result.update(terminal=kind, usage=data.get('usage'),
                                      finish=(data.get('incomplete_details') or {}).get('reason') or data['status'])
                        break
                    else:
                        delta = event.get('delta') if kind == 'response.output_text.delta' else ''
                    if delta:
                        now = monotonic()
                        result.setdefault('first_s', round(now - start, 3))
                        result['chunks'] += 1
                        if last is not None:
                            gap = max(gap, now - last)
                        last = now
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        result['error'] = type(exc).__name__
    finally:
        result['seconds'] = round(monotonic() - start, 3)
        if last is not None:
            result.update(last_s=round(last - start, 3), max_gap_s=round(gap, 3))
    valid = ('stop', 'length') if chat else ('completed', 'max_output_tokens')
    if result.get('finish') not in valid or (stream and not (last and result.get('terminal'))):
        result.setdefault('error', 'missing_or_unexpected_terminal')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('endpoint', choices=['chat/completions', 'responses'])
    parser.add_argument('--stream', action='store_true')
    parser.add_argument('--tokens', type=int, required=True)
    parser.add_argument('--setting', default='a volcanic valley')
    args = parser.parse_args()
    if args.tokens <= 0:
        parser.error('expected --tokens > 0')
    key = Path(os.environ['KC_KEY_FILE']).read_text().strip()
    with httpx.Client(base_url=os.environ['KC_BASE_URL'].rstrip('/') + '/v1/',
                      headers={'Authorization': 'Bearer ' + key}, trust_env=False,
                      timeout=httpx.Timeout(390, connect=10)) as client:
        report = measure(client, **vars(args))
    print(json.dumps(report))
    raise SystemExit(int('error' in report))
