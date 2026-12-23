"""Run with pytest and a disposable MAAS_TEST_DATABASE_URL ending in _test."""
import json

import pytest

from maas_platform.metering import receipt
from test_chat_integration import BODY, CHAT, PUBLIC_MODEL, chat_env, completion, mock_upstream
from test_chat_stream_integration import DONE, TERMINAL, USAGE, WORD, Upstream, frame, records, response
from test_integration import env, headers, sync_setup
from test_responses_integration import PATH, REQUEST, reply, result
from test_single_slot_sync_priority_integration import ok_reply


INVALID = 'UPSTREAM_USAGE_INVALID'
ABSENT = 'UPSTREAM_USAGE_ABSENT'
ZERO = frame([], usage={'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0})
NULL = frame([], usage=None)


@pytest.mark.parametrize('chunks,reason', [
    ((WORD, TERMINAL), ABSENT),
    ((WORD, TERMINAL, NULL), ABSENT),
    ((USAGE, WORD, TERMINAL), INVALID),
    ((NULL, WORD, TERMINAL, USAGE), INVALID),
    ((WORD, TERMINAL, USAGE, USAGE), INVALID),
    ((WORD, TERMINAL, USAGE, ZERO), INVALID),
    ((WORD, TERMINAL, frame([], usage={'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 4})), INVALID),
    ((WORD, TERMINAL, frame([], id='other', usage=None)), INVALID),
    ((frame([{'delta': {}}], id='other'), TERMINAL, ZERO), INVALID),
    ((frame([{'delta': {}}], usage={'prompt_tokens': 9, 'completion_tokens': 5}), TERMINAL), ABSENT),
    ((frame([], id=''), frame([{'delta': {}}], id=3, usage=None), frame([], id={}), TERMINAL, ZERO), None),
])
def test_receipt_validation_never_changes_chat_output(chat_env, chunks, reason):
    client, service = chat_env
    mock_upstream(client, lambda _: response(Upstream(*chunks, DONE)))
    source = [json.loads(chunk[6:]) for chunk in chunks]
    generated = [f for f in source if f['choices']]
    reports = [f for f in source if not f['choices'] and 'usage' in f]
    for include in (True, False):
        value = client.post(CHAT, headers=headers(), json={
            **BODY, 'stream': True, 'stream_options': {'include_usage': include}})
        assert value.status_code == 200 and value.text.endswith('data: [DONE]\n\n')
        expected = generated + (reports[-1:] if include else [])
        assert records(value) == [{**f, 'model': PUBLIC_MODEL} for f in expected]
    with service.db.transaction() as c:
        rows = c.execute('SELECT receipt FROM ocr_usage_records').fetchall()
    assert len(rows) == 2
    for row in rows:
        assert row['receipt']['status'] == 'final'
        tokens = row['receipt']['tokens']
        assert tokens['reason'] == reason
        if reason:
            assert tokens['status'] == 'unavailable'
            assert tokens['input_tokens'] is tokens['output_tokens'] is tokens['source'] is None
        else:
            assert tokens['status'] == 'available'
            assert tokens['input_tokens'] == tokens['output_tokens'] == 0


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('path', [CHAT, PATH])
def test_expiry_before_success_suppresses_terminal_and_receipt(chat_env, stream, path):
    client, service = chat_env
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        with service.db.transaction() as c:
            c.execute('UPDATE sync_activity SET gpu_finished_at=now(), deadline=now()')
            service.expire_sync(c)
        if path == CHAT:
            return response(Upstream(WORD, TERMINAL, USAGE, DONE)) if stream else completion()
        return reply({'stream': stream}, result())

    mock_upstream(client, upstream)
    body = dict(BODY if path == CHAT else REQUEST, stream=stream)
    if stream and path == CHAT:
        body['stream_options'] = {'include_usage': True}
    value = client.post(path, headers=headers(), json=body)
    assert len(calls) == 1 and 'X-Usage-ID' not in value.headers
    if stream:
        assert value.status_code == 200
        assert '[DONE]' not in value.text and 'response.completed' not in value.text
        assert not any(f.get('choices') == [] for f in records(value))
        error = records(value)[-1]
        if path == CHAT:
            error = error['error']
        else:
            assert error['type'] == 'error'
    else:
        assert value.status_code == 503
        error = value.json()['error']
    assert error['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    if stream and path == PATH:
        assert 'retryable' not in error  # Preserve the existing Responses error event.
    else:
        assert error['retryable'] is False
    with service.db.transaction() as c:
        assert c.execute('SELECT state,outcome FROM sync_activity').fetchone() == {
            'state': 'COMPLETED', 'outcome': 'UNKNOWN'}
        assert not c.execute('SELECT 1 FROM ocr_usage_records').fetchone()
        assert not c.execute('SELECT 1 FROM sync_usage_events').fetchone()


@pytest.mark.parametrize('path', [CHAT, PATH])
def test_receipt_write_failure_reports_stream_error_and_rolls_back(chat_env, path):
    client, service = chat_env
    with service.db.transaction() as c:
        c.execute('ALTER TABLE ocr_usage_records ADD CONSTRAINT test_agent_fail_receipt CHECK (false)')
    if path == CHAT:
        body = dict(BODY, stream=True, stream_options={'include_usage': True})
        mock_upstream(client, lambda _: response(Upstream(WORD, TERMINAL, USAGE, DONE)))
    else:
        body = dict(REQUEST, stream=True)
        mock_upstream(client, lambda _: reply(body, result()))
    value = client.post(path, headers=headers(), json=body)
    assert value.status_code == 200
    assert 'test_agent_fail_receipt' not in value.text
    assert '[DONE]' not in value.text and 'response.completed' not in value.text
    last = records(value)[-1]
    assert (last['error'] if path == CHAT else last)['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    with service.db.transaction() as c:
        assert c.execute('SELECT state, outcome FROM sync_activity').fetchone() == {
            'state': 'UNKNOWN', 'outcome': 'UNKNOWN'}
        assert not c.execute('SELECT 1 FROM ocr_usage_records').fetchone()
        assert not c.execute('SELECT 1 FROM sync_usage_events').fetchone()


def test_finish_evidence_checked_only_for_updated_success(env, monkeypatch):
    client, service, _ = sync_setup(env, monkeypatch, lambda _: ok_reply())
    ingress = client.app.state.sync_ingress
    who = service.auth.authenticate('gpustack_registered_a')
    token = ingress.begin(who, 'ocr.default', 10)
    meter = receipt('sync', token, 'ocr.default', 'ocr-r1')
    for evidence in ({}, {'metering': meter, 'usage_exempt_reason': 'LEGACY_OCR_PASSTHROUGH'},
                     {'usage_exempt_reason': 'invalid'}, {'metering': {**meter, 'source_id': 'other'}}):
        with pytest.raises(ValueError):
            ingress.finish(token, True, True, **evidence)
        with service.db.transaction() as c:
            assert c.execute('SELECT state, usage_exempt_reason FROM sync_activity').fetchone() == {
                'state': 'DISPATCHING', 'usage_exempt_reason': None}
            assert not c.execute('SELECT 1 FROM sync_usage_events').fetchone()
            assert not c.execute('SELECT 1 FROM ocr_usage_records').fetchone()
    assert ingress.finish(token, True, True, meter) == 'committed'
    assert ingress.finish(token, True, True) == 'not_updated'
    service.pause(True)
    probe, _ = ingress.begin_dispatch(who, 'ocr.default', 10, probe=True, request_id_digest=b'x' * 32)
    assert ingress.finish(probe, True, True) == 'committed'
    with service.db.transaction() as c:
        assert not c.execute('SELECT 1 FROM usage_request_links').fetchone()
        assert c.execute('SELECT token FROM sync_usage_events').fetchall() == [{'token': token}]
        assert c.execute('SELECT receipt FROM ocr_usage_records').fetchall() == [{'receipt': meter}]


@pytest.mark.parametrize('path', [CHAT, '/gpustack/v1/chat/completions'])
def test_ocr_exemption_is_distinct_from_a_valid_empty_result(env, monkeypatch, path):
    client, service, _ = sync_setup(env, monkeypatch, lambda _: ok_reply())
    passthrough = client.post(path, headers=headers(), json={'model': 'ocr.default', 'messages': []})
    assert passthrough.status_code == 200 and 'X-Usage-ID' not in passthrough.headers
    image = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA=='}}
    valid = client.post(path, headers=headers(), json={
        'model': 'ocr.default', 'messages': [{'role': 'user', 'content': [image]}]})
    assert valid.status_code == 200
    with service.db.transaction() as c:
        rows = c.execute("""SELECT s.usage_exempt_reason, u.id FROM sync_activity s
                            LEFT JOIN ocr_usage_records u ON u.source_id=s.token
                            WHERE s.outcome='SUCCEEDED' ORDER BY u.id NULLS FIRST""").fetchall()
    assert rows == [{'usage_exempt_reason': 'LEGACY_OCR_PASSTHROUGH', 'id': None},
                    {'usage_exempt_reason': None, 'id': valid.headers['X-Usage-ID']}]
