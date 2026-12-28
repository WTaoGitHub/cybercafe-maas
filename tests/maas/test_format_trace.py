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
    assert 'in_max_tokens' not in row and row['out_max_tokens'] == 512
    assert ('json_valid' in row) == (not stream and mode != 'missing')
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


@pytest.mark.parametrize('responses', [False, True])
@pytest.mark.parametrize('case', ['valid', 'missing', 'cut', 'object', 'error', 'large'])
def test_nonstream_structure(models, trace_rows, monkeypatch, responses, case):
    from maas_platform import inference_trace
    client, _ = models
    fmt = {'type': 'json_object'} if case == 'object' else SCHEMA if responses else FORMAT
    if responses:
        payload = dict(model=BODY['model'], input=SECRET, text={'format': fmt}, max_output_tokens=2048)
    else:
        payload = dict(BODY, response_format=fmt, max_completion_tokens=2048)
    text = {'cut': '{"ok":', 'missing': json.dumps({SECRET: True}),
            'large': ' ' * 65536 + '{}', 'object': '{}'}.get(case, '{"ok":true}')
    if case == 'error':
        def broken(*args):
            raise RuntimeError(SECRET)
        monkeypatch.setattr(inference_trace, 'inspect_text', broken)

    def upstream(req):
        assert json.loads(req.content)['max_output_tokens' if responses else 'max_tokens'] == 2048
        if responses:
            obj = result(text=text[:3])
            obj['output'][0]['content'].append(dict(type='output_text', text=text[3:]))
            if case == 'cut':
                obj.update(status='incomplete', incomplete_details={'reason': 'max_output_tokens'})
        else:
            obj = completion().json()
            obj['choices'][0]['message']['content'] = text
            if case == 'cut':
                obj['choices'][0]['finish_reason'] = 'length'
        return httpx.Response(200, json=obj)

    mock_upstream(client, upstream)
    r = client.post(PATH if responses else CHAT, headers=headers(), json=payload)
    assert r.status_code == 200 and r.headers['x-usage-id']
    actual = (''.join(p['text'] for p in r.json()['output'][0]['content']) if responses
              else r.json()['choices'][0]['message']['content'])
    assert actual == text
    row, = trace_rows('sync_settled')
    assert row['receipt'] == 'written' and SECRET not in str(row)
    assert row['in_max_tokens'] == row['out_max_tokens'] == 2048
    assert _parse(json.dumps(row))['out_max_tokens'] == 2048
    if case in ('error', 'large'):
        assert row['structure_skip'] == ('error' if case == 'error' else 'limit')
        assert 'json_valid' not in row and 'schema_valid' not in row
    else:
        assert row['json_valid'] is (case != 'cut')
        if case in ('object', 'cut'):
            assert 'schema_valid' not in row
            if case == 'cut':
                assert row['finish'] == ('incomplete' if responses else 'length')
        else:
            assert row['schema_valid'] is (case == 'valid')
            assert row['schema_error_count'] == (0 if case == 'valid' else 2)
            if case == 'missing':
                assert row['schema_error_kind'] == 'required'


def test_trace_structure_budget_and_whitelist():
    from maas_platform.structure_trace import inspect_text, MAX_ERRORS
    rule = dict(type='array', items=dict(type='string', enum=['x']))
    assert inspect_text(['NaN'], rule) == dict(json_valid=False)
    assert inspect_text([], rule) == dict(structure_skip='no_text')
    assert inspect_text([json.dumps(['x'] * 8192)], rule) == dict(json_valid=True, structure_skip='limit')
    assert inspect_text([json.dumps([True] * 20)], rule)['schema_error_count'] == MAX_ERRORS
    for key, value in [('schema_error_count', MAX_ERRORS + 1), ('schema_error_kind', SECRET),
                       ('json_valid', 1), ('schema_valid', SECRET), ('structure_skip', SECRET),
                       ('in_max_tokens', True), ('out_max_tokens', -1)]:
        with pytest.raises(ValueError):
            diagnostics.snapshot('sync_settled', {key: value})


def test_trace_output_limit_alias_and_default():
    t = SyncTrace('req')
    t.incoming({'max_tokens': 123}, False)
    t.outgoing({}, {'max_tokens': 456})
    assert t.fields['in_max_tokens'] == 123 and t.fields['out_max_tokens'] == 456
    t = SyncTrace('req')
    t.incoming({}, True)
    t.outgoing({}, {'max_output_tokens': 512})
    assert 'in_max_tokens' not in t.fields and t.fields['out_max_tokens'] == 512


def test_schema_subset_against_reference():
    """Optional independent check with the video evaluation environment's jsonschema package."""
    from maas_platform.structure_trace import inspect_text
    from maas_platform.responses_connector import check_schema
    validator = pytest.importorskip('jsonschema').Draft202012Validator
    rules = [
        dict(type='object', properties={'x': dict(type='boolean')}, required=['x'], additionalProperties=False),
        dict(type='array', prefixItems=[dict(type='integer')], items=dict(type='string'), minItems=1, maxItems=2),
        dict(type='string', minLength=1, maxLength=2), dict(type='integer', minimum=0, maximum=2),
        dict(type='number', enum=[1, 2]), dict(type='boolean', enum=[True]), dict(type='null'),
    ]
    for rule in rules:
        check_schema(rule)
        for obj in (True, False, 0, 1, 1.0, 1.5, -1, 3, None, '', '中', 'ABC', [], [1], [1, 'a'], [1, 1],
                    [True, 1, 2], {}, {'x': 0}, {'x': False}, {'y': 1}):
            row = inspect_text([json.dumps(obj)], rule)
            assert row['schema_valid'] == validator(rule).is_valid(obj), (rule, obj)


def test_annotation_schema_errors_follow_incoming_rules():
    segment = dict(type='object', properties={
        'description_en': dict(type='string', minLength=1),
        'evidence': dict(type='array', items=dict(type='string', enum=['frame']), minItems=1)},
        required=['description_en', 'evidence'])
    schema = dict(type='array', prefixItems=[segment], items=segment)
    original = {'response_format': {'type': 'json_schema', 'json_schema': {'schema': schema}}}
    good = dict(description_en=SECRET, evidence=['frame'])
    for bad, kind in [({'evidence': ['frame']}, 'required'), (dict(good, description_en=''), 'minLength'),
                      (dict(good, evidence=SECRET), 'type'), (dict(good, evidence=['other']), 'enum')]:
        trace = SyncTrace('req')
        trace.incoming(original, False)
        trace.outgoing(original, {})
        trace.structure(original, {'choices': [{'message': {'content': json.dumps([good, bad])}}]}, False)
        assert trace.fields['schema_error_kind'] == kind and trace.fields['schema_error_count'] == 1
        assert SECRET not in str(trace.fields)


def test_decoder_resource_limit_is_unknown(monkeypatch):
    from maas_platform.structure_trace import inspect_text

    def exhausted(*args, **kwargs):
        raise RecursionError

    monkeypatch.setattr(json, 'loads', exhausted)
    assert inspect_text(['[]'], None) == {'structure_skip': 'limit'}
