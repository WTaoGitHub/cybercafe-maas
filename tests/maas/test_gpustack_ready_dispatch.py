"""GPUStack model counts through the observer, PostgreSQL and both inference ingress paths.

Point MAAS_TEST_DATABASE_URL at a disposable database ending in _test (the fixture
rebuilds its schemas), then run python -m pytest tests/maas/test_gpustack_ready_dispatch.py.
"""
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Condition, Event
from unittest.mock import Mock

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from pydantic import ValidationError

from maas_platform.capacity import Policy, bind_capacity_catalog, policy_hash, ready_replica_budget
from maas_platform.capacity_admission import Admission, configuration, read_budget_snapshot
from maas_platform.capacity_observe import event_identity, publish, sample, status
from maas_platform.errors import ServiceError
from maas_platform.maintenance import Maintenance
from maas_platform.sync_ingress import SyncIngress
from maas_platform.worker import Worker
from test_integration import env, headers, submit


@pytest.mark.parametrize('configured_slots, slots', [(None, 1), (1, 1), (2, 2)])
def test_ready_count_uses_bound_deployment_and_counts_aliases_once(configured_slots, slots):
    pool = dict(cluster_id=1, owner_principal_id=7, model_id=9, routes={'A': 8, 'alias': 8},
                queue_limit=25, hard_limit=1, slots_per_replica=3)
    if configured_slots is not None:
        pool['ready_slots_per_replica'] = configured_slots
    policy = Policy(sync_percent=25, pools={'shared': pool})
    model = dict(cluster_id=1, owner_principal_id=7, replicas=99, ready_replicas=4)
    budget = ready_replica_budget(policy, {9: model})
    assert budget['global']['total'] == 4 * slots
    assert budget['pools']['shared']['raw_total'] == 4 * slots
    assert budget['pools']['shared']['ready_slots_per_replica'] == slots
    assert budget['pools']['shared']['aliases'] == ['A', 'alias']
    for count in (0, 1, 2, 1, 0):
        assert ready_replica_budget(policy, {9: {**model, 'ready_replicas': count}})['global']['total'] == count * slots
    for invalid in ({'owner_principal_id': 8}, {'cluster_id': 2}, {'ready_replicas': None},
                    {'ready_replicas': -1}, {'ready_replicas': True}):
        assert ready_replica_budget(policy, {9: {**model, **invalid}})['global']['total'] == 0
    assert ready_replica_budget(policy, {})['global']['total'] == 0


@pytest.mark.parametrize('slots', [0, -1, True, '2', 1.5])
def test_ready_slots_must_be_a_positive_integer(slots):
    pool = dict(cluster_id=1, owner_principal_id=7, model_id=9, routes={'A': 8},
                queue_limit=25, ready_slots_per_replica=slots)
    with pytest.raises(ValidationError, match='ready_slots_per_replica'):
        Policy(pools={'shared': pool})


def test_default_ready_slots_preserve_existing_revision():
    pool = dict(cluster_id=1, owner_principal_id=7, model_id=9, routes={'A': 8}, queue_limit=25, sync_percent=0)
    names, source = {8: 'test-agent-upstream'}, 'http://mock/v2/'
    previous = {'replica_source': 'gpustack_ready', 'sync_reservation': 'per_pool_capped_single_slot_priority',
                'pools': {'shared': pool}}
    expected = sha256(json.dumps([previous, names, source], sort_keys=True).encode()).hexdigest()
    assert policy_hash(Policy(pools={'shared': pool}), names, source) == expected
    assert policy_hash(Policy(pools={'shared': dict(pool, ready_slots_per_replica=1)}), names, source) == expected
    assert policy_hash(Policy(pools={'shared': dict(pool, ready_slots_per_replica=2)}), names, source) != expected


def mixed_ready_policy(pp_percent):
    drivers = {'pp': 'gpustack.ocr', 'ovis': 'gpustack.ovisocr3', 'unlimited': 'gpustack.document_ocr'}
    pools, catalog = {}, {}
    for ident, (name, driver) in enumerate(drivers.items(), 1):
        pools[name] = dict(cluster_id=1, owner_principal_id=7, model_id=ident, routes={name: ident}, queue_limit=25)
        percent = pp_percent if name == 'pp' else 25
        if percent is not None:
            pools[name]['sync_percent'] = percent
        catalog[name] = dict(driver=driver, upstream_model=f'route-{name}')
    pools['pp']['routes']['pp-alias'] = 1
    catalog['pp-alias'] = catalog['pp']
    return bind_capacity_catalog(Policy(sync_percent=25, pools=pools), catalog)[0]


def mixed_ready_models(counts):
    return {ident: dict(cluster_id=1, owner_principal_id=7, ready_replicas=count)
            for ident, count in enumerate(counts, 1)}


@pytest.mark.parametrize('counts,pp_percent,reserve', [
    ((5, 2, 1), None, 0), ((5, 2, 1), 100, 1), ((5, 20, 10), 20, 1),
    ((12, 2, 1), 25, 3), ((12, 2, 1), 10, 2), ((12, 2, 1), 0, 0),
    ((0, 2, 1), 25, 0), ((1, 2, 1), 25, 0), ((4, 2, 1), 25, 1), ((6, 2, 1), 25, 2),
])
def test_ready_reservation_caps_and_rounds_up_only_for_dual_mode_pool(counts, pp_percent, reserve):
    budget = ready_replica_budget(mixed_ready_policy(pp_percent), mixed_ready_models(counts))
    expected = {
        'pp': (counts[0], reserve, counts[0] - reserve),
        'ovis': (counts[1], 0, counts[1]),
        'unlimited': (counts[2], 0, counts[2]),
    }
    assert {name: (pool['total'], pool['sync_reserved'], pool['async_limit'])
            for name, pool in budget['pools'].items()} == expected
    pp_priority = counts[0] == 1 and bool(pp_percent)
    assert {name: pool['sync_priority'] for name, pool in budget['pools'].items()} == {
        'pp': pp_priority, 'ovis': False, 'unlimited': False,
    }
    assert budget['global'] == {'total': sum(counts), 'sync_reserved': reserve, 'async_limit': sum(counts) - reserve}


@pytest.mark.parametrize('caps,expected,pp_priority', [
    ({'pp': 4}, (7, 1, 6), False), ({'pp': 0}, (3, 0, 3), False),
    ({'pp': 1, '': 2}, (2, 0, 2), True), ({'': 0}, (0, 0, 0), False),
])
def test_ready_operator_limits_recalculate_reservation(caps, expected, pp_priority):
    policy = mixed_ready_policy(25)
    budget = ready_replica_budget(policy, mixed_ready_models((5, 2, 1)))
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = dict(generation=1, budget=budget, dispatch_limits=caps)
    effective, _ = read_budget_snapshot(connection, 'test-agent-revision', policy=policy)
    assert effective['global'] == dict(zip(('total', 'sync_reserved', 'async_limit'), expected))
    assert effective['pools']['pp']['sync_priority'] is pp_priority
    assert effective['pools']['pp']['raw_total'] == 5
    assert effective['pools']['pp']['ready_slots_per_replica'] == 1


def test_single_slot_waiter_blocks_only_matching_single_slot_pool(env, tmp_path):
    _, service, settings, auth, _ = env
    project = 'test_agent_ready_waiter'
    pools = {
        'single': dict(cluster_id=1, owner_principal_id=7, model_id=1, routes={'pp': 1}, queue_limit=10, sync_percent=20),
        'multi': dict(cluster_id=1, owner_principal_id=7, model_id=2, routes={'pp2': 2}, queue_limit=10, sync_percent=20),
    }
    catalog = {
        'pp': dict(driver='gpustack.ocr', revision='1', upstream_model='route-single', max_runtime_s=30),
        'pp2': dict(driver='gpustack.ocr', revision='1', upstream_model='route-multi', max_runtime_s=30),
    }
    settings.catalog_file.write_text(json.dumps(catalog))
    settings.capacity_policy_file = tmp_path / 'waiter_policy.json'
    settings.capacity_policy_file.write_text(json.dumps(dict(replica_source='gpustack_ready', pools=pools)))
    settings.capacity_policy_file.chmod(0o600)
    policy, _, revision = configuration(settings)
    budget = ready_replica_budget(policy, {
        1: dict(cluster_id=1, owner_principal_id=7, ready_replicas=1),
        2: dict(cluster_id=1, owner_principal_id=7, ready_replicas=2),
    })

    async def publish_budget():
        async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as db:
            observed = (await (await db.execute('SELECT clock_timestamp()')).fetchone())[0]
            assert await publish(db, revision, observed, budget)

    asyncio.run(publish_budget())
    with service.db.transaction() as c:
        admission = Admission(c, settings, revision, include_preparing=True)
        assert admission.allows('pp', project, asynchronous=True)
        assert admission.allows('pp2', project, asynchronous=True)

        # Live waiter blocks single-slot pool async with SYNC_PRIORITY, ignores expired lease, leaves multi-slot untouched.
        c.execute("""INSERT INTO sync_waiters(id, pool, model, project, lease_until) VALUES
            ('00000000-0000-0000-0000-000000000001', 'single', 'pp', %s, clock_timestamp() + interval '2 seconds'),
            ('00000000-0000-0000-0000-000000000002', 'multi', 'pp2', %s, clock_timestamp() + interval '2 seconds')""",
                  (project, project))
        blocked = Admission(c, settings, revision, include_preparing=True)
        assert not blocked.allows('pp', project, asynchronous=True)
        assert blocked.async_denial('pp', project) == 'SYNC_PRIORITY'
        assert blocked.allows('pp', project, asynchronous=False)
        assert blocked.allows('pp2', project, asynchronous=True)

        c.execute("""UPDATE sync_waiters SET lease_until = clock_timestamp() - interval '1 second'
                     WHERE id = '00000000-0000-0000-0000-000000000001'""")
        unblocked = Admission(c, settings, revision, include_preparing=True)
        assert unblocked.allows('pp', project, asynchronous=True)
        assert unblocked.async_denial('pp', project) == 'CAPACITY_REDUCED'

        service.expire_sync(c)
        remaining = c.execute('SELECT id::text FROM sync_waiters').fetchall()
        assert remaining == [{'id': '00000000-0000-0000-0000-000000000002'}]


def test_ready_observer_refreshes_on_model_event_without_quarantine_delay(env):
    _, service, settings, _, _ = env
    pool = dict(cluster_id=1, owner_principal_id=7, model_id=9, routes={'pp': 8}, queue_limit=10)
    policy = Policy(sync_percent=25, pools={'pp': pool})
    settings.catalog_file.write_text(json.dumps({
        'pp': dict(driver='gpustack.ocr', revision='1', upstream_model='maas-ocr', max_runtime_s=25)
    }))
    model = dict(id=9, cluster_id=1, owner_principal_id=7, replicas=1, ready_replicas=0)
    observed = []

    def listing(request):
        assert request.url.path == '/v2/models'
        return httpx.Response(200, json={'items': [model], 'pagination': {'totalPage': 1, 'total': 1}})

    async def observe():
        stop, changed, quarantine = Event(), asyncio.Event(), asyncio.Event()
        # Ready mode has no quarantine listener. Neither polling nor event
        # coalescing should wait on a signal that cannot arrive.
        quarantine.wait = Mock(side_effect=AssertionError('unexpected quarantine wait'))
        loop = asyncio.get_running_loop()

        def report():
            observed.append(status(service.db)['pools']['pp']['total'])
            if len(observed) == 1:
                model['ready_replicas'] = 1
                loop.call_soon_threadsafe(changed.set)
            else:
                stop.set()

        async with httpx.AsyncClient(base_url='http://gpustack.test/v2/', transport=httpx.MockTransport(listing)) as api:
            async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True, row_factory=dict_row) as db:
                await sample(api, db, settings.catalog_file, str(api.base_url), policy, changed,
                             stop, report, None, quarantine, None)

    asyncio.run(asyncio.wait_for(observe(), timeout=5))
    assert observed == [0, 1]


def test_model_events_distinguish_starting_from_explicitly_stopped():
    stopped = dict(ready_replicas=0, replicas=0)
    assert event_identity('models', stopped) != event_identity('models', dict(stopped, replicas=1))
    assert event_identity('models', stopped) == event_identity('models', dict(stopped, updated_at='later'))


def test_historical_unknown_seven_upstream_calls_then_zero(env, tmp_path, monkeypatch):
    client, service, settings, _, _ = env
    project = 'test_agent_ready'
    counts = {'A': 4, 'B': 1, 'C': 1}
    pools, catalog, models = {}, {}, {}
    for ident, (name, count) in enumerate(counts.items(), 1):
        pools[name] = dict(cluster_id=1, owner_principal_id=7, model_id=ident,
                           routes={name: ident}, queue_limit=25)
        catalog[name] = dict(driver='gpustack.ocr', revision='test_agent_ready',
                             upstream_model='route-'+name, max_runtime_s=30)
        models[ident] = dict(id=ident, cluster_id=1, owner_principal_id=7, replicas=99, ready_replicas=count)
    pools['B']['ready_slots_per_replica'] = 2
    settings.catalog_file.write_text(json.dumps(catalog))
    settings.capacity_policy_file = tmp_path / 'test_agent_policy.json'
    settings.capacity_policy_file.write_text(json.dumps(dict(sync_percent=25, pools=pools)))
    settings.capacity_policy_file.chmod(0o600)
    binding = json.loads(settings.bindings_file.read_text())
    binding['credentials'][0].update(project=project, models=list(counts))
    settings.bindings_file.write_text(json.dumps(binding))
    policy, _, revision = configuration(settings)
    actual_client = httpx.AsyncClient

    def listing(request):
        assert request.url.path == '/v2/models'
        return httpx.Response(200, json={'items': list(models.values()), 'pagination': {'totalPage': 1, 'total': 3}})

    async def observe():
        stop = Event()
        async with actual_client(base_url='http://gpustack.test/v2/', transport=httpx.MockTransport(listing)) as api:
            async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True, row_factory=dict_row) as db:
                await sample(api, db, settings.catalog_file, settings.gpustack_url.rstrip('/')+'/v2/',
                             policy, asyncio.Event(), stop, stop.set, None, asyncio.Event(), None)
        return status(service.db)

    with service.db.transaction() as db:
        # Historic attempt from before routing metadata existed, in the same project and model.
        db.execute("""INSERT INTO sync_activity(token,project,model,state,deadline) VALUES
                    ('test_agent_old',%s,'A','UNKNOWN',now()-interval '1 day')""", (project,))
    positive = asyncio.run(observe())
    assert positive['global'] == {'total': 7, 'sync_reserved': 0, 'async_limit': 7}
    assert {k: p['total'] for k, p in positive['pools'].items()} == {'A': 4, 'B': 2, 'C': 1}
    assert positive['pools']['B']['ready_replicas'] == 1 and positive['pools']['B']['raw_total'] == 2
    assert positive['unknown_capacity']['record_only'] == positive['unknown_capacity']['reconciliation_only'] == 1
    service.pause(True)
    assert service.set_capacity_mode(True) == 'enforce'
    probes = []
    assert not Maintenance(service).resume(lambda: probes.append('ready'))['paused']
    assert probes == ['ready']
    sent, changed, release = Counter(), Condition(), Event()

    async def upstream(request):
        assert request.url.path == "/v1/chat/completions"
        assert "X-MaaS-Execution-Attempt" not in request.headers
        with changed:
            sent[json.loads(request.content)['model']] += 1
            changed.notify_all()
        assert await asyncio.to_thread(release.wait, 20)
        output = {'lines': [], 'text': 'ok', 'elapsed_ms': 1, 'node': 'test_agent_backend'}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(output)}}]})

    def transport(**kw):
        return actual_client(transport=httpx.MockTransport(upstream), **kw)

    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient', transport)
    monkeypatch.setattr('maas_platform.sync_ingress.local_slots', lambda *_: (16, 'available_memory'))
    client.app.state.sync_ingress = SyncIngress(service, transport)
    def sync(name):
        return client.post('/gpustack/v1/chat/completions', headers=headers(), json={'model': name, 'messages': []})

    image = client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'image/png'},
                        content=b'\x89PNG\r\n\x1a\nfixture').json()['id']
    def enqueue(name, key):
        r = submit(client, 'test_agent_'+key, model=name, max_attempts=1, input={'image': {'artifact_id': image}})
        assert r.status_code == 202
        return r.json()['id']

    tasks = [enqueue(name, str(i)) for i, name in enumerate('AAAB')]
    with ThreadPoolExecutor(max_workers=7) as threads:
        jobs = [threads.submit(Worker(service).run_once) for _ in tasks]
        try:
            with changed:
                assert changed.wait_for(lambda: sum(sent.values()) == 4, timeout=12)
            requests = [threads.submit(sync, 'A')]
            with changed:
                assert changed.wait_for(lambda: sum(sent.values()) == 5, timeout=10)
            assert sync('A').status_code == 429  # A is full even though the global budget has room.
            requests.extend(threads.submit(sync, name) for name in ('B', 'C'))
            with changed:
                assert changed.wait_for(lambda: sum(sent.values()) == 7, timeout=10)
            assert sent == {'route-A': 4, 'route-B': 2, 'route-C': 1}
            queued = enqueue('B', 'queued')
            assert service.claim() is None
            rejection = sync('A')
            assert rejection.status_code == 429 and rejection.json()['error']['code'] == 'SYNC_CAPACITY'
            with service.db.transaction() as db:
                admission = Admission(db, settings, revision, include_preparing=True)
                assert admission.project_limit == admission.project[project] == admission.total == 7
            for model in models.values():
                model['ready_replicas'] = 0
            zero = asyncio.run(observe())
            assert zero['global'] == {'total': 0, 'sync_reserved': 0, 'async_limit': 0}
            assert all(p['total'] == 0 for p in zero['pools'].values())
            assert sync('B').status_code == 503 and service.claim() is None
        finally:
            release.set()
        assert all(job.result() for job in jobs)
        assert all(request.result().status_code == 200 for request in requests)
    with service.db.transaction() as db:
        admission = Admission(db, settings, revision, include_preparing=True)
        assert admission.project_limit == admission.total == 0
        assert db.execute("SELECT state FROM sync_activity WHERE token='test_agent_old'").fetchone()['state'] == 'UNKNOWN'
    assert sync('C').status_code == 503 and service.claim() is None
    assert client.get('/maas/v1/tasks/'+queued, headers=headers()).json()['attempts'] == 0
    assert sum(sent.values()) == 7
    service.pause(True)
    assert not Maintenance(service).resume(lambda: probes.append('zero'))['paused']
    assert probes == ['ready']
    for model, count in zip(models.values(), counts.values()):
        model['ready_replicas'] = count
    assert asyncio.run(observe())['global']['total'] == 7
    claimed = service.claim()
    assert claimed['id'] == queued
    for model in models.values():
        model['ready_replicas'] = 0
    asyncio.run(observe())
    with pytest.raises(ServiceError, match='deferred'):
        service.begin_backend(claimed)
    row = client.get('/maas/v1/tasks/'+queued, headers=headers()).json()
    assert row['status'] == 'QUEUED' and row['attempts'] == 1
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM task_attempts WHERE token=%s', (claimed['token'],)).fetchone()['state'] == 'DEFERRED'
        assert not db.execute('SELECT 1 FROM backend_activity WHERE token=%s', (claimed['token'],)).fetchone()
    assert sum(sent.values()) == 7
