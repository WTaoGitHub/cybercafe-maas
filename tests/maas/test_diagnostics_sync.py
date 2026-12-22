"""E18 request correlation and settlement on real isolated PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading

import asyncio
import pytest

from maas_platform import api, diagnostics as diag
from maas_platform.capacity_trace import attempt_ref
from test_chat_integration import BODY, CHAT, MODEL, apply_ready_capacity, chat_env, completion, mock_upstream
from test_chat_stream_integration import DONE, TERMINAL, USAGE, WORD, Upstream, response
from test_integration import env, headers, submit

SECRET = 'private-SENTINEL'


def test_submission_precedes_response_failure(env, trace_rows, monkeypatch):
    client, *_ = env
    def invalid(row):
        raise KeyError(SECRET)
    monkeypatch.setattr(api, 'task_response', invalid)
    reply = submit(client)
    assert reply.status_code == 503
    submitted, = trace_rows('task_submitted')
    error, = trace_rows('operation_failed')
    assert error['request_id'] == submitted['request_id'] == reply.json()['error']['request_id']
    assert error['task_id'] == submitted['task_id'] and submitted['created']
    assert error['stage'] == 'response' and error['exc_type'] == 'KeyError'
    assert error['exc_location'].startswith('api.py:') and SECRET not in str(error)


def test_validation_and_auth_redacted(env, trace_rows):
    client, *_ = env
    for auth in (headers(), {'Authorization': 'Bearer ' + SECRET}):
        reply = client.post('/maas/v1/tasks', headers={**auth, 'X-Request-ID': SECRET}, json={'private': SECRET})
        assert reply.status_code in (401, 422)
        row = trace_rows('operation_failed')[-1]
        assert row['request_id'] == reply.headers['x-request-id'] and row['status'] == reply.status_code
    errors = trace_rows('operation_failed')
    assert [e['stage'] for e in errors] == ['validation', 'auth']
    assert SECRET not in str(errors) and not trace_rows('task_submitted')


@pytest.mark.parametrize('slots', [None, 1])
@pytest.mark.parametrize('chunks', [0, 1, 100])
def test_one_summary_only_after_cleanup(chat_env, trace_rows, slots, chunks, monkeypatch):
    client, service = chat_env
    ingress = client.app.state.sync_ingress
    ingress.request_slots = threading.BoundedSemaphore(slots) if slots else None
    stream = Upstream(*([WORD] * chunks), TERMINAL, USAGE, DONE)
    mock_upstream(client, lambda _: response(stream) if chunks else completion())
    seen = []
    put = trace_rows.writer.queue.put_nowait
    def check(item):
        if item[1] == 'sync_settled':
            seen.append((stream.closed, not slots or ingress.request_slots.acquire(blocking=False)))
        put(item)
    monkeypatch.setattr(trace_rows.writer.queue, 'put_nowait', check)
    reply = client.post(CHAT, json={**BODY, 'stream': bool(chunks)}, headers=headers())
    assert reply.status_code == 200
    assert seen == [(bool(chunks), True)]
    summary, = trace_rows('sync_settled')
    assert summary['request_id'] == reply.headers['x-request-id']
    assert summary['commit'] == 'ack' and summary['receipt'] == 'written' and summary['terminal']
    with service.db.transaction() as c:
        row, = c.execute('SELECT token,state,outcome FROM sync_activity').fetchall()
    assert summary['sync_state'] == row['state'] and summary['outcome'] == row['outcome']
    assert summary['attempt_ref'] == attempt_ref(row['token']) and row['token'] not in str(summary)
    assert not trace_rows('operation_failed')


def test_lost_commit_confirmation_not_replaced_by_cleanup(chat_env, trace_rows, monkeypatch):
    client, service = chat_env
    original = service.db.transaction
    finished = []
    @contextmanager
    def lost_ack():
        with original() as c:
            yield c
        finished.append(True)
        if len(finished) == 1:
            raise ValueError(SECRET)
    def upstream(_):
        monkeypatch.setattr(service.db, 'transaction', lost_ack)
        return response(Upstream(WORD, TERMINAL, USAGE, DONE))
    mock_upstream(client, upstream)
    reply = client.post(CHAT, json={**BODY, 'stream': True}, headers=headers())
    assert reply.status_code == 200 and '[DONE]' not in reply.text
    first, second = trace_rows('sync_settled')
    assert first['commit'] == 'unconfirmed' and first['receipt'] == 'unknown'
    assert 'outcome' not in first and 'sync_state' not in first
    assert second['commit'] == 'no_change' and second['receipt'] == 'not_written'
    assert first['attempt_ref'] == second['attempt_ref'] and len(finished) == 2
    with original() as c:
        assert c.execute('SELECT count(*) AS n FROM ocr_usage_records').fetchone()['n'] == 1


def test_two_concurrent_sync_requests_do_not_share_trace(chat_env, trace_rows):
    client, service = chat_env
    apply_ready_capacity(service, {11: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 2}})
    service.pause(False)
    barrier = threading.Barrier(2)
    async def upstream(request):
        await asyncio.to_thread(barrier.wait, 4)
        return completion()
    mock_upstream(client, upstream)
    with ThreadPoolExecutor(2) as workers:
        replies = list(workers.map(lambda _: client.post(CHAT, headers=headers(), json=BODY), range(2)))
    assert [r.status_code for r in replies] == [200, 200]
    gates = {r['request_id']: r['attempt_ref'] for r in trace_rows(diag.ADMISSION)}
    results = {r['request_id']: r['attempt_ref'] for r in trace_rows('sync_settled')}
    assert len(set(results.values())) == 2 and results == gates
    assert set(results) == {r.headers['x-request-id'] for r in replies}


@pytest.mark.parametrize('responses', [False, True])
def test_client_gone_after_commit_before_terminal(chat_env, trace_rows, monkeypatch, responses):
    """The final ASGI send fails after the receipt committed. It cannot undo or repeat it."""
    from starlette.requests import ClientDisconnect
    from maas_platform.chat_stream import SyncStreamResponse
    from test_responses_integration import PATH, REQUEST, event, result

    client, service = chat_env
    ingress = client.app.state.sync_ingress
    slots = ingress.request_slots = threading.BoundedSemaphore(1)
    if responses:
        path, body = PATH, REQUEST
        upstream = Upstream(event('response.created', response=result('in_progress')),
                            event('response.output_text.delta', delta='OK'),
                            event('response.completed', response=result()))
        terminal = b'response.completed'
    else:
        path, body = CHAT, BODY
        upstream = Upstream(WORD, TERMINAL, USAGE, DONE)
        terminal = b'[DONE]'
    mock_upstream(client, lambda _: response(upstream))
    original = SyncStreamResponse.stream_response
    disconnects = []

    async def reject_terminal(self, send):
        async def deliver(message):
            if terminal in message.get('body', b''):
                assert self.settled
                with service.db.transaction() as conn:
                    assert conn.execute('SELECT count(*) AS n FROM ocr_usage_records').fetchone()['n'] == 1
                assert not trace_rows('sync_settled')
                disconnects.append(True)
                raise ClientDisconnect()
            await send(message)
        await original(self, deliver)

    monkeypatch.setattr(SyncStreamResponse, 'stream_response', reject_terminal)
    client.post(path, headers=headers(), json={**body, 'stream': True})
    assert disconnects == [True] and upstream.closed and slots.acquire(blocking=False)
    slots.release()
    summary, = trace_rows('sync_settled')
    assert summary['commit'] == 'ack' and summary['receipt'] == 'written'
    with service.db.transaction() as conn:
        assert conn.execute("SELECT count(*) AS n FROM sync_activity WHERE outcome='SUCCEEDED'").fetchone()['n'] == 1
        assert conn.execute('SELECT count(*) AS n FROM maas_dispatch_slots').fetchone()['n'] == 0
        assert conn.execute('SELECT count(*) AS n FROM ocr_usage_records').fetchone()['n'] == 1
