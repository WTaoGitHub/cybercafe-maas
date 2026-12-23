import asyncio
import threading
from types import SimpleNamespace

import pytest

from maas_platform.errors import ServiceError
from maas_platform.worker import Worker


class Service:
    def __init__(self,event):
        self.event=event;self.claimed=0;self.recovered=0;self.deferred=[]
        self.settings=SimpleNamespace(heartbeat_seconds=1)
    def recover(self):self.recovered+=1
    def claim(self, **kwargs):self.claimed+=1;return {'id':'task_test','attempts':1}
    def defer_dispatch(self,task,reason):self.deferred.append((task['id'],reason));return True


def test_signal_before_claim_does_no_db_work():
    stop=threading.Event();stop.set();s=Service(stop)
    assert not Worker(s,stop_claiming=stop).run_once()
    assert s.recovered==s.claimed==0


def test_signal_during_recovery_does_not_claim():
    stop=threading.Event();s=Service(stop);s.recover=stop.set
    assert not Worker(s,stop_claiming=stop).run_once() and s.claimed==0


def test_signal_racing_with_claim_defers_only_unsent_attempt():
    stop=threading.Event();s=Service(stop);old=s.claim
    def claim(**kwargs):stop.set();return old(**kwargs)
    s.claim=claim
    assert Worker(s,executor_id='executor-test',stop_claiming=stop).run_once()
    assert s.deferred==[('task_test','EXECUTOR_DRAINING')]


def test_process_identity_is_stable_for_a_worker_and_distinct_between_workers():
    a=Worker(None);b=Worker(None)
    assert a.executor_id==a.executor_id and a.executor_id!=b.executor_id


@pytest.mark.parametrize('code', ['AUTH_DENIED', 'MAINTENANCE_PAUSED'])
def test_failed_writeback_keeps_sibling_running_and_allows_next_claim(code, monkeypatch, caplog, trace_rows):
    stop = threading.Event()
    started = threading.Event()
    next_started = asyncio.Event()
    bad = 'task_' + 'b' * 32
    tasks = iter(['slow', bad, 'next'])
    completed, writes = [], []

    def claim(**kwargs):
        name = next(tasks, None)
        if name is None:
            return None
        return dict(id=name, token=name, attempts=1)

    def context(task, started_at):
        if task['id'] == bad:
            assert started.wait(3)
            raise ServiceError(code, 'fixture')
        return SimpleNamespace(task=task, model={'driver':'mock'})

    def writeback(task, *, reason=None, error=None, trace=None):
        writes.append((task['id'], reason if error is None else error.code))
        raise OSError('database unavailable')

    async def execute(ctx, client, draining):
        if ctx.task['id'] == 'slow':
            started.set()
            # Keep this request in flight until the failed sibling frees its slot.
            await next_started.wait()
        elif ctx.task['id'] == 'next':
            next_started.set()
            stop.set()

    service = SimpleNamespace(claim=claim, finish=writeback, defer_dispatch=writeback)
    worker = Worker(service, stop_claiming=stop)
    monkeypatch.setattr(worker, '_context', context)
    monkeypatch.setattr(worker, '_finish', lambda ctx, output: completed.append(ctx.task['id']))
    monkeypatch.setattr('maas_platform.worker.adapter_for', lambda driver:
                        SimpleNamespace(requires_upstream=True, execute_async=execute))
    asyncio.run(asyncio.wait_for(worker._dispatch(None, 2, None), 6))
    assert writes == [(bad, code)]
    assert sorted(completed) == ['next', 'slow']
    failure, = trace_rows('operation_failed')
    assert not worker.active and failure['task_id'] == bad
    assert failure['exc_type'] == 'OSError' and 'database unavailable' not in str(failure) + caplog.text


def test_drain_writeback_failure_keeps_lease_without_retry(trace_rows):
    draining = "task_" + "d" * 32
    stop = threading.Event()
    stop.set()
    calls = []

    def defer(task, reason):
        calls.append((task['id'], reason))
        raise OSError('database unavailable')

    worker = Worker(SimpleNamespace(defer_dispatch=defer), stop_claiming=stop)
    asyncio.run(worker._execute({'id':draining, 'token':'t', 'attempts':1}, None))
    assert calls == [(draining, 'EXECUTOR_DRAINING')]
    failure, = trace_rows('operation_failed')
    assert failure['task_id'] == draining and failure['exc_type'] == 'OSError'


def test_explicit_task_cancellation_still_propagates(monkeypatch):
    worker = Worker(None)
    started = asyncio.Event()

    async def execute(ctx, client, draining):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, '_context', lambda *_: SimpleNamespace(model={'driver':'mock'}))
    monkeypatch.setattr('maas_platform.worker.adapter_for', lambda driver:
                        SimpleNamespace(requires_upstream=True, execute_async=execute))

    async def cancel():
        request = asyncio.create_task(worker._execute({'id':'cancel', 'token':'t', 'attempts':1}, None))
        await asyncio.wait_for(started.wait(), 3)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    asyncio.run(cancel())
    assert not worker.active
