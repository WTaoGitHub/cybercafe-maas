import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from threading import BoundedSemaphore, Event

import httpx
import pytest

from test_chat_integration import (BODY, CHAT, MODEL, PUBLIC_MODEL, ROUTE, apply_ready_capacity, chat_env,
                                   completion, mock_upstream)
from test_integration import env, headers


def frame(choices, **extra):
    value = {'id': 'chatcmpl-stream-test', 'object': 'chat.completion.chunk', 'created': 1, 'model': ROUTE,
             'choices': choices, **extra}
    return ('data: ' + json.dumps(value, ensure_ascii=False) + '\r\n\r\n').encode()


WORD = frame([{'index': 0, 'delta': {'content': '北京'}, 'finish_reason': None}])
TERMINAL = frame([{'index': 0, 'delta': {}, 'finish_reason': 'stop'}])
USAGE = frame([], usage={'prompt_tokens': 9, 'completion_tokens': 1, 'total_tokens': 10})
DONE = b'data: [DONE]\r\n\r\n'


class Upstream(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.release = None
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.release is not None:
            await self.release.wait()

    async def aclose(self):
        self.closed = True


def response(stream):
    return httpx.Response(200, headers={'content-type': 'text/event-stream; charset=utf-8'}, stream=stream)


def records(reply):
    return [json.loads(line[6:]) for line in reply.text.splitlines()
            if line.startswith('data: ') and line != 'data: [DONE]']


@pytest.mark.parametrize('include_usage', [False, True])
@pytest.mark.parametrize('requested', [MODEL, PUBLIC_MODEL])
def test_stream_rewrites_model_and_meters_only_once(chat_env, include_usage, requested):
    client, _ = chat_env
    split = WORD.index('北'.encode()) + 1
    stream = Upstream(WORD[:split], WORD[split:] + TERMINAL[:7], TERMINAL[7:] + USAGE + DONE[:8], DONE[8:])

    def upstream(request):
        assert json.loads(request.content) == {
            **BODY, 'model': ROUTE, 'stream': True, 'stream_options': {'include_usage': True},
            'max_tokens': 512, 'min_tokens': 1, 'chat_template_kwargs': {'enable_thinking': False}}
        return response(stream)

    mock_upstream(client, upstream)
    body = {**BODY, 'model': requested, 'stream': True, 'min_tokens': 1}
    if include_usage:
        body['stream_options'] = {'include_usage': True}
    reply = client.post(CHAT, headers=headers(), json=body)
    assert reply.status_code == 200 and reply.headers['content-type'].startswith('text/event-stream')
    assert reply.headers['x-accel-buffering'] == 'no' and 'x-usage-id' not in reply.headers
    assert reply.text.endswith('data: [DONE]\n\n') and stream.closed
    chunks = records(reply)
    assert chunks[0]['choices'][0]['delta']['content'] == '北京'
    assert {x['model'] for x in chunks} == {PUBLIC_MODEL}
    assert len(chunks) == (3 if include_usage else 2)
    if include_usage:
        assert chunks[-1]['choices'] == [] and chunks[-1]['usage']['total_tokens'] == 10
    received = client.get('/maas/v1/usages', headers=headers()).json()['items']
    item, = received
    assert item['model'] == PUBLIC_MODEL
    assert item['source_type'] == 'sync' and item['tokens']['input_tokens'] == 9


@pytest.mark.parametrize('chunks', [(WORD, TERMINAL, USAGE), (WORD, DONE)])
def test_incomplete_stream_has_no_done_or_usage(chat_env, chunks, trace_rows):
    client, service = chat_env
    mock_upstream(client, lambda _: response(Upstream(*chunks)))
    reply = client.post(CHAT, headers=headers(), json={**BODY, 'stream': True})
    assert reply.status_code == 200 and '[DONE]' not in reply.text
    assert records(reply)[-1]['error']['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    summary, = trace_rows('sync_settled')
    assert summary['sync_state'] == 'UNKNOWN' and summary['receipt'] == 'not_written'
    assert summary['commit'] == 'ack' and not summary.get('terminal')
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
    assert client.get('/maas/v1/usages', headers=headers()).json()['items'] == []


def test_stream_open_error_preserves_http_status(chat_env):
    client, service = chat_env
    mock_upstream(client, lambda _: httpx.Response(422, json={'error': 'bad context length'}))
    reply = client.post(CHAT, headers=headers(), json={**BODY, 'stream': True})
    assert reply.status_code == 422 and reply.json()['error']['code'] == 'UPSTREAM_REJECTED'
    with service.db.transaction() as db:
        assert db.execute('SELECT state,outcome FROM sync_activity').fetchone() == {
            'state': 'COMPLETED', 'outcome': 'REJECTED'}


@pytest.mark.parametrize('path,request_body,first_chunk', [
    (CHAT, BODY, WORD),
    ('/maas/v1/responses', {'model': MODEL, 'input': 'Reply Beijing'},
     'data: {"type":"response.output_text.delta","delta":"北京"}\n\n'.encode()),
])
def test_stream_disconnect_releases_controller_and_gpu_slot(chat_env, path, request_body, first_chunk, trace_rows):
    client, service = chat_env
    stream = Upstream(first_chunk)
    mock_upstream(client, lambda _: response(stream))
    api = client.app
    slots = api.state.sync_ingress.request_slots = BoundedSemaphore(2)

    async def exercise():
        stream.release = asyncio.Event()
        first_frame = asyncio.Event()
        disconnect = asyncio.Event()
        body = json.dumps({**request_body, 'stream': True}).encode()
        sent = False
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1',
                 'method': 'POST', 'scheme': 'http', 'path': path, 'query_string': b'', 'root_path': '',
                 'headers': [(b'authorization', b'Bearer gpustack_registered_a'),
                             (b'content-type', b'application/json')]}

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            await disconnect.wait()
            return {'type': 'http.disconnect'}

        async def deliver(message):
            if '北京'.encode() in message.get('body', b''):
                first_frame.set()

        serving = asyncio.create_task(api(scope, receive, deliver))
        try:
            await asyncio.wait_for(first_frame.wait(), 5)
            assert not stream.closed
            denied = await asyncio.to_thread(client.post, CHAT, headers=headers(), json=BODY)
            assert denied.status_code == 429 and denied.json()['error']['code'] == 'SYNC_CAPACITY'
        finally:
            disconnect.set()
            await asyncio.wait_for(serving, 5)

    asyncio.run(exercise())
    assert stream.closed
    assert slots.acquire(blocking=False) and slots.acquire(blocking=False)
    slots.release()
    slots.release()
    summary, = trace_rows('sync_settled')
    assert summary['sync_state'] == 'UNKNOWN' and summary['receipt'] == 'not_written'
    assert summary['commit'] == 'ack' and not summary.get('terminal')
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
    assert client.get('/maas/v1/usages', headers=headers()).json()['items'] == []


@pytest.mark.parametrize('stream_modes', [(False, False), (True, True), (False, True)])
def test_two_sync_slots_are_shared_between_chat_modes(chat_env, stream_modes):
    client, service = chat_env
    policy_file = service.settings.capacity_policy_file
    policy = json.loads(policy_file.read_text())
    policy['pools'][MODEL]['ready_slots_per_replica'] = 2
    policy_file.write_text(json.dumps(policy))
    budget = apply_ready_capacity(service, {11: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 1}})
    assert budget['global'] == {'total': 2, 'sync_reserved': 2, 'async_limit': 0}
    service.pause(False)
    entered = {name: Event() for name in ('first', 'second')}
    release = {name: Event() for name in entered}
    forwarded = []

    class HeldStream(Upstream):
        def __init__(self, name):
            super().__init__()
            self.name = name

        async def __aiter__(self):
            yield WORD
            entered[self.name].set()
            assert await asyncio.to_thread(release[self.name].wait, 8)
            yield TERMINAL + USAGE + DONE

    async def upstream(request):
        body = json.loads(request.content)
        name = body['messages'][0]['content']
        forwarded.append(name)
        if name == 'replacement':
            return completion()
        if body['stream']:
            return response(HeldStream(name))
        entered[name].set()
        assert await asyncio.to_thread(release[name].wait, 8)
        return completion()

    def send(name, stream=False):
        body = {**BODY, 'messages': [{'role': 'user', 'content': name}], 'stream': stream}
        return client.post(CHAT, headers=headers(), json=body)

    mock_upstream(client, upstream)
    with ThreadPoolExecutor(2) as requests:
        first = requests.submit(send, 'first', stream_modes[0])
        second = requests.submit(send, 'second', stream_modes[1])
        try:
            for started in entered.values():
                assert started.wait(5)
            denied = send('denied')
            assert denied.status_code == 429 and denied.json()['error']['code'] == 'SYNC_CAPACITY'
            assert sorted(forwarded) == ['first', 'second']
            release['first'].set()
            assert first.result(timeout=5).status_code == 200
            assert send('replacement').status_code == 200
        finally:
            for done in release.values():
                done.set()
        assert second.result(timeout=5).status_code == 200
    assert len(client.get('/maas/v1/usages', headers=headers()).json()['items']) == 3


@pytest.mark.parametrize('streaming', [False, True])
@pytest.mark.parametrize('finishes', [False, True])
def test_chat_generation_limit_and_sync_deadline(chat_env, streaming, finishes):
    client, service = chat_env
    catalog_file = service.settings.catalog_file
    catalog = json.loads(catalog_file.read_text())
    catalog[MODEL]['max_runtime_s'] = 180 if finishes else 0.5
    catalog_file.write_text(json.dumps(catalog))
    body = {**BODY, 'max_tokens': 2048, 'chat_template_kwargs': {'enable_thinking': False}, 'stream': streaming}

    async def upstream(request):
        sent = json.loads(request.content)
        assert sent == {**body, 'model': ROUTE, **({'stream_options': {'include_usage': True}} if streaming else {})}
        assert request.extensions['timeout']['read'] == (120 if finishes else 0.5)
        if streaming:
            if finishes:
                return response(Upstream(WORD, TERMINAL, USAGE, DONE))
            stream = Upstream(WORD)
            stream.release = asyncio.Event()
            return response(stream)
        if not finishes:
            await asyncio.Event().wait()
        return completion()

    mock_upstream(client, upstream)
    reply = client.post(CHAT, headers=headers(), json=body)
    receipts = client.get('/maas/v1/usages', headers=headers()).json()['items']
    if finishes:
        assert reply.status_code == 200
        assert len(receipts) == 1
        if streaming:
            assert '[DONE]' in reply.text
        return
    assert receipts == []
    if streaming:
        assert reply.status_code == 200 and '[DONE]' not in reply.text
        error = records(reply)[-1]['error']
    else:
        assert reply.status_code == 503
        error = reply.json()['error']
    assert error['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
    mock_upstream(client, lambda _: completion())
    assert client.post(CHAT, headers=headers(), json=BODY).status_code == 200
