"""Single-slot synchronous priority integration tests against real PostgreSQL."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
from threading import Event
import time

import httpx
import psycopg
import pytest

from maas_platform.capacity import ready_replica_budget
from maas_platform.capacity_admission import configuration
from maas_platform.capacity_observe import publish, status
from maas_platform.errors import ServiceError
from maas_platform.sync_ingress import SyncIngress
from maas_platform.worker import Worker
from test_integration import env, headers, submit


def setup_single_slot_env(env, tmp_path, monkeypatch, *, wait_seconds=3.0, wait_lease=2.0, wait_poll=0.02):
    client, service, settings, auth, _ = env
    settings.max_running = settings.max_project_running = 4
    settings.sync_slot_wait_seconds = wait_seconds
    pools = {'pp': dict(cluster_id=1, owner_principal_id=7, model_id=1, routes={'pp': 1},
                        queue_limit=20, sync_percent=20)}
    catalog = {'pp': dict(driver='gpustack.ocr', revision='test_single_slot',
                          upstream_model='route-pp', max_runtime_s=30)}
    settings.catalog_file.write_text(json.dumps(catalog))
    settings.capacity_policy_file = tmp_path / 'single_slot_policy.json'
    settings.capacity_policy_file.write_text(json.dumps(dict(replica_source='gpustack_ready', pools=pools)))
    settings.capacity_policy_file.chmod(0o600)
    bindings = json.loads(settings.bindings_file.read_text())
    bindings['credentials'][0].update(project='a', models=['pp'])
    settings.bindings_file.write_text(json.dumps(bindings))
    policy, _, revision = configuration(settings)

    def set_replicas(count):
        budget = ready_replica_budget(policy, {1: dict(cluster_id=1, owner_principal_id=7, ready_replicas=count)})

        async def write():
            async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as db:
                observed = (await (await db.execute('SELECT clock_timestamp()')).fetchone())[0]
                assert await publish(db, revision, observed, budget)

        asyncio.run(write())
        return budget

    set_replicas(1)
    service.pause(True)
    assert service.set_capacity_mode(True) == 'enforce'
    service.pause(False)

    actual_client = httpx.AsyncClient

    def install_transport(handler):
        def transport(**kw):
            return actual_client(transport=httpx.MockTransport(handler), **kw)

        monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient', transport)
        monkeypatch.setattr('maas_platform.sync_ingress.local_slots', lambda *_: (16, 'available_memory'))
        ingress = SyncIngress(service, transport)
        ingress.wait_lease_seconds = wait_lease
        ingress.wait_poll_seconds = wait_poll
        client.app.state.sync_ingress = ingress
        return ingress

    image = client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'image/png'},
                        content=b'\x89PNG\r\n\x1a\nfixture').json()['id']

    def enqueue(key):
        r = submit(client, 'test_agent_' + key, model='pp', max_attempts=1,
                   input={'image': {'artifact_id': image}})
        assert r.status_code == 202, r.text
        return r.json()['id']

    def sync_call(request_id=None):
        extra = {'X-Request-ID': request_id} if request_id else {}
        return client.post('/gpustack/v1/chat/completions', headers={**headers(), **extra},
                           json={'model': 'pp', 'messages': []})

    return client, service, settings, auth, set_replicas, install_transport, enqueue, sync_call


@pytest.mark.parametrize('scenario', ['zero_ready', 'no_executor', 'gateway_503'])
def test_cold_start_distinguishes_admission_from_uncertain_dispatch(env, tmp_path, monkeypatch, scenario):
    client, service, _, _, set_replicas, install, enqueue, _ = setup_single_slot_env(env, tmp_path, monkeypatch)
    calls = []

    async def cold_gateway(request):
        calls.append(request.url.path)
        return httpx.Response(503)

    install(cold_gateway)
    if scenario == 'zero_ready':
        set_replicas(0)
    sent = scenario == 'gateway_503'
    if scenario != 'no_executor':
        response = client.post('/maas/v1/chat/completions', headers=headers(), json={'model': 'pp', 'messages': []})
        assert response.status_code == 503
        error = response.json()['error']
        assert error['code'] == ('UNKNOWN_BACKEND_ACTIVITY' if sent else 'CAPACITY_UNAVAILABLE')
        assert error['retryable'] is not sent
    path = '/maas/v1/tasks/' + enqueue(scenario)
    if scenario != 'no_executor':
        assert bool(Worker(service).run_once()) == sent
    task = client.get(path, headers=headers()).json()
    assert task['result'] is None and task['usage'] is None
    if sent:
        assert task['status'] == 'FAILED' and task['attempts'] == 1
        assert task['error']['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    else:
        assert task['status'] == 'QUEUED' and task['attempts'] == 0
        assert client.post(path + '/cancel', headers=headers()).json()['status'] == 'CANCELLED'
    assert calls == ['/v1/chat/completions'] * (2 if sent else 0)
    metrics = service.metrics()
    assert metrics['unknown_sync_activity'] == metrics['unknown_backend_activity'] == int(sent)
    assert metrics['successful_tasks'] == 0
    with service.db.transaction() as c:
        assert not c.execute('SELECT 1 FROM sync_usage_events LIMIT 1').fetchone()
        assert not c.execute('SELECT 1 FROM ocr_usage_records LIMIT 1').fetchone()


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError('Condition not met before timeout')


def waiter_count(service):
    with service.db.transaction() as db:
        return db.execute('SELECT count(*) AS n FROM sync_waiters WHERE lease_until>clock_timestamp()').fetchone()['n']


def ok_reply(node='test_agent_backend'):
    return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(
        {'lines': [], 'text': 'ok', 'elapsed_ms': 1, 'node': node})}}]})


def test_single_slot_async_runs_when_sync_idle_and_yields_next_slot_to_sync(env, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='uvicorn.error.capacity_admission')
    client, service, _, _, _, install_transport, enqueue, sync_call = setup_single_slot_env(
        env, tmp_path, monkeypatch, wait_poll=0.25)
    calls = []
    async_started, async_release = Event(), Event()

    async def upstream(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            async_started.set()
            assert await asyncio.to_thread(async_release.wait, 10)
        return ok_reply()

    install_transport(upstream)
    t1, t2, t3 = enqueue('1'), enqueue('2'), enqueue('3')

    # Sync idle: async tasks run back-to-back and complete.
    with ThreadPoolExecutor(max_workers=3) as pool:
        async_release.set()
        assert pool.submit(Worker(service).run_once).result()
        assert service.get(service.auth.authenticate('gpustack_registered_a'), t1)['state'] == 'SUCCEEDED'
        assert pool.submit(Worker(service).run_once).result()
        assert service.get(service.auth.authenticate('gpustack_registered_a'), t2)['state'] == 'SUCCEEDED'

    # Single-slot contention: t3 holds the slot, t4 is queued, sync arrives and waits.
    calls.clear()
    async_started.clear()
    async_release.clear()
    t4 = enqueue('4')
    with ThreadPoolExecutor(max_workers=3) as pool:
        try:
            f_async = pool.submit(Worker(service).run_once)
            assert async_started.wait(5)

            f_sync = pool.submit(sync_call)
            wait_for(lambda: waiter_count(service) == 1)
            assert service.claim() is None
        finally:
            async_release.set()

        # Once t3 completes, the slot is free; before sync wakes up, claim() yields the free slot with SYNC_PRIORITY.
        assert f_async.result()
        assert service.claim() is None
        gates = [json.loads(r.getMessage().removeprefix('capacity_admission '))
                 for r in caplog.records if r.getMessage().startswith('capacity_admission ')]
        assert any(e['gate'] == 'async_claim' and e['decision'] == 'SYNC_PRIORITY'
                   and e['pool_sync_waiting'] == 1 and e['task_id'] == t4 for e in gates)

        assert f_sync.result().status_code == 200
        assert waiter_count(service) == 0

        # After sync finishes, queued t4 runs and succeeds.
        assert Worker(service).run_once()
        assert service.get(service.auth.authenticate('gpustack_registered_a'), t4)['state'] == 'SUCCEEDED'
        assert service.get(service.auth.authenticate('gpustack_registered_a'), t3)['state'] == 'SUCCEEDED'


def test_single_slot_preparing_async_task_defers_for_waiting_sync(env, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='uvicorn.error.capacity_admission')
    _, service, _, _, _, install_transport, enqueue, sync_call = setup_single_slot_env(env, tmp_path, monkeypatch)

    async def upstream(request):
        return ok_reply()

    install_transport(upstream)
    task_id = enqueue('prep')
    claimed = service.claim()
    assert claimed['id'] == task_id

    # Preparing task hasn't entered begin_backend; sync takes the slot and succeeds immediately.
    resp = sync_call('sync-over-prep')
    assert resp.status_code == 200
    assert waiter_count(service) == 0

    # Preparing task attempting begin_backend with a live waiter defers with SYNC_PRIORITY.
    with service.db.transaction() as c:
        c.execute("""INSERT INTO sync_waiters(id, pool, model, project, lease_until)
            VALUES('00000000-0000-0000-0000-000000000099', 'pp', 'pp', 'a',
                   clock_timestamp() + interval '2 seconds')""")
    with pytest.raises(ServiceError, match='deferred'):
        service.begin_backend(claimed)
    with service.db.transaction() as c:
        attempt = c.execute('SELECT state, error_code FROM task_attempts WHERE token=%s',
                            (claimed['token'],)).fetchone()
        assert attempt == {'state': 'DEFERRED', 'error_code': 'SYNC_PRIORITY'}
        assert not c.execute('SELECT 1 FROM backend_activity WHERE token=%s', (claimed['token'],)).fetchone()


def test_single_slot_sync_wait_timeout_returns_retryable_429_and_cleans_waiter(env, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='uvicorn.error.capacity_admission')
    _, service, _, _, _, install_transport, enqueue, sync_call = setup_single_slot_env(
        env, tmp_path, monkeypatch, wait_seconds=0.3)
    async_started, async_release = Event(), Event()

    async def upstream(request):
        async_started.set()
        assert await asyncio.to_thread(async_release.wait, 10)
        return ok_reply()

    install_transport(upstream)
    task_id = enqueue('slow')
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_async = pool.submit(Worker(service).run_once)
        assert async_started.wait(5)
        started = time.monotonic()
        resp = sync_call('sync-timeout')
        elapsed = time.monotonic() - started
        assert resp.status_code == 429
        body = resp.json()['error']
        assert body['code'] == 'SYNC_CAPACITY' and body['retryable'] is True
        assert elapsed >= 0.25
        assert waiter_count(service) == 0
        async_release.set()
        assert f_async.result()
    assert service.get(service.auth.authenticate('gpustack_registered_a'), task_id)['state'] == 'SUCCEEDED'
    gates = [json.loads(r.getMessage().removeprefix('capacity_admission '))
             for r in caplog.records if r.getMessage().startswith('capacity_admission ')]
    assert any(e['gate'] == 'sync' and e['decision'] == 'SYNC_CAPACITY'
               and e['request_id'] == resp.headers['X-Request-ID'] for e in gates)


def test_single_slot_crashed_waiter_lease_expires_and_unblocks_async(env, tmp_path, monkeypatch):
    _, service, _, _, _, install_transport, enqueue, _ = setup_single_slot_env(env, tmp_path, monkeypatch)

    async def upstream(request):
        return ok_reply()

    install_transport(upstream)
    task_id = enqueue('lease')
    with service.db.transaction() as c:
        c.execute("""INSERT INTO sync_waiters(id, pool, model, project, lease_until)
            VALUES('00000000-0000-0000-0000-0000000000aa', 'pp', 'pp', 'a',
                   clock_timestamp() + interval '0.2 seconds')""")
    assert service.claim() is None
    time.sleep(0.25)
    assert Worker(service).run_once()
    assert service.get(service.auth.authenticate('gpustack_registered_a'), task_id)['state'] == 'SUCCEEDED'
    with service.db.transaction() as c:
        assert c.execute('SELECT count(*) AS n FROM sync_waiters').fetchone()['n'] == 0


def test_single_slot_sync_waiters_are_admitted_in_fifo_order(env, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='uvicorn.error.capacity_admission')
    _, service, _, _, _, install_transport, enqueue, sync_call = setup_single_slot_env(
        env, tmp_path, monkeypatch, wait_seconds=3.0)
    async_started, async_release = Event(), Event()
    sync_started = [Event(), Event()]
    sync_release = [Event(), Event()]
    sync_order = []

    async def upstream(request):
        if not async_started.is_set():
            async_started.set()
            assert await asyncio.to_thread(async_release.wait, 10)
            return ok_reply()
        idx = len(sync_order)
        sync_order.append(idx)
        sync_started[idx].set()
        assert await asyncio.to_thread(sync_release[idx].wait, 10)
        return ok_reply()

    install_transport(upstream)
    enqueue('fifo-hold')
    enqueue('fifo-queued')

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_async = pool.submit(Worker(service).run_once)
        assert async_started.wait(5)

        f_s1 = pool.submit(sync_call, 'sync-fifo-1')
        wait_for(lambda: waiter_count(service) == 1)
        f_s2 = pool.submit(sync_call, 'sync-fifo-2')
        wait_for(lambda: waiter_count(service) == 2)

        async_release.set()
        assert f_async.result()
        assert sync_started[0].wait(5)
        # S2 is still waiting and blocks queued async.
        assert service.claim() is None
        sync_release[0].set()
        r_s1 = f_s1.result()
        assert r_s1.status_code == 200

        assert sync_started[1].wait(5)
        sync_release[1].set()
        r_s2 = f_s2.result()
        assert r_s2.status_code == 200
        assert waiter_count(service) == 0

    gates = [json.loads(r.getMessage().removeprefix('capacity_admission '))
             for r in caplog.records if r.getMessage().startswith('capacity_admission ')]
    authorized_ids = [e['request_id'] for e in gates if e['gate'] == 'sync' and e['decision'] == 'authorized']
    assert authorized_ids == [r_s1.headers['X-Request-ID'], r_s2.headers['X-Request-ID']]


def test_single_slot_transitions_while_waiting_one_to_two_zero_and_pause(env, tmp_path, monkeypatch):
    _, service, _, _, set_replicas, install_transport, enqueue, sync_call = setup_single_slot_env(
        env, tmp_path, monkeypatch, wait_seconds=3.0)
    hold_started, hold_release = Event(), Event()

    async def upstream(request):
        if not hold_started.is_set():
            hold_started.set()
            assert await asyncio.to_thread(hold_release.wait, 10)
        return ok_reply()

    install_transport(upstream)
    enqueue('scale-hold')

    # 1 -> 2 while waiting: waiting sync admits into the second slot immediately;
    # when 2 slots are full, new sync gets immediate 429 without waiting.
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_async = pool.submit(Worker(service).run_once)
        assert hold_started.wait(5)
        f_sync = pool.submit(sync_call, 'sync-scale-up')
        wait_for(lambda: waiter_count(service) == 1)
        set_replicas(2)
        assert f_sync.result().status_code == 200
        assert waiter_count(service) == 0
        hold_release.set()
        assert f_async.result()

    # Now at 2 replicas: occupy both slots with sync ingress holds, verify 3rd sync returns 429 fast (no wait).
    ingress = SyncIngress(service)
    holds = [ingress.begin(service.auth.authenticate('gpustack_registered_a'), 'pp', 30) for _ in range(2)]
    try:
        t0 = time.monotonic()
        r_full = sync_call('sync-two-slot-full')
        assert r_full.status_code == 429 and (time.monotonic() - t0) < 0.5
    finally:
        for tok in holds:
            ingress.finish(tok, True)

    # 1 -> 0 while waiting: returns 503 CAPACITY_UNAVAILABLE promptly and cleans up waiter.
    set_replicas(1)
    hold_started.clear()
    hold_release.clear()
    enqueue('zero-hold')
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_async = pool.submit(Worker(service).run_once)
        assert hold_started.wait(5)
        f_sync = pool.submit(sync_call, 'sync-zero')
        wait_for(lambda: waiter_count(service) == 1)
        set_replicas(0)
        r_zero = f_sync.result()
        assert r_zero.status_code == 503
        assert r_zero.json()['error']['code'] == 'CAPACITY_UNAVAILABLE'
        assert waiter_count(service) == 0
        hold_release.set()
        assert f_async.result()

    # Maintenance pause while waiting: returns 503 MAINTENANCE_PAUSED promptly and cleans up waiter.
    set_replicas(1)
    hold_started.clear()
    hold_release.clear()
    enqueue('pause-hold')
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_async = pool.submit(Worker(service).run_once)
        assert hold_started.wait(5)
        f_sync = pool.submit(sync_call, 'sync-pause')
        wait_for(lambda: waiter_count(service) == 1)
        service.pause(True, 'test_pause')
        r_pause = f_sync.result()
        assert r_pause.status_code == 503
        assert r_pause.json()['error']['code'] == 'MAINTENANCE_PAUSED'
        assert waiter_count(service) == 0
        hold_release.set()
        assert f_async.result()


def test_single_slot_status_reports_sync_priority_and_waiting_counts(env, tmp_path, monkeypatch):
    _, service, _, _, _, install_transport, enqueue, sync_call = setup_single_slot_env(
        env, tmp_path, monkeypatch, wait_seconds=3.0)
    hold_started, hold_release = Event(), Event()

    async def upstream(request):
        if not hold_started.is_set():
            hold_started.set()
            assert await asyncio.to_thread(hold_release.wait, 10)
        return ok_reply()

    install_transport(upstream)
    initial = status(service.db)
    assert initial['pools']['pp']['sync_priority'] is True
    assert initial['pools']['pp']['sync_waiting'] == 0

    enqueue('obs-hold')
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            f_async = pool.submit(Worker(service).run_once)
            assert hold_started.wait(5)
            f_sync = pool.submit(sync_call)
            wait_for(lambda: waiter_count(service) == 1)

            during = status(service.db)
            assert during['pools']['pp']['sync_priority'] is True
            assert during['pools']['pp']['sync_waiting'] == 1
        finally:
            hold_release.set()

        assert f_async.result()
        assert f_sync.result().status_code == 200

    after = status(service.db)
    assert after['pools']['pp']['sync_priority'] is True
    assert after['pools']['pp']['sync_waiting'] == 0

    with service.db.transaction() as c:
        c.execute("UPDATE capacity_snapshot SET observed_at=now()-interval '40 seconds', expires_at=now()-interval '10 seconds'")
    expired = status(service.db)
    assert expired['state'] == 'expired'
    assert expired['pools']['pp']['sync_priority'] is False
    assert expired['pools']['pp']['sync_waiting'] == 0
