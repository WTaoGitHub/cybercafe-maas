"""Use the real sync admission and settlement code with a slow GPUStack transport."""
import asyncio
import json

import httpx
import pytest

from maas_platform.chat_stream import StreamDeadline
from maas_platform.model_detail import validate_protocol
from test_chat_integration import BODY, CHAT, MODEL, chat_env, completion, mock_upstream
from test_chat_stream_integration import WORD, frame, records, response
from test_integration import env, headers
from test_responses_integration import PATH, REQUEST, event, result


def configure(service, runtime=300):
    file = service.settings.catalog_file
    catalog = json.loads(file.read_text())
    catalog[MODEL].update(max_runtime_s=runtime, streaming=dict(first_output_timeout_s=1, idle_timeout_s=1))
    file.write_text(json.dumps(catalog))


def test_only_output_moves_the_idle_deadline():
    clock = StreamDeadline(10, 300, dict(first_output_timeout_s=120, idle_timeout_s=60))
    clock.progress('', 115)
    assert (clock.cutoff, clock.phase) == (130, 'first_output')
    clock.progress('abc', 120)
    clock.progress(None, 135)
    assert (clock.cutoff, clock.phase) == (180, 'idle')
    for t in (170, 220, 270):
        clock.progress('word', t)
    assert (clock.cutoff, clock.phase) == (310, 'total')


@pytest.mark.parametrize('stages', [None, {}, {'idle_timeout_s': 1}, 'automatic',
    *[dict(first_output_timeout_s=5, idle_timeout_s=n) for n in (0, -1, True, 1.5, 11)]])
def test_invalid_streaming_configuration_rejected(stages):
    with pytest.raises(ValueError, match='streaming'):
        validate_protocol(MODEL, dict(driver='gpustack.chat', max_runtime_s=10, streaming=stages))


def test_no_streaming_configuration_for_ocr():
    with pytest.raises(ValueError, match='streaming'):
        validate_protocol('ocr.default', dict(driver='gpustack.ocr', max_runtime_s=25,
                                              streaming=dict(first_output_timeout_s=5, idle_timeout_s=5)))


@pytest.mark.parametrize('path,body', [(CHAT, BODY), (PATH, REQUEST)])
@pytest.mark.parametrize('scenario', ['headers', 'first_output', 'idle', 'total'])
def test_stream_timeout_stages_and_settlement(chat_env, path, body, scenario, trace_rows):
    client, service = chat_env
    configure(service, runtime=2 if scenario == 'total' else 300)
    delta = WORD if path == CHAT else event('response.output_text.delta', delta='word')
    empty = (frame([dict(index=0, delta={'role': 'assistant', 'content': ''}, finish_reason=None)])
             if path == CHAT else event('response.output_text.delta', delta=''))

    class Feed(httpx.AsyncByteStream):
        async def __aiter__(self):
            if scenario == 'idle':
                yield delta
            for _ in range(14):
                yield delta if scenario == 'total' else b': heartbeat\n\n' + empty
                await asyncio.sleep(0.2)

    async def upstream(request):
        if scenario == 'headers':
            await asyncio.sleep(1.2)
        return response(Feed())

    mock_upstream(client, upstream)
    reply = client.post(path, headers=headers(), json={**body, 'stream': True})
    if scenario == 'headers':
        assert reply.status_code == 503
        error = reply.json()['error']
        assert not error['retryable']
    else:
        assert reply.status_code == 200 and '[DONE]' not in reply.text
        last = records(reply)[-1]
        error = last['error'] if path == CHAT else last
    assert error['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    assert error['timeout_phase'] == ('first_output' if scenario == 'headers' else scenario)
    summary, = trace_rows('sync_settled')
    assert summary['timeout_phase'] == error['timeout_phase'] and summary['request_id'] == error['request_id']
    assert summary['receipt'] == 'not_written' and not trace_rows('operation_failed')
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']


@pytest.mark.parametrize('path,body', [(CHAT, BODY), (PATH, REQUEST)])
def test_non_streaming_uses_the_full_model_budget(chat_env, path, body):
    client, service = chat_env
    configure(service)
    service.settings.sync_connect_timeout_seconds = 4

    async def upstream(request):
        assert request.extensions['timeout']['connect'] == 4
        assert request.extensions['timeout']['read'] == 300
        await asyncio.sleep(1.1)
        return completion() if path == CHAT else httpx.Response(200, json=result())

    mock_upstream(client, upstream)
    reply = client.post(path, headers=headers(), json=body)
    assert reply.status_code == 200 and reply.headers['x-usage-id']
    with service.db.transaction() as db:
        row = db.execute('SELECT state, deadline-created_at AS budget FROM sync_activity').fetchone()
    assert row['state'] == 'COMPLETED' and 300 <= row['budget'].total_seconds() < 301


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('exc', [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout])
def test_only_confirmed_connection_failures_are_retryable(chat_env, stream, exc):
    client, service = chat_env
    configure(service)

    def fail(request):
        assert request.extensions['timeout']['connect'] == 5
        raise exc('transport failure')

    mock_upstream(client, fail)
    reply = client.post(CHAT, headers=headers(), json={**BODY, 'stream': stream})
    assert reply.status_code == 503
    error = reply.json()['error']
    retry = exc != httpx.ReadTimeout
    assert error['retryable'] is retry
    assert error['code'] == ('UPSTREAM_CONNECT_FAILED' if retry else 'UNKNOWN_BACKEND_ACTIVITY')
    assert error.get('timeout_phase') == {httpx.ConnectError: None, httpx.ConnectTimeout: 'connect',
                                         httpx.ReadTimeout: 'first_output' if stream else 'total'}[exc]
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == ('COMPLETED' if retry else 'UNKNOWN')
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']


@pytest.mark.parametrize('path,body', [(CHAT, BODY), (PATH, REQUEST)])
def test_non_streaming_total_includes_receiving_body(chat_env, path, body):
    client, service = chat_env
    configure(service, runtime=1)

    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(10):
                yield b' '
                await asyncio.sleep(.2)

    mock_upstream(client, lambda _: httpx.Response(200, stream=SlowBody()))
    reply = client.post(path, headers=headers(), json=body)
    assert reply.status_code == 503
    error = reply.json()['error']
    assert error['timeout_phase'] == 'total' and not error['retryable']
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']
