import asyncio
import json
from threading import BoundedSemaphore

import httpx
import pytest

from test_chat_integration import BODY, CHAT, MODEL, ROUTE, chat_env, mock_upstream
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
def test_stream_rewrites_model_and_meters_only_once(chat_env, include_usage):
    client, _ = chat_env
    split = WORD.index('北'.encode()) + 1
    stream = Upstream(WORD[:split], WORD[split:] + TERMINAL[:7], TERMINAL[7:] + USAGE + DONE[:8], DONE[8:])

    def upstream(request):
        assert json.loads(request.content) == {
            **BODY, 'model': ROUTE, 'stream': True, 'stream_options': {'include_usage': True},
            'max_tokens': 512, 'chat_template_kwargs': {'enable_thinking': False}}
        return response(stream)

    mock_upstream(client, upstream)
    body = {**BODY, 'stream': True}
    if include_usage:
        body['stream_options'] = {'include_usage': True}
    reply = client.post(CHAT, headers=headers(), json=body)
    assert reply.status_code == 200 and reply.headers['content-type'].startswith('text/event-stream')
    assert reply.headers['x-accel-buffering'] == 'no' and 'x-usage-id' not in reply.headers
    assert reply.text.endswith('data: [DONE]\n\n') and stream.closed
    chunks = records(reply)
    assert chunks[0]['choices'][0]['delta']['content'] == '北京'
    assert {x['model'] for x in chunks} == {MODEL}
    assert len(chunks) == (3 if include_usage else 2)
    if include_usage:
        assert chunks[-1]['choices'] == [] and chunks[-1]['usage']['total_tokens'] == 10
    received = client.get('/maas/v1/usages', headers=headers()).json()['items']
    item, = received
    assert item['source_type'] == 'sync' and item['tokens']['input_tokens'] == 9


@pytest.mark.parametrize('chunks', [(WORD, TERMINAL, USAGE), (WORD, DONE)])
def test_incomplete_stream_has_no_done_or_usage(chat_env, chunks):
    client, service = chat_env
    mock_upstream(client, lambda _: response(Upstream(*chunks)))
    reply = client.post(CHAT, headers=headers(), json={**BODY, 'stream': True})
    assert reply.status_code == 200 and '[DONE]' not in reply.text
    assert records(reply)[-1]['error']['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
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


def test_stream_disconnect_releases_controller_and_gpu_slot(chat_env):
    client, service = chat_env
    stream = Upstream(WORD)
    mock_upstream(client, lambda _: response(stream))
    api = client.app
    slots = api.state.sync_ingress.request_slots = BoundedSemaphore(2)

    async def exercise():
        stream.release = asyncio.Event()
        first_frame = asyncio.Event()
        disconnect = asyncio.Event()
        body = json.dumps({**BODY, 'stream': True}).encode()
        sent = False
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1',
                 'method': 'POST', 'scheme': 'http', 'path': CHAT, 'query_string': b'', 'root_path': '',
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
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
    assert client.get('/maas/v1/usages', headers=headers()).json()['items'] == []
