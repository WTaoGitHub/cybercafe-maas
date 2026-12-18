"""Verify a published MaaS ID mapping with 16 real, metered, non-retried requests.

Call verify(client, headers, start_time, on_request) with an httpx.Client or
FastAPI TestClient rooted above /maas/v1, authorized headers for both models,
and an ISO 8601 timestamp with offset just before the run. Allow for inference
latency in the client's timeout. Use a dedicated project or quiet test window.
Keep the headers and client private. Each buffered POST response is passed to
on_request immediately, including failures. Record X-Request-ID privately there.
Afterwards reconcile these IDs with execution records and clean up only confirmed
test records, including on failure. Never delete by time range or model. Streams
have no X-Usage-ID, so concurrent traffic cannot be attributed by counts alone.
"""
import json
import re


def verify(client, headers, start_time, on_request):
    """Return counts only. Fail without printing payloads, headers or identifiers."""
    models = {
        'qwen4-35b-a3b-ud-q4-k-xl': 'Qwen4-35B-A3B-Lite-EDL',
        'qwen3.5-9b-fp8': 'Qwen3.5-9B-FP8-POA',
    }
    retired = 'Qwen4-35B-A3B-Lite'
    summary = dict(details=0, requests=0, streams=0, model_frames=0, usage_headers=0, receipts=0)
    step = 'model list'

    class VerificationError(AssertionError):
        pass

    def check(ok, what):
        if not ok:
            raise VerificationError(f'{step}: {what}')

    def get(path, status=200, **params):
        response = client.get('/maas/v1/' + path, headers=headers, params=params)
        check(response.status_code == status, f'HTTP {response.status_code}')
        return response.json()

    def text_of(obj):
        check(obj['status'] == 'completed', 'completion status')
        return ''.join(part['text'] for item in obj['output'] if item['type'] == 'message'
                       for part in item['content'] if part['type'] == 'output_text')

    def stream_text(response, chat, public):
        text = ''
        done = False
        has_usage = False
        for line in response.iter_lines():
            if not line.startswith('data:'):
                continue
            check(not done, 'data after terminal event')
            data = line[5:].strip()
            if chat and data == '[DONE]':
                done = True
                continue
            frame = json.loads(data)
            check(frame.get('error') is None and frame.get('type') != 'error', 'stream error')
            if chat or 'model' in frame:
                check(frame['model'] == public, 'chunk model')
                summary['model_frames'] += 1
            if chat:
                for choice in frame['choices']:
                    text += choice['delta'].get('content') or ''
                if not frame['choices'] and frame.get('usage'):
                    has_usage = True
            else:
                if frame.get('response') is not None:
                    check(frame['response']['model'] == public, 'event response model')
                    summary['model_frames'] += 1
                if frame['type'] == 'response.completed':
                    text = text_of(frame['response'])
                    done = True
        check(done and (not chat or has_usage), 'stream termination or usage')
        return text

    def usages(name, public):
        params = dict(model=name, source_type='sync', start_time=start_time, limit=500)
        rows = {}
        while True:
            page = get('usages', **params)
            for row in page['items']:
                check(row['model'] == public and row['status'] == 'final', 'receipt model or status')
                key = row['id']
                check(re.fullmatch(r'usage_sync_[a-z0-9_]+', key) and key not in rows, 'receipt identity')
                rows[key] = row
            if not page['has_more']:
                return rows
            check(page['items'] and page['next_cursor'], 'pagination')
            params['cursor'] = page['next_cursor']

    try:
        listed = [item['id'] for item in get('models')['data']]
        check(retired not in listed and not models.keys() & set(listed), 'internal or retired ID listed')
        for internal, public in models.items():
            check(listed.count(public) == 1, 'missing or duplicated external ID')
            step = public + ' model details'
            details = get('models/' + public)
            check(details['id'] == public and get('models/' + internal) == details, 'model detail')
            summary['details'] += 2
        step = 'retired model detail'
        get('models/' + retired, 404)
        for internal, public in models.items():
            receipt_ids = set()
            for requested in (internal, public):
                for endpoint in ('chat/completions', 'responses'):
                    chat = endpoint == 'chat/completions'
                    for stream in (False, True):
                        step = f'{requested} {endpoint} stream={stream}'
                        prompt = 'Reply with only the word OK.'
                        body = dict(model=requested, temperature=0, stream=stream)
                        if chat:
                            body.update(messages=[dict(role='user', content=prompt)], max_completion_tokens=32)
                            if stream:
                                body['stream_options'] = {'include_usage': True}
                        else:
                            body.update(input=prompt, max_output_tokens=32)
                        response = client.post('/maas/v1/' + endpoint, headers=headers, json=body)
                        on_request(response)
                        check(response.status_code == 200, f'HTTP {response.status_code}')
                        check(response.headers.get('x-request-id'), 'missing request ID')
                        if stream:
                            text = stream_text(response, chat, public)
                            summary['streams'] += 1
                        else:
                            obj = response.json()
                            check(obj['model'] == public, 'model')
                            text = obj['choices'][0]['message']['content'] if chat else text_of(obj)
                            receipt_ids.add(response.headers['x-usage-id'])
                        check(text.strip(), 'empty output')
                        summary['requests'] += 1
            step = public + ' usage filters'
            rows = usages(internal, public)
            other = usages(public, public)
            check(len(rows) >= 8 and all(other.get(k) == v for k, v in rows.items()), 'receipt sets')
            check(len(receipt_ids) == 4 and receipt_ids <= rows.keys(), 'usage header mismatch')
            summary['usage_headers'] += len(receipt_ids)
            step = public + ' usage details'
            for key, row in rows.items():
                check(get('usages/' + key) == row, 'receipt detail mismatch')
                summary['receipts'] += 1
    except VerificationError:
        raise
    except Exception:
        raise AssertionError(f'{step}: invalid response or request failed') from None
    return summary
