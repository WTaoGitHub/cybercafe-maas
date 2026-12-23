"""E18 asynchronous writeback and post-commit isolation against a disposable database."""
from contextlib import contextmanager
import threading

import pytest

from maas_platform.artifacts import lifecycle_lock
from maas_platform.inference_trace import TaskTrace
from maas_platform.worker import Worker
from test_integration import env, submit


@pytest.mark.parametrize('fault', ['none', 'ack_lost', 'extract', 'queue'])
def test_task_writeback_only_publishes_after_both_locks(env, trace_rows, monkeypatch, fault):
    client, service, *_ = env
    original = service.db.transaction
    local = threading.local()
    locks = []
    put = trace_rows.writer.queue.put_nowait

    @contextmanager
    def transaction():
        local.busy = True
        try:
            with original() as connection:
                yield connection
            if fault == 'ack_lost' and getattr(local, 'saving', False):
                raise OSError('private-SENTINEL')
        finally:
            local.busy = False

    def enqueue(item):
        if item[1] in ('task_submitted', 'task_settled'):
            with lifecycle_lock(service.store, blocking=False) as free:
                locks.append((item[1], getattr(local, 'busy', False), free))
            if fault == 'queue':
                raise OSError('private-SENTINEL')
        put(item)

    def fail(*args):
        raise RuntimeError('private-SENTINEL')
    save = service.finish
    def finish(*args, **kwargs):
        local.saving = True
        try:
            return save(*args, **kwargs)
        finally:
            local.saving = False

    monkeypatch.setattr(service.db, 'transaction', transaction)
    monkeypatch.setattr(service, 'finish', finish)
    monkeypatch.setattr(trace_rows.writer.queue, 'put_nowait', enqueue)
    if fault == 'extract':
        monkeypatch.setattr(TaskTrace, 'confirmed', fail)
    created = submit(client)
    assert created.status_code == 202
    assert Worker(service).run_once()
    assert locks == [('task_submitted', False, True), ('task_settled', False, True)]
    with original() as connection:
        row, = connection.execute('SELECT id, state, attempts FROM tasks').fetchall()
        assert row == dict(id=created.json()['id'], state='SUCCEEDED', attempts=1)
        assert connection.execute('SELECT count(*) AS n FROM task_usage_events').fetchone()['n'] == 1
    assert not trace_rows('operation_failed')
    if fault == 'queue':
        assert trace_rows.writer.losses['enqueue'] == 2 and not trace_rows('task_settled')
        return
    claimed, = trace_rows('task_claimed')
    summary, = trace_rows('task_settled')
    assert claimed['attempt_ref'] == summary['attempt_ref'] and 'private-SENTINEL' not in str(summary)
    if fault == 'none':
        assert summary['commit'] == 'ack' and summary['receipt'] == 'not_written'
        assert summary['task_state'] == summary['attempt_state'] == 'SUCCEEDED'
    else:
        assert summary['commit'] == 'unconfirmed' and summary['receipt'] == 'unknown'
        assert 'task_state' not in summary and 'attempt_state' not in summary
