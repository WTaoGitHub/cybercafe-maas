"""E18 admission order, bounded claims and lease scheduling."""
import asyncio
from contextlib import contextmanager
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from maas_platform import capacity_trace as trace, diagnostics as diag
from maas_platform.capacity_admission import Admission
from maas_platform.worker import Worker
from test_integration import env
from test_single_slot_sync_priority_integration import setup_single_slot_env, ok_reply

TASK = dict(id='task_' + '2'*32, attempts=1, token='synthetic-attempt')


@pytest.mark.parametrize('case', ['accepted', 'unavailable', 'full', 'commit', 'bad_hash', 'bad_fields'])
def test_sync_decision_after_transaction(env, tmp_path, monkeypatch, trace_rows, case):
    _, service, _, _, replicas, install, _, call = setup_single_slot_env(
        env, tmp_path, monkeypatch, wait_seconds=0)
    sent = []
    ingress = install(lambda req: sent.append(True) or ok_reply())
    if case == 'unavailable':
        replicas(0)
    if case == 'full':
        ingress.begin(SimpleNamespace(project='a'), 'pp', 20)
    original = service.db.transaction
    held = threading.local()
    observations = []
    put = trace_rows.writer.queue.put_nowait
    def observe(item):
        if item[1] == diag.ADMISSION:
            observations.append(getattr(held, 'value', False))
        put(item)
    monkeypatch.setattr(trace_rows.writer.queue, 'put_nowait', observe)

    @contextmanager
    def transaction():
        held.value = True
        try:
            with original() as c:
                yield c
                if case == 'commit':
                    raise OSError('unconfirmed')
        finally:
            held.value = False
    monkeypatch.setattr(service.db, 'transaction', transaction)
    if case == 'bad_hash':
        monkeypatch.setattr(trace, 'attempt_ref', lambda token: 1/0)
    if case == 'bad_fields':
        monkeypatch.setattr(Admission, 'decision_fields', lambda *args: 1/0)
    result = call()
    expected = {'full': 429, 'unavailable': 503, 'commit': 503}.get(case, 200)
    assert result.status_code == expected and len(sent) == int(expected == 200)
    events = [r for r in trace_rows(diag.ADMISSION) if r['request_id']]
    if case in ('bad_hash', 'bad_fields'):
        assert not events
    else:
        assert observations == [False] and len(events) == 1
        assert events[0]['decision'] == {'full': 'SYNC_CAPACITY', 'unavailable': 'CAPACITY_UNAVAILABLE'}.get(
            case, 'authorized')


class Candidate:
    decision_fields = Admission.decision_fields
    aliases = {'pp': 'pp'}
    budget = {'global': {'total': 1, 'async_limit': 1}}
    claimed = asynchronous = waiting = {'pp': 0}
    project = {'a': 0}
    project_limit = generation = 1

    def pool(self, model):
        return self.budget['global']


def stage(batch, count):
    for _ in range(count):
        batch.record(Candidate(), 'async_claim', 'pp', 'a', 'CAPACITY_REDUCED', task_id=TASK['id'])


@pytest.mark.parametrize('dispatch', [False, True])
@pytest.mark.parametrize('result', ['empty', 'error', 'cancel'])
def test_empty_failed_and_cancelled_claims(trace_rows, monkeypatch, dispatch, result):
    stop = threading.Event()
    def claim(*, decisions, **kwargs):
        stage(decisions, 2)
        stop.set()
        if result == 'error':
            raise OSError
        if result == 'cancel':
            raise asyncio.CancelledError
    worker = Worker(SimpleNamespace(claim=claim, recover=lambda: None), stop_claiming=stop)
    sleeps = []
    async def record_sleep(delay):
        sleeps.append((delay, len(trace_rows(diag.ADMISSION))))
    monkeypatch.setattr(asyncio, 'sleep', record_sleep)
    run = worker._dispatch(None, 1, None) if dispatch else worker._run_once()
    if result == 'cancel':
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(run)
    elif result == 'error' and not dispatch:
        with pytest.raises(OSError):
            asyncio.run(run)
    else:
        assert not asyncio.run(run)
    assert len(trace_rows(diag.ADMISSION)) == (0 if result == 'cancel' else 2)
    assert not trace_rows('task_claimed')
    if dispatch and result != 'cancel':
        assert sleeps == [(2 if result == 'error' else .5, 2)]


@pytest.mark.parametrize('full', [False, True])
def test_largest_claim_batch_after_active(monkeypatch, full):
    writer = diag._Writer('executor', ['pp'], ['pp'])
    monkeypatch.setattr(diag, '_writer', writer)
    if full:
        writer.queue = queue.Queue(1)
        writer.queue.put_nowait(None)
    times = {}
    renewals = []
    class Active(dict):
        def __setitem__(self, key, value):
            super().__setitem__(key, value)
            times['active'] = time.monotonic()
    def claim(*, decisions):
        stage(decisions, trace.MAX_DENIALS + 2)
        decisions.record(Candidate(), 'async_claim', 'pp', 'a', 'claimed', task_id=TASK['id'], token=TASK['token'])
        times['return'] = time.monotonic()
        return TASK
    def renew(tasks):
        assert tasks == (TASK,)
        renewals.append(time.monotonic())
    service = SimpleNamespace(settings=SimpleNamespace(heartbeat_seconds=.02), heartbeat_many=renew,
                              recover=lambda: None, claim=claim)
    worker = Worker(service)
    worker.active = Active()
    original = writer.queue.put_nowait
    def put(item):
        times.setdefault('put', time.monotonic())
        original(item)
    monkeypatch.setattr(writer.queue, 'put_nowait', put)
    def context(*args):
        times['context'] = time.monotonic()
        return SimpleNamespace(model={'driver': 'mock'})
    async def execute(*args):
        while len(renewals) < 3:
            await asyncio.sleep(.005)
    monkeypatch.setattr(worker, '_context', context)
    monkeypatch.setattr(worker, '_finish', lambda *args: True)
    monkeypatch.setattr('maas_platform.worker.adapter_for',
                        lambda _: SimpleNamespace(requires_upstream=True, execute_async=execute))
    assert asyncio.run(asyncio.wait_for(worker._run_once(), 3))
    assert times['return'] <= times['active'] <= times['put'] <= times['context'] < renewals[0]
    assert not worker.active and writer.losses['overflow'] == 2
    expected = trace.MAX_DENIALS + 2
    assert (writer.losses.get('full') if full else writer.queue.qsize()) == expected
    print('queue_full', full, 'return_active_context_ms',
          [(times[k] - times['return'])*1000 for k in ('active', 'context')],
          'renewals_ms', [(t - times['active'])*1000 for t in renewals])
