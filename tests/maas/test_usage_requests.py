"""Public usage lookup against a disposable PostgreSQL MAAS_TEST_DATABASE_URL."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from threading import Barrier, Event

import httpx
from jsonschema import Draft202012Validator, FormatChecker
import pytest

from maas_platform import usage_requests
from maas_platform.metering import persist, receipt
from test_chat_integration import BODY, CHAT, MODEL, PUBLIC_MODEL, apply_ready_capacity, chat_env, completion, mock_upstream
from test_chat_stream_integration import DONE, TERMINAL, USAGE, WORD, Upstream, response
from test_integration import env, headers
from test_inline_tasks import data_url
from test_metering_integration import configured
from test_responses_integration import PATH, REQUEST, reply, result
from test_single_slot_sync_priority_integration import ok_reply, setup_single_slot_env, wait_for, waiter_count

LOOKUP = '/maas/v1/usage-requests/'
REFERENCE = 'Ar..b-c_d.92'
CALL = {**headers(idem='same-key'), 'X-Request-ID': REFERENCE}


def validate(page):
    doc = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    schema = doc['components']['schemas']['UsageRequestPage']
    Draft202012Validator({'components': doc['components'], **schema}, format_checker=FormatChecker()).validate(page)


def get(client, path=REFERENCE, auth=None, status=200):
    value = client.get(LOOKUP + path, headers=headers() if auth is None else auth, follow_redirects=False)
    assert value.status_code == status, value.text
    assert value.headers['cache-control'] == 'no-store'
    assert value.headers['x-request-id'].startswith('req_')
    return value


def test_sync_same_number_pagination_and_project_isolation(chat_env, env, trace_rows):
    client, service = chat_env
    _, _, settings, _, revoked = env
    get(client, status=404)
    received = []

    def upstream(req):
        received.append(req.headers)
        streaming = json.loads(req.content).get('stream', False)
        if req.url.path.endswith('/responses'):
            return reply({'stream': streaming}, result())
        return response(Upstream(WORD, TERMINAL, USAGE, DONE)) if streaming else completion()

    mock_upstream(client, upstream)
    ids = []
    for path, body in [(CHAT, BODY), (PATH, REQUEST)]:
        for stream in (False, True):
            r = client.post(path, headers=CALL, json={**body, 'stream': stream})
            assert r.status_code == 200 and r.headers['x-request-id'] != REFERENCE
            ids.append(r.headers.get('x-usage-id'))
    assert len(received) == 4 and all(REFERENCE not in str(h) for h in received)
    traces = trace_rows('sync_settled')
    assert len(traces) == 4 and REFERENCE not in str(traces)
    get(client, REFERENCE.lower(), status=404)
    get(client, auth=headers('b'), status=404)
    page = get(client).json()
    validate(page)
    items = page['items']
    assert len(items) == len({item['usage']['id'] for item in items}) == 4
    for index, item in enumerate(items):
        assert set(item) == {'source_type', 'status', 'model', 'created_at', 'usage'}
        assert item['status'] == 'final' and item['source_type'] == 'sync'
        assert datetime.fromisoformat(item['created_at']).utcoffset() == timedelta(0)
        usage = item['usage']
        assert item['model'] == usage['model'] == PUBLIC_MODEL
        assert usage == client.get('/maas/v1/usages/' + usage['id'], headers=headers()).json()
        assert ids[index] == (None if index % 2 else usage['id'])
    assert {v['id'] for v in client.get('/maas/v1/usages', headers=headers()).json()['items']} == {
        i['usage']['id'] for i in items}
    assert not page['has_more'] and page['next_cursor'] is None
    seen = []
    cursor = None
    for i in range(4):
        page = get(client, REFERENCE + '?limit=1' + ('&cursor=' + cursor if cursor else '')).json()
        assert page['has_more'] == (i < 3)
        seen.extend(page['items'])
        if not i:
            first = page['next_cursor']
            assert REFERENCE not in first and seen[0]['usage']['source_id'] not in first
        cursor = page['next_cursor']
    assert cursor is None and seen == items
    get(client, REFERENCE + '?cursor=' + first, headers('b'), 422)
    get(client, 'other?cursor=' + first, status=422)
    get(client, REFERENCE + '?cursor=12' + first, status=422)
    with service.db.transaction() as c:
        assert c.execute('SELECT count(*) n FROM usage_request_links').fetchone()['n'] == 4
        c.execute('DELETE FROM usage_request_links WHERE id > (SELECT min(id) FROM usage_request_links)')
    assert get(client, REFERENCE + '?cursor=' + first).json() == {'items': [], 'has_more': False, 'next_cursor': None}
    # Credentials may change and the model may leave the catalog. Auth is still per request.
    bindings = json.loads(settings.bindings_file.read_text())
    bindings['credentials'][1]['project'] = 'a'
    settings.bindings_file.write_text(json.dumps(bindings))
    settings.catalog_file.write_text('{}')
    assert get(client, auth=headers('b')).json()['items'] == items[:1]
    revoked.add('gpustack_registered_b')
    get(client, auth=headers('b'), status=403)


def test_concurrent_same_number_is_not_an_idempotency_key(chat_env):
    client, service = chat_env
    apply_ready_capacity(service, {11: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 2}})
    service.pause(False)
    arrived, release = Barrier(3), Event()

    async def upstream(request):
        await asyncio.to_thread(arrived.wait, 5)
        assert await asyncio.to_thread(release.wait, 5)
        return completion()

    mock_upstream(client, upstream)
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(client.post, CHAT, headers=CALL, json=BODY) for _ in range(2)]
        try:
            arrived.wait(5)
            assert [i['status'] for i in get(client).json()['items']] == ['pending', 'pending']
        finally:
            release.set()
        ids = {call.result().headers['x-usage-id'] for call in calls}
    assert len(ids) == 2
    assert {i['usage']['id'] for i in get(client).json()['items']} == ids


def test_optional_headers_never_block_or_replace_metering(chat_env):
    client, service = chat_env
    mock_upstream(client, lambda _: completion())
    for extra in [[], [('X-Client-Request-Id', REFERENCE)], [('x-request-id', '')],
                  [('x-request-id', 'broken,id')], [('x-request-id', 'x' * 129)],
                  [('x-request-id', 'a/b')], [('x-request-id', '  ')],
                  [('X-Request-ID', REFERENCE), ('x-request-id', REFERENCE)]]:
        value = client.post(CHAT, headers=[*headers(idem='ignored').items(), *extra], json=BODY)
        assert value.status_code == 200 and value.headers['x-usage-id']
    get(client, status=404)
    with service.db.transaction() as c:
        assert c.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 8
        assert not c.execute('SELECT 1 FROM usage_request_links').fetchone()
    for number in ('x', 'A' * 128):
        request = {**headers(), 'X-Request-Id': ' \t' + number + '\t '}
        value = client.post(CHAT, headers=request, json=BODY)
        assert get(client, number).json()['items'][0]['usage']['id'] == value.headers['x-usage-id']
    with service.db.transaction() as c:
        digest = c.execute('SELECT request_id_digest FROM usage_request_links ORDER BY id LIMIT 1').fetchone()
        assert digest['request_id_digest'] == sha256(
            b'\0\0\0\x15maas-usage-request-v1\0\0\0\x01a\0\0\0\x01x').digest()


def test_ocr_legacy_exemption_and_async_separation(env, monkeypatch):
    client, service, _ = configured(env, monkeypatch)
    task = {'model': 'ocr.default', 'input': {'image': {'image_base64': data_url()}}}
    created = client.post('/maas/v1/tasks', json=task, headers=CALL)
    assert created.status_code == 202
    assert client.post('/maas/v1/tasks', json=task, headers=CALL).status_code == 200
    get(client, status=404)
    image = {'type': 'image_url', 'image_url': {'url': data_url()}}
    for path in (CHAT, '/gpustack/v1/chat/completions'):
        for parts in ([], [image]):
            body = {'model': 'PP-OCRv4', 'messages': [{'role': 'user', 'content': parts}]}
            assert client.post(path, json=body, headers=CALL).status_code == 200
    page = get(client).json()
    validate(page)
    items = page['items']
    assert [item['status'] for item in items] == ['no_usage', 'final'] * 2
    assert all(i['model'] == 'ocr.default' and i['source_type'] == 'sync' for i in items)


def test_page_reads_only_committed_evidence_without_recovery(env):
    client, service, *_ = env
    expected = []
    digest = usage_requests.request_digest('a', REFERENCE)
    with service.db.transaction() as c:
        c.execute("""INSERT INTO execution_scopes(id,processes,topology) VALUES ('scope','{"g":"p"}','{}')""")

        def add(status, state, outcome=None, *, exempt=None, probe=False, expired=False, guarded=False,
                previous_unknown=False, meter=False, corrupt=None, model='ocr.default', project='a'):
            token = 'e16_' + str(len(expected))
            expected.append(status)
            c.execute("""INSERT INTO usage_request_links(project,source_id,request_id_digest) VALUES ('a',%s,%s)""",
                      (token, digest))
            if state:
                c.execute("""INSERT INTO sync_activity(token,project,model,state,outcome,is_probe,deadline,
                             usage_exempt_reason,execution_guard,guard_scope,unknown_since)
                             VALUES(%s,%s,%s,%s,%s,%s,now()+%s,%s,%s,%s,CASE WHEN %s THEN now() END)""",
                          (token, project, model, state, outcome, probe, timedelta(minutes=-1 if expired else 5),
                           exempt, guarded, 'scope' if guarded else None, previous_unknown))
            if meter:
                value = receipt('sync', token, model, 'r1')
                persist(c, project, value)
                if corrupt:
                    c.execute('UPDATE ocr_usage_records SET receipt=receipt-%s::text WHERE source_id=%s',
                              (corrupt, token))

        add('pending', 'DISPATCHING')
        add('unknown', 'DISPATCHING', expired=True)
        add('unknown', 'UNKNOWN', 'UNKNOWN')
        add('unknown', 'COMPLETED', 'UNKNOWN')
        add('no_usage', 'COMPLETED', 'REJECTED')
        add('no_usage', 'RESOLVED', 'UNKNOWN', guarded=True)
        add('unknown', 'RESOLVED', 'UNKNOWN', guarded=True, previous_unknown=True)
        add('unknown', 'RESOLVED', 'UNKNOWN')
        add('unknown', 'COMPLETED', 'SUCCEEDED')
        add('final', 'COMPLETED', 'SUCCEEDED', meter=True)
        add('unknown', 'COMPLETED', 'SUCCEEDED', meter=True, probe=True)
        add('unknown', 'COMPLETED', 'SUCCEEDED', meter=True, exempt='LEGACY_OCR_PASSTHROUGH')
        add('unknown', 'COMPLETED', 'SUCCEEDED', exempt='arbitrary')
        add('unknown', 'COMPLETED', 'REJECTED', meter=True)
        add('unknown', 'COMPLETED', 'SUCCEEDED', model=MODEL, exempt='LEGACY_OCR_PASSTHROUGH')
        add('unknown', 'COMPLETED', 'SUCCEEDED', model=MODEL, meter=True)
        for key in ('model', 'source_type', 'id', 'source_id', 'tokens', 'recorded_at', 'successful_images'):
            add('unknown', 'COMPLETED', 'SUCCEEDED', meter=True, corrupt=key)
        add('unknown', 'COMPLETED', 'SUCCEEDED', meter=True, project='b')
        add('unknown', None)
    page = get(client).json()
    validate(page)
    assert [item['status'] for item in page['items']] == expected
    assert all(item['model'] is None for item in page['items'][-2:])
    assert all((item['usage'] is None) == (item['status'] != 'final') for item in page['items'])
    with service.db.transaction() as c:
        assert c.execute("SELECT count(*) n FROM sync_activity WHERE state='DISPATCHING'").fetchone()['n'] == 2
        c.execute("UPDATE sync_activity SET state='COMPLETED',outcome='REJECTED' WHERE token='e16_0'")
    assert get(client).json()['items'][0]['status'] == 'no_usage'


def test_lookup_invalid_unmatched_and_exception_responses(env, monkeypatch, trace_rows):
    client, service, _, auth, _ = env
    get(client, auth={}, status=401)
    for value in ('-bad', 'a' * 129, 'x%20y', 'x?limit=0', 'x?limit=501', 'x?cursor=',
                  'x?limit=1&limit=2', 'x?usage_type=images', 'x?cursor=malformed', 'x?cursor=a&cursor=b'):
        assert get(client, value, status=422).json()['error']['code'] == 'INPUT_INVALID'
    get(client, 'x/y', status=404)
    get(client, 'x/', status=307)
    rejected = client.post(LOOKUP + 'x')
    assert rejected.status_code == 405 and rejected.headers['cache-control'] == 'no-store'
    assert 'cache-control' not in client.get(LOOKUP[:-1] + '-other').headers
    with monkeypatch.context() as m:
        m.setattr(auth, 'client', httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))))
        get(client, status=503)

    def fail():
        raise RuntimeError('private ' + REFERENCE)
    monkeypatch.setattr(service.db, 'transaction', fail)
    err = get(client, status=503)
    assert err.json()['error']['code'] == 'SERVICE_UNAVAILABLE'
    assert REFERENCE not in err.text and REFERENCE not in str(trace_rows('operation_failed'))


def test_queue_waits_to_link_until_atomic_dispatch(env, tmp_path, monkeypatch):
    _, service, _, _, _, install, _, call = setup_single_slot_env(env, tmp_path, monkeypatch)
    observed = []

    def upstream(request):
        assert 'X-Request-ID' not in request.headers
        with service.db.transaction() as c:
            observed.extend(c.execute("""SELECT s.state FROM usage_request_links l
                JOIN sync_activity s ON l.source_id=s.token AND l.project=s.project""").fetchall())
        return ok_reply()

    ingress = install(upstream)
    hold = ingress.begin(service.auth.authenticate('gpustack_registered_a'), 'pp', 30)
    with ThreadPoolExecutor(1) as workers:
        future = workers.submit(call, 'test_agent_queued')
        try:
            wait_for(lambda: waiter_count(service) == 1)
            with service.db.transaction() as c:
                assert not c.execute('SELECT 1 FROM usage_request_links').fetchone()
        finally:
            ingress.finish(hold, True)
        assert future.result().status_code == 200
    assert observed == [{'state': 'DISPATCHING'}]
    assert waiter_count(service) == 0


def test_admission_link_failure_cannot_dispatch(chat_env):
    client, service = chat_env
    service.settings.sync_slot_wait_seconds = 0
    mock_upstream(client, lambda _: pytest.fail('dispatched without a committed link'))
    with service.db.transaction() as c:
        c.execute('ALTER TABLE usage_request_links ADD CONSTRAINT test_agent_fail_write CHECK (false)')
    value = client.post(CHAT, headers={**headers(), 'X-Request-ID': 'test_agent_link'}, json=BODY)
    assert value.status_code == 503 and value.json()['error']['retryable'] is False
    with service.db.transaction() as c:
        assert not c.execute('SELECT 1 FROM sync_activity').fetchone()
        assert not c.execute('SELECT 1 FROM usage_request_links').fetchone()
