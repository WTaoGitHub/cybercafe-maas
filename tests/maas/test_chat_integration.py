import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import psycopg
from psycopg.rows import dict_row
import pytest

from maas_platform.capacity import global_pool_limits, limits, ready_replica_budget
from maas_platform.capacity_admission import configuration
from maas_platform.capacity_observe import publish
from maas_platform.chat_connector import chat_input
from maas_platform.maintenance import Maintenance
from maas_platform.model_ids import PUBLIC_MODEL_IDS
from maas_platform.recovery import probe_registered_models
from test_integration import env, headers


MODEL = 'qwen3.5-9b-fp8'
PUBLIC_MODEL = PUBLIC_MODEL_IDS[MODEL]
ROUTE = 'test_agent_chat_upstream'
CHAT = '/maas/v1/chat/completions'
BODY = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'Reply with OK.'}]}


def test_idle_chat_pool_does_not_take_the_site_cap_from_ocr():
    pools = [limits(1, 100, single_slot_priority=True), limits(1, 20, single_slot_priority=True)]
    assert global_pool_limits(pools, cap=1) == {'total': 1, 'async_limit': 1, 'sync_reserved': 0}


def completion():
    return httpx.Response(200, json={
        'object': 'chat.completion', 'id': 'chatcmpl-test', 'created': 1, 'model': ROUTE,
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'OK'}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 9, 'completion_tokens': 1, 'total_tokens': 10},
    })


@pytest.fixture
def chat_env(env, tmp_path):
    client, service, settings, _, _ = env
    catalog = {MODEL: {'driver': 'gpustack.chat', 'upstream_model': ROUTE, 'revision': 'test-r1', 'max_runtime_s': 10}}
    settings.catalog_file.write_text(json.dumps(catalog))
    bindings = json.loads(settings.bindings_file.read_text())
    bindings['credentials'][0]['models'] = [MODEL]
    settings.bindings_file.write_text(json.dumps(bindings))
    settings.capacity_policy_file = tmp_path / 'chat-policy.json'
    settings.capacity_policy_file.touch(mode=0o600)
    settings.capacity_policy_file.write_text(json.dumps({'replica_source': 'gpustack_ready', 'pools': {
        MODEL: {'cluster_id': 2, 'model_id': 11, 'owner_principal_id': 1, 'routes': {MODEL: 12}, 'queue_limit': 1},
    }}))
    budget = apply_ready_capacity(service, {11: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 1}})
    assert {k: budget['pools'][MODEL][k] for k in ('total', 'sync_reserved', 'async_limit')} == {
        'total': 1, 'sync_reserved': 1, 'async_limit': 0}
    service.pause(False)
    return client, service


def apply_ready_capacity(service, deployments):
    settings = service.settings
    policy, _, revision = configuration(settings)
    budget = ready_replica_budget(policy, deployments)

    async def seed():
        async with await psycopg.AsyncConnection.connect(settings.database_url, row_factory=dict_row) as db:
            observed = (await (await db.execute('SELECT clock_timestamp() AS at')).fetchone())['at']
            assert await publish(db, revision, observed, budget)

    service.pause(True)
    asyncio.run(seed())
    service.set_capacity_mode(True)
    return budget


def mock_upstream(client, upstream):
    client.app.state.sync_ingress.client_factory = lambda **options: httpx.AsyncClient(
        transport=httpx.MockTransport(upstream), **options)


@pytest.mark.parametrize('requested', [MODEL, PUBLIC_MODEL])
def test_text_chat_contract_and_token_receipt(chat_env, requested):
    client, _ = chat_env
    forwarded = []

    def upstream(request):
        assert request.url.path == '/v1/chat/completions'
        forwarded.append(json.loads(request.content))
        return completion()

    mock_upstream(client, upstream)
    reply = client.post(CHAT, headers=headers(),
                        json={**BODY, 'model': requested, 'min_tokens': 1, 'max_completion_tokens': 12})
    assert reply.status_code == 200, reply.text
    assert reply.json()['model'] == PUBLIC_MODEL
    assert forwarded == [{**BODY, 'model': ROUTE, 'stream': False, 'max_tokens': 12, 'min_tokens': 1,
                          'chat_template_kwargs': {'enable_thinking': False}}]
    usage_id = reply.headers['X-Usage-ID']
    receipt = client.get('/maas/v1/usages/' + usage_id, headers=headers()).json()
    assert receipt['source_type'] == 'sync' and receipt['model'] == PUBLIC_MODEL
    assert receipt['tokens'] == {'status': 'available', 'input_tokens': 9, 'output_tokens': 1,
                                 'source': 'upstream_reported', 'reason': None}
    assert {'successful_images', 'successful_pages'}.isdisjoint(receipt)
    assert client.get('/maas/v1/usages/' + usage_id, headers=headers('b')).status_code == 404
    assert client.get('/maas/v1/usages', headers=headers(), params={'model': MODEL}).json()['items'] == [receipt]


def test_text_chat_rejects_unsupported_calls_before_forwarding(chat_env):
    client, _ = chat_env

    def upstream(_):
        pytest.fail('Unsupported request was dispatched')

    mock_upstream(client, upstream)
    assert client.post(CHAT, headers=headers('b'), json=BODY).status_code == 403
    assert client.post(CHAT, headers=headers('b'), json={**BODY, 'model': PUBLIC_MODEL}).status_code == 403
    assert client.post(CHAT, headers=headers(), json={**BODY, 'model': ROUTE}).status_code == 404
    for extra in [{'chat_template_kwargs': {'enable_thinking': True}},
                  {'stream': True, 'chat_template_kwargs': {'enable_thinking': True}},
                  {'seed': 42}, {'seed': 0, 'stream': True},
                  {'stream': 'true'}, {'stream_options': {'include_usage': True}},
                  {'max_tokens': 2049}, {'max_tokens': 4, 'max_completion_tokens': 4},
                  {'min_tokens': -1}, {'min_tokens': True}, {'min_tokens': 1.0},
                  {'min_tokens': '1'}, {'min_tokens': None}, {'min_tokens': 513},
                  {'min_tokens': 2049, 'max_tokens': 2048},
                  {'min_tokens': 2, 'max_tokens': 1}, {'min_tokens': 2, 'max_completion_tokens': 1},
                  {'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {}}]}]}]:
        assert client.post(CHAT, headers=headers(), json={**BODY, **extra}).status_code == 422
    assert client.post('/gpustack/v1/chat/completions', headers=headers(), json=BODY).status_code == 422
    asynchronous = client.post('/maas/v1/tasks', headers=headers(idem='not-allowed'), json={'model': MODEL, 'input': {}})
    assert asynchronous.json()['error']['code'] == 'ASYNC_UNSUPPORTED'


@pytest.mark.parametrize('options,expected_max', [
    ({}, 512), ({'min_tokens': 0}, 512), ({'min_tokens': 512}, 512),
    ({'min_tokens': 180, 'max_tokens': 180}, 180),
    ({'min_tokens': 2048, 'max_completion_tokens': 2048}, 2048),
])
def test_min_tokens_boundaries(options, expected_max):
    forwarded = chat_input({**BODY, **options})
    assert forwarded['max_tokens'] == expected_max
    assert 'max_completion_tokens' not in forwarded
    if 'min_tokens' in options:
        assert forwarded['min_tokens'] == options['min_tokens']
    else:
        assert 'min_tokens' not in forwarded


def test_other_chat_models_reject_min_tokens_before_dispatch(chat_env):
    client, service = chat_env
    other = 'another-model'
    settings = service.settings
    catalog = json.loads(settings.catalog_file.read_text())
    catalog[other] = catalog[MODEL]
    settings.catalog_file.write_text(json.dumps(catalog))
    bindings = json.loads(settings.bindings_file.read_text())
    bindings['credentials'][0]['models'].append(other)
    settings.bindings_file.write_text(json.dumps(bindings))
    mock_upstream(client, lambda _: pytest.fail('Unsupported request was dispatched'))
    response = client.post(CHAT, headers=headers(), json={**BODY, 'model': other, 'min_tokens': 0})
    assert response.status_code == 422 and response.json()['error']['code'] == 'SYNC_INPUT'


def test_text_chat_capacity_and_unknown(chat_env):
    client, service = chat_env
    entered, release = Event(), Event()

    async def upstream(request):
        entered.set()
        assert await asyncio.to_thread(release.wait, 8)
        raise httpx.ReadError('injected disconnect', request=request)

    mock_upstream(client, upstream)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, CHAT, headers=headers(), json=BODY)
        try:
            assert entered.wait(5)
            denied = client.post(CHAT, headers=headers(), json=BODY)
            assert denied.status_code == 429
            assert denied.json()['error']['code'] == 'SYNC_CAPACITY'
        finally:
            release.set()
        failed = first.result()
    assert failed.status_code == 503 and failed.json()['error']['code'] == 'UNKNOWN_BACKEND_ACTIVITY'
    assert client.get('/maas/v1/usages', headers=headers()).json()['items'] == []
    mock_upstream(client, lambda _: completion())
    assert client.post(CHAT, headers=headers(), json=BODY).status_code == 200
    with service.db.transaction() as db:
        assert db.execute("SELECT count(*) AS n FROM sync_activity WHERE state='UNKNOWN'").fetchone()['n'] == 1


def test_chat_recovery_probe_has_no_usage(chat_env, monkeypatch):
    client, service = chat_env
    mock_upstream(client, lambda _: completion())
    monkeypatch.setattr('maas_platform.recovery.SyncIngress', lambda _: client.app.state.sync_ingress)
    service.pause(True)
    assert probe_registered_models(service, 'a', None) == [{'model': MODEL, 'revision': 'test-r1', 'text_chars': 2}]
    with service.db.transaction() as db:
        assert db.execute('SELECT count(*) AS n FROM ocr_usage_records').fetchone()['n'] == 0


@pytest.mark.parametrize('desired', [0, 1, None])
def test_resume_with_chat_and_zero_ready_ocr(chat_env, monkeypatch, desired):
    client, service = chat_env
    settings = service.settings
    catalog = json.loads(settings.catalog_file.read_text())
    catalog['ocr.default'] = {'driver': 'gpustack.ocr', 'upstream_model': 'test-ocr', 'revision': 'r1', 'max_runtime_s': 10}
    settings.catalog_file.write_text(json.dumps(catalog))
    policy = json.loads(settings.capacity_policy_file.read_text())
    policy['pools']['ocr.default'] = {'cluster_id': 2, 'model_id': 1, 'owner_principal_id': 1,
                                    'routes': {'ocr.default': 1}, 'queue_limit': 1}
    settings.capacity_policy_file.write_text(json.dumps(policy))
    apply_ready_capacity(service, {
        1: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 0, 'replicas': desired},
        11: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 1, 'replicas': 1},
    })
    mock_upstream(client, lambda _: completion())
    monkeypatch.setattr('maas_platform.recovery.SyncIngress', lambda _: client.app.state.sync_ingress)

    def probe():
        assert probe_registered_models(service, 'a', None) == [{'model': MODEL, 'revision': 'test-r1', 'text_chars': 2}]

    maintenance = Maintenance(service)
    if desired == 0:
        assert maintenance.resume(probe)['paused'] is False
    else:
        with pytest.raises(ValueError, match='probe-image'):
            maintenance.resume(probe)
        assert maintenance.status()['paused'] is True
