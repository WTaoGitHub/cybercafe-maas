"""E18 format attribution. Run with pytest and an isolated MAAS_TEST_DATABASE_URL ending in _test."""
import json
from itertools import product

import httpx
import pytest

from maas_platform import diagnostics, sync_ingress
from maas_platform.inference_trace import SyncTrace
from scripts.maas.log_trace import _parse
from test_chat_integration import CHAT, chat_env, completion, mock_upstream
from test_chat_stream_integration import DONE, TERMINAL, USAGE, Upstream, frame, records, response
from test_integration import env, headers
from test_responses_integration import PATH, SCHEMA, event, models, result
from test_vision_chat_integration import BODY, FORMAT

SECRET = 'private-SENTINEL'
TICKS = '```'


@pytest.mark.parametrize('responses,stream', product([False, True], repeat=2))
@pytest.mark.parametrize('mode', ['missing', 'dropped', 'changed', 'preserved', 'clean'])
def test_format_boundary(models, trace_rows, monkeypatch, responses, stream, mode):
    client, _ = models
    text = SECRET if mode == 'clean' else TICKS + 'json\n' + SECRET + '\n' + TICKS
    key = 'text' if responses else 'response_format'
    payload = {'model': BODY['model'], 'input': SECRET} if responses else BODY.copy()
    if mode != 'missing':
        fmt = dict(SCHEMA, name=SECRET) if responses else dict(FORMAT['json_schema'], name=SECRET)
        payload[key] = {'format': fmt} if responses else dict(FORMAT, json_schema=fmt)
    fn = 'responses_input' if responses else 'vision_chat_input'
    original = getattr(sync_ingress, fn)

    def prepare(*args):
        sent = original(*args)
        if mode == 'dropped':
            sent.pop(key)
        if mode == 'changed':
            sent[key]['format' if responses else 'json_schema']['schema']['title'] = SECRET
        return sent
    monkeypatch.setattr(sync_ingress, fn, prepare)

    def upstream(req):
        assert (key in json.loads(req.content)) == (mode not in ('missing', 'dropped'))
        parts = (text[:1], text[1:2], text[2:])
        if responses:
            obj = result(text=text)
            if not stream:
                return httpx.Response(200, json=obj)
            chunks = [event('response.output_text.delta', delta=s) for s in parts]
            return response(Upstream(*chunks, event('response.completed', response=obj)))
        if not stream:
            obj = completion().json()
            obj['choices'][0]['message']['content'] = text
            return httpx.Response(200, json=obj)
        chunks = [frame([{'index': 0, 'delta': {'content': s}}]) for s in parts]
        return response(Upstream(*chunks, TERMINAL, USAGE, DONE))

    mock_upstream(client, upstream)
    reply = client.post(PATH if responses else CHAT, headers=headers(), json=dict(payload, stream=stream))
    assert reply.status_code == 200
    if stream:
        frames = records(reply)
        if responses:
            actual = ''.join(x['delta'] for x in frames if x['type'] == 'response.output_text.delta')
        else:
            actual = ''.join(c['delta'].get('content', '') for x in frames for c in x['choices'])
    elif responses:
        actual = reply.json()['output'][0]['content'][0]['text']
    else:
        actual = reply.json()['choices'][0]['message']['content']
    assert actual == text
    row, = trace_rows('sync_settled')
    assert row['request_id'] == reply.headers['x-request-id'] and SECRET not in str(row)
    assert row['protocol'] == ('responses' if responses else 'chat')
    assert row['finish'] == ('completed' if responses else 'stop') and row['terminal']
    assert row['fence'] == (mode != 'clean')
    if responses and stream:
        assert row['final_fence'] == row['fence']
    for side, present in [('in', mode != 'missing'), ('out', mode not in ('missing', 'dropped'))]:
        assert row[side + '_schema'] == present
        assert row[side + '_format'] == ('json_schema' if present else 'missing')
        assert row.get(side + '_strict') is (True if present else None)
    assert row.get('schema_equal') is (None if not row['out_schema'] else mode != 'changed')
    assert _parse(json.dumps(row))['fence'] == row['fence']


def test_invalid_type_is_redacted(models, trace_rows):
    client, _ = models
    r = client.post(CHAT, headers=headers(), json=dict(BODY, response_format={'type': SECRET}))
    assert r.status_code == 422
    row, = trace_rows('operation_failed')
    assert row['in_format'] == 'invalid' and SECRET not in str(row) and 'out_format' not in row
    for k in ('fence', 'in_format', 'finish', 'schema_equal'):
        with pytest.raises(ValueError):
            diagnostics.snapshot('sync_settled', {k: SECRET})


def test_split_fences_and_unconfirmed_stream():
    for text in ['a``b`', '```', 'a```b', '````', 'xx`a``']:
        for i in range(len(text)+1):
            for j in range(i, len(text)+1):
                t = SyncTrace('req')
                for chunk in [text[:i], '', text[i:j], None, text[j:]]:
                    t.delta(chunk)
                assert t.fields.get('fence') is (True if TICKS in text else None)
                t.finish_text('length')
                assert t.fields['fence'] == (TICKS in text)


def test_responses_deltas_and_terminal_are_distinct():
    t = SyncTrace('req')
    t.fields['stream'] = True
    t.delta('clean')
    t.final(result('incomplete', text=TICKS), True)
    assert t.fields['fence'] is False and t.fields['final_fence'] is True
    assert t.fields['finish'] == 'incomplete'


def test_observation_failure_does_not_change_request(models, trace_rows, monkeypatch):
    from maas_platform import inference_trace

    client, _ = models

    def broken(*args, **kwargs):
        raise ValueError(SECRET)

    monkeypatch.setattr(inference_trace, '_format', broken)
    monkeypatch.setattr(inference_trace._Fence, 'add', broken)
    mock_upstream(client, lambda _: response(Upstream(TERMINAL, USAGE, DONE)))
    reply = client.post(CHAT, headers=headers(), json=dict(BODY, stream=True, response_format=FORMAT))
    assert reply.status_code == 200 and '[DONE]' in reply.text
    row, = trace_rows('sync_settled')
    assert row['receipt'] == 'written' and 'fence' not in row and SECRET not in str(row)


def test_cut_stream_is_not_clean(models, trace_rows):
    client, _ = models
    mock_upstream(client, lambda _: response(Upstream(frame([{'delta': {'content': 'partial'}}]))))
    reply = client.post(CHAT, headers=headers(), json=dict(BODY, stream=True))
    assert '[DONE]' not in reply.text
    row, = trace_rows('sync_settled')
    assert row['in_format'] == row['out_format'] == 'missing'
    assert 'finish' not in row and 'fence' not in row and not row.get('terminal')
