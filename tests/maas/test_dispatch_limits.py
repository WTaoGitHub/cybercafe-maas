"""Run python -m pytest tests/maas/test_dispatch_limits.py with a disposable MAAS_TEST_DATABASE_URL."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from maas_platform.api import create_app
from maas_platform.capacity import ready_replica_budget
from maas_platform.capacity_admission import Admission, configuration
from maas_platform.capacity_observe import publish
from maas_platform.errors import ServiceError
from maas_platform.maintenance import Maintenance
from maas_platform.metering import receipt
from maas_platform.model_ids import PUBLIC_MODEL_IDS
from maas_platform.responses_connector import TEXT_MODEL, VISION_CHAT_MODEL
from maas_platform.sync_ingress import SyncIngress
from test_chat_integration import chat_env
from test_integration import env, headers, submit
from test_responses_integration import models


def operator_credentials(tmp_path, monkeypatch):
    key = tmp_path / 'test_agent_operator'
    key.write_text('test_agent_operator_' + 'x' * 32)
    key.chmod(0o600)
    monkeypatch.setenv('MAAS_DISPATCH_LIMIT_KEY_FILE', str(key))
    return {'Authorization': 'Bearer ' + key.read_text()}


def test_model_totals_use_external_ids_but_pool_controls_use_pool_keys(models, tmp_path, monkeypatch):
    client, service = models
    url = '/maas/ops/dispatch-limits'
    operator = operator_credentials(tmp_path, monkeypatch)
    who = service.auth.authenticate('gpustack_registered_a')
    ingress = client.app.state.sync_ingress
    names = (TEXT_MODEL, VISION_CHAT_MODEL)
    tokens = [ingress.begin(who, name, 30) for name in names]
    try:
        with TestClient(create_app(service.settings, service.auth)) as ops:
            state = ops.get(url, headers=operator).json()
            update = ops.post(url, headers=operator, json={'pool': TEXT_MODEL, 'limit': 1}).json()
            for data in (state, update):
                assert data['in_flight'] == 2
                assert data['in_flight_by_model'] == {PUBLIC_MODEL_IDS[name]: 1 for name in names}
                for name in names:
                    assert data['pools'][name]['in_flight'] == 1
                    assert PUBLIC_MODEL_IDS[name] not in data['pools']
            assert update['pools'][TEXT_MODEL]['operator_limit'] == 1
    finally:
        for token in tokens:
            ingress.finish(token, True)


def test_operator_drains_native_dispatch_and_retry(env, tmp_path, monkeypatch):
    client, service, settings, auth, _ = env
    url = '/maas/ops/dispatch-limits'
    assert client.get(url).status_code == 404
    operator = operator_credentials(tmp_path, monkeypatch)
    routes = {'mock.echo': 1, 'mock.alias': 1}
    catalog = {name: dict(driver='mock', revision='1', max_runtime_s=30,
                          upstream_model='test_agent_model') for name in routes}
    catalog['mock.other'] = {**catalog['mock.echo'], 'upstream_model': 'test_agent_other'}
    settings.catalog_file.write_text(json.dumps(catalog))
    settings.capacity_policy_file = tmp_path / 'test_agent_policy'
    raw_policy = {'sync_percent': 25, 'pools': {
        'shared': dict(cluster_id=1, owner_principal_id=1, model_id=1, routes=routes, queue_limit=20),
        'other': dict(cluster_id=1, owner_principal_id=1, model_id=2, routes={'mock.other': 2}, queue_limit=20)}}
    settings.capacity_policy_file.write_text(json.dumps(raw_policy))
    settings.capacity_policy_file.chmod(0o600)
    _, _, revision = configuration(settings)

    def observe(count, other=0, *, legacy=False):
        policy, _, observed_revision = configuration(settings)

        async def write():
            async with await psycopg.AsyncConnection.connect(settings.database_url) as db:
                observed, = await (await db.execute('SELECT clock_timestamp()')).fetchone()
                budget = ready_replica_budget(policy, {
                    i: dict(cluster_id=1, owner_principal_id=1, ready_replicas=n)
                    for i, n in enumerate((count, other), 1)})
                if legacy:
                    for pool in budget['pools'].values():
                        del pool['ready_slots_per_replica'], pool['raw_total']
                assert await publish(db, observed_revision, observed, budget)
        asyncio.run(write())

    def set_limit(**change):
        response = ops.post(url, headers=operator, json=change)
        assert response.status_code == 200, response.text
        return response.json()

    who = auth.authenticate('gpustack_registered_a')
    ingress = SyncIngress(service)
    with TestClient(create_app(settings, auth)) as ops:
        assert ops.post(url, headers=headers(), json={'limit': 0}).status_code == 401
        assert ops.post(url, headers=operator, json={'limit': 1}).status_code == 409
        for invalid in ({}, {'limit': -1}, {'limit': True}, {'limit': 1, 'model': 'mock.echo'}):
            assert ops.post(url, headers=operator, json=invalid).status_code == 422
        observe(8, legacy=True)
        service.pause(True)
        service.set_capacity_mode(True)
        service.pause(False)
        old = set_limit(pool='shared', limit=4)['pools']['shared']
        assert old == dict(operator_limit=4, ready_replicas=8, ready_slots_per_replica=None,
                           raw_total=None, effective_limit=4, in_flight=0)
        raw_policy['pools']['shared']['ready_slots_per_replica'] = 1
        settings.capacity_policy_file.write_text(json.dumps(raw_policy))
        assert ops.get(url, headers=operator).json()['ready_policy_active']
        assert ops.post(url, headers=operator, json={'pool': 'typo', 'limit': 0}).status_code == 404
        for name in ('active', 'preparing'):
            assert submit(client, 'test_agent_' + name, max_attempts=2).status_code == 202
        active, preparing = service.claim(), service.claim()
        service.begin_backend(active)
        sync = ingress.begin(who, 'mock.alias', 30)
        with ThreadPoolExecutor(2) as writers:
            changes = [writers.submit(set_limit, limit=4), writers.submit(set_limit, pool='shared', limit=1)]
            for change in changes:
                change.result()
        observe(100)
        state = ops.get(url, headers=operator).json()
        assert state['operator_limit'] == 4 and state['effective_limit'] == 1 and state['in_flight'] == 2
        assert state['pools']['shared'] == dict(operator_limit=1, ready_replicas=100, ready_slots_per_replica=1,
                                               raw_total=100, effective_limit=1, in_flight=2)
        with pytest.raises(ServiceError, match='capacity reached'):
            ingress.begin(who, 'mock.echo', 30)
        observe(100, other=10)
        healthy = [ingress.begin(who, 'mock.other', 30) for _ in range(2)]
        with pytest.raises(ServiceError, match='capacity reached'):
            ingress.begin(who, 'mock.other', 30)
        for token in healthy:
            ingress.finish(token, True, successful=True,
                           metering=receipt('sync', token, 'mock.other', '1', tokens_only=True))
        with pytest.raises(ServiceError, match='deferred'):
            service.begin_backend(preparing)
        with service.db.transaction() as c:
            c.execute("UPDATE tasks SET next_run=now() WHERE id=%s", (preparing['id'],))
        assert service.claim() is None
        assert set_limit(limit=0)['in_flight'] == 2
        ingress.finish(sync, True, successful=True,
                       metering=receipt('sync', sync, 'mock.alias', '1', tokens_only=True))
        assert service.finish(active, error=ServiceError('TRANSPORT_LOST', 'test_agent_disconnect'))
        assert service.claim() is None
        with TestClient(create_app(settings, auth)) as restarted:
            state = restarted.get(url, headers=operator).json()
            assert state['in_flight'] == state['effective_limit'] == state['operator_limit'] == 0
        with service.db.transaction() as c:
            assert c.execute('SELECT state FROM backend_activity WHERE token=%s', (active['token'],)).fetchone()['state'] == 'UNKNOWN'
            assert c.execute('SELECT state FROM tasks WHERE id=%s', (active['id'],)).fetchone()['state'] == 'RETRY_WAIT'
            assert c.execute('SELECT state FROM task_attempts WHERE token=%s', (preparing['token'],)).fetchone()['state'] == 'DEFERRED'
            c.execute("UPDATE capacity_snapshot SET observed_at=now()-interval '2 minutes', expires_at=now()-interval '1 minute'")
        expired = set_limit(limit=None)
        assert expired['effective_limit'] == 0
        assert expired['pools']['shared']['raw_total'] is None
        assert expired['pools']['shared']['ready_slots_per_replica'] is None
        observe(8)
        assert set_limit(pool='shared', limit=1)['effective_limit'] == 1
        with service.db.transaction() as c:
            admission = Admission(c, settings, revision, include_preparing=True)
            assert admission.budget['global'] == {'total': 1, 'sync_reserved': 0, 'async_limit': 1}
            assert admission.allows('mock.echo', who.project, asynchronous=True)
        service.pause(True)
        with pytest.raises(ServiceError, match='Clear operator limits'):
            service.set_capacity_mode(False)
        service.pause(False)
        observe(2)
        assert set_limit(pool='shared', limit=None)['effective_limit'] == 2
        for original in (active, preparing):
            attempt = service.claim()
            assert attempt['id'] == original['id'] and attempt['token'] != original['token']
            service.begin_backend(attempt)
            service.complete_backend(attempt)
            assert service.finish(attempt, output={'ok': True})
        assert service.metrics()['successful_tasks'] == 2 and service.claim() is None

        def probe():
            token = ingress.begin(who, 'mock.alias', 30, probe=True)
            ingress.finish(token, True, successful=True)

        def change_slots(slots):
            raw_policy['pools']['shared']['ready_slots_per_replica'] = slots
            settings.capacity_policy_file.write_text(json.dumps(raw_policy))
            observe(2)

        maintenance = Maintenance(service)
        service.pause(True)
        change_slots(2)
        service.set_capacity_mode(True)
        maintenance.resume(probe)
        site_limited = set_limit(limit=3)
        assert site_limited['effective_limit'] == 3
        assert site_limited['pools']['shared']['raw_total'] == site_limited['pools']['shared']['effective_limit'] == 4
        limited_pool = set_limit(pool='shared', limit=1)['pools']['shared']
        assert limited_pool['raw_total'] == 4 and limited_pool['effective_limit'] == 1
        service.pause(True)
        paused_pool = ops.get(url, headers=operator).json()['pools']['shared']
        assert paused_pool['raw_total'] == 4 and paused_pool['effective_limit'] == 0
        change_slots(1)
        with pytest.raises(ServiceError) as blocked:
            service.set_capacity_mode(True)
        assert (blocked.value.status, blocked.value.code) == (409, 'DISPATCH_LIMITS_ACTIVE')
        change_slots(2)
        assert set_limit(limit=None)['operator_limit'] is None
        assert set_limit(pool='shared', limit=None)['pools']['shared']['operator_limit'] is None
        change_slots(1)
        service.set_capacity_mode(True)
        assert not maintenance.resume(probe)['paused']
        restored_pool = ops.get(url, headers=operator).json()['pools']['shared']
        assert restored_pool['ready_slots_per_replica'] == 1 and restored_pool['effective_limit'] == 2
