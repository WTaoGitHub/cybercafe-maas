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
from maas_platform.sync_ingress import SyncIngress
from test_integration import env, headers, submit


def test_operator_drains_native_dispatch_and_retry(env, tmp_path, monkeypatch):
    client, service, settings, auth, _ = env
    url = '/maas/ops/dispatch-limits'
    assert client.get(url).status_code == 404
    key = tmp_path / 'test_agent_operator'
    key.write_text('test_agent_operator_' + 'x' * 32)
    key.chmod(0o600)
    monkeypatch.setenv('MAAS_DISPATCH_LIMIT_KEY_FILE', str(key))
    operator = {'Authorization': 'Bearer ' + key.read_text()}
    routes = {'mock.echo': 1, 'mock.alias': 1}
    catalog = {name: dict(driver='mock', revision='1', max_runtime_s=30,
                          upstream_model='test_agent_model') for name in routes}
    catalog['mock.other'] = {**catalog['mock.echo'], 'upstream_model': 'test_agent_other'}
    settings.catalog_file.write_text(json.dumps(catalog))
    settings.capacity_policy_file = tmp_path / 'test_agent_policy'
    settings.capacity_policy_file.write_text(json.dumps({'sync_percent': 25, 'pools': {
        'shared': dict(cluster_id=1, owner_principal_id=1, model_id=1, routes=routes, queue_limit=20),
        'other': dict(cluster_id=1, owner_principal_id=1, model_id=2, routes={'mock.other': 2}, queue_limit=20)}}))
    settings.capacity_policy_file.chmod(0o600)
    policy, _, revision = configuration(settings)

    def observe(count, other=0):
        async def write():
            async with await psycopg.AsyncConnection.connect(settings.database_url) as db:
                observed, = await (await db.execute('SELECT clock_timestamp()')).fetchone()
                budget = ready_replica_budget(policy, {
                    i: dict(cluster_id=1, owner_principal_id=1, ready_replicas=n)
                    for i, n in enumerate((count, other), 1)})
                assert await publish(db, revision, observed, budget)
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
        observe(8)
        service.pause(True)
        service.set_capacity_mode(True)
        service.pause(False)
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
        assert state['pools']['shared'] == dict(operator_limit=1, ready_replicas=100, effective_limit=1, in_flight=2)
        with pytest.raises(ServiceError, match='capacity reached'):
            ingress.begin(who, 'mock.echo', 30)
        observe(100, other=10)
        healthy = [ingress.begin(who, 'mock.other', 30) for _ in range(2)]
        with pytest.raises(ServiceError, match='capacity reached'):
            ingress.begin(who, 'mock.other', 30)
        for token in healthy:
            ingress.finish(token, True, successful=True)
        with pytest.raises(ServiceError, match='deferred'):
            service.begin_backend(preparing)
        with service.db.transaction() as c:
            c.execute("UPDATE tasks SET next_run=now() WHERE id=%s", (preparing['id'],))
        assert service.claim() is None
        assert set_limit(limit=0)['in_flight'] == 2
        ingress.finish(sync, True, successful=True)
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
        assert set_limit(limit=None)['effective_limit'] == 0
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
