"""Run pytest -s on this file with a disposable MAAS_TEST_DATABASE_URL ending in _test.

With PostgreSQL track_commit_timestamp enabled, latency is measured at transaction
commit. Otherwise the tests use the terminal row's database update time.
"""
import asyncio
import json
import threading

import psycopg
import pytest

from maas_platform.capacity import ready_replica_budget
from maas_platform.capacity_admission import configuration
from maas_platform.capacity_observe import publish
from maas_platform.ocr_connector import OCRAdapter
from maas_platform.sync_ingress import SyncIngress
from maas_platform.worker import Worker
from test_integration import env, headers, submit, sync_setup


def ready_capacity(settings, tmp_path, name):
    settings.capacity_policy_file = tmp_path / 'ready.json'
    settings.capacity_policy_file.write_text(json.dumps(dict(replica_source='gpustack_ready', sync_percent=0,
        pools={name: dict(cluster_id=1, model_id=1, owner_principal_id=1, routes={name: 1}, queue_limit=8)})))
    settings.capacity_policy_file.chmod(0o600)
    policy, _, revision = configuration(settings)

    async def replicas(count):
        budget = ready_replica_budget(policy, {1: dict(cluster_id=1, owner_principal_id=1, ready_replicas=count)})
        assert budget['global']['total'] == count
        async with await psycopg.AsyncConnection.connect(settings.database_url) as db:
            observed = (await (await db.execute('SELECT clock_timestamp()')).fetchone())[0]
            assert await publish(db, revision, observed, budget)

    return replicas


@pytest.mark.parametrize('start_delay', [0, .2, .4])
def test_deadlines_with_stuck_execution_and_full_local_slots(env, tmp_path, monkeypatch, start_delay):
    client, service, settings = sync_setup(env, monkeypatch, None)
    settings.lease_seconds = 1
    settings.heartbeat_seconds = .15
    name = 'ocr.default'
    replicas = ready_capacity(settings, tmp_path, name)

    upload = client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'image/png'},
                         content=b'\x89PNG\r\n\x1a\nfixture')
    assert upload.status_code == 201
    image = {'image': {'artifact_id': upload.json()['id']}}
    monkeypatch.setattr('maas_platform.worker.local_slots', lambda *_: (1, 'test limit'))
    heartbeats = []
    renew = service.heartbeat_many

    def heartbeat(tasks):
        heartbeats.append(renew(tasks))
        return heartbeats[-1]

    monkeypatch.setattr(service, 'heartbeat_many', heartbeat)
    stop = threading.Event()
    sent, release = asyncio.Event(), asyncio.Event()
    held = []

    async def stuck(adapter, ctx, *args, **kwargs):
        # _authorize already persisted the dispatch intent. Hold the coroutine past its timeout.
        held.append(ctx.task)
        sent.set()
        await release.wait()
        return b'{}'

    monkeypatch.setattr(OCRAdapter, '_infer', stuck)

    async def exercise():
        await replicas(1)
        service.pause(True)
        service.set_capacity_mode(True)
        service.pause(False)
        ids = {}
        for label, seconds in [('stuck', 3), ('queued', 2)]:
            reply = submit(client, 'test_agent_deadline_' + label, model=name, input=image, timeout_seconds=seconds)
            assert reply.status_code == 202
            ids[label] = reply.json()['id']

        worker = Worker(service, stop_claiming=stop)
        await asyncio.sleep(start_delay)
        running = asyncio.create_task(worker.serve(1))
        try:
            await asyncio.wait_for(sent.wait(), 2)
            await replicas(0)
            # No submissions, customer reads or manual recovery until after both deadlines.
            await asyncio.sleep(5)
            assert list(worker.active) == [held[0]['token']] and len(held) == 1
            assert sum(heartbeats) >= 2 and heartbeats[-1] == 0
            with service.db.transaction() as db:
                rows = db.execute("""SELECT id,state,error_code,attempts,token,result_artifact_id,
                    CASE WHEN current_setting('track_commit_timestamp')='on'
                    THEN pg_xact_commit_timestamp(xmin) ELSE updated_at END - deadline AS lag
                    FROM tasks""").fetchall()
                assert len(rows) == 2
                for label, ident in ids.items():
                    row = next(r for r in rows if r['id'] == ident)
                    assert (row['state'], row['error_code']) == ('FAILED', 'DEADLINE_EXCEEDED')
                    assert row['token'] is None and row['result_artifact_id'] is None
                    assert row['attempts'] == (1 if label == 'stuck' else 0)
                    seconds = row['lag'].total_seconds()
                    assert 0 <= seconds <= 2
                    print(f'deadline_to_terminal {label} {seconds:.6f}s')
                assert db.execute('SELECT state FROM backend_activity').fetchall() == [{'state': 'UNKNOWN'}]
            assert not service.finish(held[0], output={'late': True})
        finally:
            stop.set()
            release.set()
            await asyncio.wait_for(running, 4)
        with service.db.transaction() as db:
            assert db.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n'] == 0
            assert db.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 0

    asyncio.run(exercise())


@pytest.mark.parametrize('max_attempts', [1, 2])
def test_zero_capacity_late_attempt_cannot_replace_terminal_or_retry_result(env, tmp_path, monkeypatch, max_attempts):
    from maas_platform.errors import ServiceError
    from maas_platform.metering import receipt

    client, service, settings = sync_setup(env, monkeypatch, None)
    name = 'ocr.default'
    replicas = ready_capacity(settings, tmp_path, name)
    asyncio.run(replicas(1))
    service.pause(True)
    service.set_capacity_mode(True)
    service.pause(False)
    upload = client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'image/png'},
                         content=b'\x89PNG\r\n\x1a\nfixture')
    assert upload.status_code == 201
    response = submit(client, 'test_agent_late_attempt', model=name, max_attempts=max_attempts,
                      input={'image': {'artifact_id': upload.json()['id']}})
    assert response.status_code == 202
    task_id = response.json()['id']
    original = service.claim()
    service.begin_backend(original)

    asyncio.run(replicas(0))
    assert service.finish(original, error=ServiceError('UNKNOWN_BACKEND_ACTIVITY', 'Isolated transport loss'))
    with service.db.transaction() as db:
        state = db.execute('SELECT state FROM tasks WHERE id=%s', (task_id,)).fetchone()['state']
    assert state == ('RETRY_WAIT' if max_attempts == 2 else 'FAILED')
    assert service.claim() is None

    expected_usage = max_attempts - 1
    if expected_usage:
        asyncio.run(replicas(1))
        retry = service.claim()
        assert retry['id'] == task_id and retry['token'] != original['token']
        service.begin_backend(retry)
        service.complete_backend(retry)
        usage = receipt('task', task_id, name, retry['revision'], {})
        assert service.finish(retry, output={'text': 'accepted retry'}, metering=usage)

    def snapshot():
        with service.db.transaction() as db:
            row = db.execute('SELECT state,error_code,result_artifact_id FROM tasks WHERE id=%s', (task_id,)).fetchone()
            if row['result_artifact_id']:
                assert json.loads(service.store.path(row['result_artifact_id']).read_bytes()) == {'text': 'accepted retry'}
            for table in ('task_usage_events', 'ocr_usage_records'):
                assert db.execute(f'SELECT count(*) AS n FROM {table}').fetchone()['n'] == expected_usage
            assert db.execute("SELECT state FROM backend_activity WHERE token=%s", (original['token'],)).fetchone()['state'] == 'UNKNOWN'
            return row

    before = snapshot()
    assert before['state'] == ('SUCCEEDED' if expected_usage else 'FAILED')
    with pytest.raises(ServiceError) as late:
        service.complete_backend(original)
    assert late.value.code == 'UNKNOWN_BACKEND_ACTIVITY'
    assert not service.finish(original, output={'text': 'stale original'})
    assert snapshot() == before


@pytest.mark.parametrize('cancel', [False, True])
def test_restart_recovers_legacy_lease_queue_and_abandoned_sync(env, cancel):
    client, service, settings, auth, _ = env
    settings.max_running = settings.max_project_running = 3
    reply = submit(client, 'test_agent_old_lease')
    assert reply.status_code == 202
    task = service.claim()
    if cancel:
        service.cancel(auth.authenticate('gpustack_registered_a'), task['id'])
    retry = submit(client, 'test_agent_retry_wait')
    assert retry.status_code == 202
    ingress = SyncIngress(service)
    who = auth.authenticate('gpustack_registered_a')
    sync_token = ingress.begin(who, 'mock.echo', 30)
    gpu_finished = ingress.begin(who, 'mock.echo', 30)
    with service.db.transaction() as db:
        db.execute("UPDATE tasks SET deadline=clock_timestamp()-interval '1 second'")
        db.execute("UPDATE tasks SET state='RETRY_WAIT' WHERE id=%s", (retry.json()['id'],))
        db.execute("UPDATE sync_activity SET deadline=clock_timestamp()-interval '1 second'")
        db.execute('UPDATE sync_activity SET gpu_finished_at=clock_timestamp() WHERE token=%s', (gpu_finished,))
    # The pre-upgrade lease is still live even though the task is overdue.
    with service.db.transaction() as db:
        assert db.execute('SELECT lease_until>clock_timestamp() AS live FROM tasks WHERE id=%s',
                          (task['id'],)).fetchone()['live']
    assert not service.heartbeat(task)
    assert service.recover() == 1 and service.recover() == 0
    with service.db.transaction() as db:
        states = {r['id']: r['state'] for r in db.execute('SELECT id,state FROM tasks')}
        assert states == {task['id']: 'CANCELLED' if cancel else 'FAILED', retry.json()['id']: 'FAILED'}
        sync = db.execute('SELECT token,state,outcome,finished_at FROM sync_activity').fetchall()
        assert {r['token']: r['state'] for r in sync} == {sync_token: 'UNKNOWN', gpu_finished: 'COMPLETED'}
        assert all(r['outcome'] == 'UNKNOWN' and r['finished_at'] is not None for r in sync)
        assert db.execute('SELECT count(*) n FROM sync_usage_events').fetchone()['n'] == 0
