"""Existing async API and ledger, on the disposable PostgreSQL fixture only."""
import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import time
from types import SimpleNamespace
import httpx
import pytest
from psycopg.types.json import Jsonb
from maas_platform.capacity import ready_replica_budget
from maas_platform.capacity_admission import configuration
from maas_platform.document_ocr import DocumentOCRAdapter, GUARDED_RUNTIME_DIGEST, MAX_RENDERED_REQUEST_BYTES
from maas_platform.errors import ServiceError
from maas_platform.worker import Worker
from test_integration import env, headers
from test_documents import pdf, pixel_budget_pdf
from test_document_ocr import model, png

NAME = 'document.unlimited-ocr-2'


def setup(env, monkeypatch, *, status=200, incomplete=False, guard=None, received=None,
          usage=None, window_completion_tokens=None, document_response=None):
    client, service, settings, auth, revoked = env
    settings.max_running = settings.max_project_running = 1
    catalog = json.loads(settings.catalog_file.read_text());catalog[NAME] = model()
    if guard is not None:
        catalog[NAME].update(execution_guard=True, runtime_image_digest=GUARDED_RUNTIME_DIGEST)
    settings.catalog_file.write_text(json.dumps(catalog))
    bindings = json.loads(settings.bindings_file.read_text())
    for row in bindings['credentials']:
        row['models'].append(NAME)
    settings.bindings_file.write_text(json.dumps(bindings))
    factory, calls = httpx.AsyncClient, []
    def reply(request):
        if received is not None:
            received(len(request.content))
        body = json.loads(request.content);calls.append(body)
        if guard is not None:
            guard(request, catalog[NAME]['upstream_model'])
        count = sum(p['type'] == 'image_url' for p in body['messages'][0]['content'])
        text = ''.join(f'<PAGE><BLOCK>text[0,0,1000,500]<FORK>Reference {i+1}\n' for i in range(count))
        code = status(len(calls)) if callable(status) else status
        if document_response is not None:
            assert code == 200
            return httpx.Response(200, json=document_response)
        windows = (count+2)//3
        envelope = {'choices': [{'finish_reason': 'length' if incomplete else 'stop', 'message': {'content': text}}]}
        if windows > 1 or window_completion_tokens is not None:
            metadata = {'doc_split_complete': True, 'doc_split_batches': windows}
            if window_completion_tokens is not None:
                metadata['doc_split_batch_completion_tokens'] = window_completion_tokens
            envelope['metadata'] = metadata
        if usage is not None:
            envelope['usage'] = usage
        return httpx.Response(code, json=envelope)
    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient',
        lambda **kw: factory(transport=httpx.MockTransport(reply), **kw))
    return client, service, settings, calls


def upload(client, data=None, media='application/pdf', key='a'):
    return client.post('/maas/v1/artifacts', headers={**headers(key), 'Content-Type': media},
                       content=pdf(2) if data is None else data)


def submit(client, artifact, *, key='a', idem='document-1', **fields):
    return client.post('/maas/v1/tasks', headers=headers(key, idem),
        json={'model': NAME, 'input': {'document': {'artifact_id': artifact}}, **fields})


@pytest.mark.parametrize('source', ['data_url', 'bare_base64', 'document_url'])
def test_document_direct_sources_save_one_input_and_run_async(env, monkeypatch, source):
    client, service, _, calls = setup(env, monkeypatch)
    raw = pdf(2)
    url = 'https://example.org/document.pdf?signature=fixture'
    fetched = []

    async def fetch(self, address, limit, *, accept, pdf_limit):
        assert address == url and limit == 10 * 1024**2 and 'application/pdf' in accept
        assert pdf_limit == 90 * 1024**2
        fetched.append(address)
        return raw

    monkeypatch.setattr('maas_platform.task_image_url.PublicImageFetcher.fetch', fetch)
    encoded = base64.b64encode(raw).decode()
    if source == 'document_url':
        document = {'document_url': url}
    else:
        prefix = 'data:application/pdf;base64,' if source == 'data_url' else ''
        document = {'document_base64': prefix + encoded}
    body = {'model': 'Unlimited-OCR-2', 'input': {'document': document}}
    accepted = client.post('/maas/v1/tasks', headers=headers(idem='direct-document'), json=body)
    assert accepted.status_code == 202, accepted.json()
    replay = client.post('/maas/v1/tasks', headers=headers(idem='direct-document'), json=body)
    assert replay.status_code == 200 and replay.json()['id'] == accepted.json()['id']
    assert fetched == ([url] if source == 'document_url' else [])
    with service.db.transaction() as conn:
        saved = conn.execute('SELECT input, input_artifact_id FROM tasks').fetchone()
        assert saved['input'] == {'document': {'artifact_id': saved['input_artifact_id']}}
        assert conn.execute("SELECT count(*) n FROM artifacts WHERE kind='input'").fetchone()['n'] == 1
    download = client.get('/maas/v1/artifacts/' + saved['input_artifact_id'], headers=headers())
    assert download.content == raw and download.headers['content-type'] == 'application/pdf'
    assert Worker(service).run_once() and len(calls) == 1
    detail = client.get(accepted.headers['location'], headers=headers()).json()
    receipt = client.get(accepted.headers['location'] + '/usage', headers=headers()).json()
    assert detail['status'] == 'SUCCEEDED' and detail['usage'] == receipt and detail['usage']['successful_pages'] == 2


@pytest.mark.parametrize('document,status', [
    ({'artifact_id': 'art_x', 'document_base64': 'eA=='}, 422),
    ({'document_url': 'http://127.0.0.1/document.pdf'}, 422),
    ({'document_base64': 'data:application/pdf;base64,eA=='}, 422),
    ({'document_base64': base64.b64encode(bytes(65)).decode()}, 413),
])
def test_document_direct_input_rejections_leave_no_artifacts(env, monkeypatch, document, status):
    client, service, settings, _ = setup(env, monkeypatch)
    settings.max_input_bytes = 64
    response = client.post('/maas/v1/tasks', headers=headers(idem='rejected-document'), json={
        'model': NAME, 'input': {'document': document},
    })
    assert response.status_code == status, response.json()
    with service.db.transaction() as conn:
        assert conn.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0
        assert conn.execute('SELECT count(*) n FROM artifacts').fetchone()['n'] == 0


def test_blank_page_alignment_published_in_task_and_artifact(env, monkeypatch):
    raw = '<PAGE>项目甲<PAGE>项目乙<PAGE><BLOCK><PAGE>项目丙<PAGE>'
    envelope = {'choices': [{'finish_reason': 'stop', 'message': {'content': raw}}],
                'metadata': {'doc_split_implementation': 'contiguous-pages-v3', 'doc_split_complete': True,
                             'doc_split_batches': 2, 'doc_split_batch_marker_counts': [4, 2],
                             'doc_split_batch_page_counts': [3, 3], 'doc_split_reused_batches': [1],
                             'doc_split_batch_heads': ['<PAGE><PAGE>项目甲', '项目丙']}}
    client, service, _, calls = setup(env, monkeypatch, document_response=envelope)
    artifact = upload(client, pdf(5, blank_pages=(1, 5))).json()['id']
    task_path = submit(client, artifact).headers['location']
    assert Worker(service).run_once()
    task = client.get(task_path, headers=headers()).json()
    assert task['status'] == 'SUCCEEDED' and len(calls) == 1
    outputs = task['result']
    assert [p['number'] for p in outputs['pages']] == [1, 2, 3, 4, 5]
    assert [p['markdown'] for p in outputs['pages']] == ['', '项目甲', '项目乙', '项目丙', '']
    assert outputs['raw_output'] == raw
    artifact = client.get('/maas/v1/artifacts/' + task['result_artifact_id'], headers=headers()).json()
    assert artifact['outputs'] == outputs
    assert artifact['metering']['successful_pages'] == 5


def test_document_execution_guard_uses_one_attempt_for_multiple_windows(env, monkeypatch, tmp_path):
    from maas_platform.pp_ocr_execution import ATTEMPT_HEADER, PATH as CALLBACK

    gpu, key = 'GPU-12345678-1234-1234-1234-123456789abc', 'e' * 64
    attempts = []

    def guard(request, route):
        attempt = request.headers[ATTEMPT_HEADER]
        attempts.append(attempt)
        assert attempt.startswith('task.')
        event = dict(gpu_uuid=gpu, instance='f' * 32, route=route, attempt=attempt)
        for finished, expected in [(False, 204), (False, 409), (True, 204)]:
            assert client.post(CALLBACK, headers={'Authorization': 'Bearer ' + key},
                               json={**event, 'finished': finished}).status_code == expected

    client, service, settings, calls = setup(env, monkeypatch, guard=guard)
    keys = tmp_path / 'test_agent_uocr_keys'
    keys.write_text(json.dumps({gpu: key}))
    keys.chmod(0o600)
    settings.pp_ocr_worker_keys_file = keys
    artifact = upload(client, pdf(4)).json()['id']
    accepted = submit(client, artifact, idem='test_agent_uocr_four_pages')
    assert accepted.status_code == 202
    assert Worker(service).run_once()
    detail = client.get(accepted.headers['location'], headers=headers()).json()
    receipt = client.get(accepted.headers['location'] + '/usage', headers=headers()).json()
    assert detail['status'] == 'SUCCEEDED' and detail['usage'] == receipt and detail['usage']['successful_pages'] == 4
    assert len(calls) == len(attempts) == 1
    with service.db.transaction() as conn:
        assert conn.execute('SELECT state, gpu_uuid FROM backend_activity').fetchone() == {
            'state': 'COMPLETED', 'gpu_uuid': gpu}
        assert conn.execute('SELECT count(*) n FROM inference_slots').fetchone()['n'] == 0


@pytest.mark.parametrize('pages,usage,window_counts,expected_pair,reason', [
    pytest.param(1, {'document_tokens': {'input_tokens': 0, 'output_tokens': 0}},
                 None, (0, 0), None, id='single-window-zero-pair'),
    pytest.param(4, {'document_tokens': {'input_tokens': 3621, 'output_tokens': 185}},
                 None, (3621, 185), None, id='multiple-windows-without-window-token-counts'),
    pytest.param(4, {'document_tokens': {'input_tokens': 510, 'output_tokens': 21},
                     'prompt_tokens': 800, 'completion_tokens': 42, 'total_tokens': 99,
                     'logical_prompt_tokens': 730},
                 [2, 3], (510, 21), None, id='multiple-windows-disagreeing-legacy-counters'),
    pytest.param(1, None, None, None, 'UPSTREAM_USAGE_ABSENT', id='usage-missing'),
    pytest.param(4, {'prompt_tokens': 100, 'completion_tokens': 30, 'total_tokens': 130,
                     'logical_prompt_tokens': 72},
                 [10, 20], None, 'UPSTREAM_USAGE_ABSENT', id='legacy-counters-only'),
    pytest.param(4, {'document_tokens': None}, None, None, 'UPSTREAM_USAGE_INVALID', id='null-pair'),
    pytest.param(1, {'document_tokens': {'input_tokens': 100}}, None, None,
                 'UPSTREAM_USAGE_INVALID', id='missing-output-count'),
])
def test_document_tokens_in_task_result_and_receipt(env, monkeypatch, pages, usage, window_counts,
                                                    expected_pair, reason):
    client, service, _, calls = setup(env, monkeypatch, usage=usage, window_completion_tokens=window_counts)
    artifact = upload(client, pdf(pages))
    assert artifact.status_code == 201
    accepted = submit(client, artifact.json()['id'])
    assert accepted.status_code == 202 and Worker(service).run_once()
    task_path = accepted.headers['location']
    task = client.get(task_path, headers=headers()).json()
    assert task['status'] == 'SUCCEEDED' and task['error'] is None and len(calls) == 1
    assert task['usage']['successful_pages'] == pages
    assert client.get(task_path, headers=headers(), params={'usage_type': 'pages'}).json()['usage'] == {'successful_pages': pages}
    assert task['result']['page_count'] == pages
    assert task['result']['window_count'] == (pages + 2) // 3
    assert [page['number'] for page in task['result']['pages']] == list(range(1, pages + 1))
    for number, page in enumerate(task['result']['pages'], start=1):
        assert f'Reference {number}' in page['markdown']

    snapshot = client.get('/maas/v1/artifacts/'+task['result_artifact_id'], headers=headers()).json()
    assert 'usage' not in snapshot
    assert snapshot['outputs'] == task['result']
    receipt = client.get(task_path+'/usage', headers=headers()).json()
    receipt_path = '/maas/v1/usages/'+receipt['id']
    assert client.get(receipt_path, headers=headers()).json() == snapshot['metering'] == receipt == task['usage']
    assert receipt['successful_pages'] == pages and receipt['status'] == 'final'

    counts = dict(zip(('input_tokens', 'output_tokens'), expected_pair or (None, None)))
    assert receipt['tokens'] == {
        **counts, 'status': 'available' if expected_pair is not None else 'unavailable',
        'source': 'upstream_reported' if expected_pair is not None else None, 'reason': reason,
    }
    response = client.get(task_path, headers=headers(), params={'usage_type': 'tokens'})
    if expected_pair is None:
        assert response.status_code == 422 and response.json()['error']['code'] == 'USAGE_TYPE_UNSUPPORTED'
    else:
        assert response.status_code == 200
        assert response.json()['usage'] == counts
    for path in (task_path+'/usage', receipt_path):
        rejected = client.get(path, headers=headers(), params={'usage_type': 'tokens'})
        assert rejected.status_code == 422 and rejected.json()['error']['code'] == 'INPUT_INVALID'


def test_existing_api_pdf_task_pages_idempotency_isolation_and_gc(env, monkeypatch):
    client, service, settings, calls = setup(env, monkeypatch)
    artifact = upload(client).json()['id']
    accepted = submit(client, artifact, model='Unlimited-OCR-2');assert accepted.status_code == 202
    assert accepted.json()['model'] == NAME
    task_id = accepted.json()['id']
    with service.db.transaction() as connection:
        assert connection.execute('SELECT max_attempts FROM tasks WHERE id=%s', (task_id,)).fetchone()['max_attempts'] == 2
    assert Worker(service).run_once()
    detail = client.get('/maas/v1/tasks/'+task_id, headers=headers()).json()
    assert detail['status'] == 'SUCCEEDED' and detail['result']['page_count'] == 2 and len(calls) == 1
    receipt = client.get('/maas/v1/tasks/'+task_id+'/usage', headers=headers()).json()
    assert detail['usage'] == receipt
    assert receipt['successful_pages'] == 2 and 'successful_images' not in receipt
    assert receipt['tokens']['status'] == 'unavailable'
    assert client.get('/maas/v1/tasks/'+task_id, headers=headers(), params={'usage_type': 'pages'}).json()['usage'] == {'successful_pages': 2}
    for kind in ('images', 'tokens'):
        response = client.get('/maas/v1/tasks/'+task_id, headers=headers(), params={'usage_type': kind})
        assert response.status_code == 422 and response.json()['error']['code'] == 'USAGE_TYPE_UNSUPPORTED'
    for path in ('/maas/v1/tasks/'+task_id+'/usage', '/maas/v1/usages/'+receipt['id']):
        rejected = client.get(path, headers=headers(), params={'usage_type': 'pages'})
        assert rejected.status_code == 422 and rejected.json()['error']['code'] == 'INPUT_INVALID'
    listed = client.get('/maas/v1/usages', headers=headers(), params={'model': 'Unlimited-OCR-2'}).json()
    assert [item['id'] for item in listed['items']] == [receipt['id']]
    assert submit(client, artifact, max_attempts=2, timeout_seconds=900).status_code == 200
    assert len(calls) == 1 and not Worker(service).run_once()
    for path in ('/maas/v1/tasks/'+task_id, '/maas/v1/artifacts/'+detail['result_artifact_id'], '/maas/v1/usages/'+receipt['id']):
        assert client.get(path, headers=headers('b')).status_code == 404
    assert submit(client, artifact, key='b', idem='foreign').status_code == 404
    with service.db.transaction() as connection:
        assert connection.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 1
        assert connection.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n'] == 1
        connection.execute("UPDATE artifacts SET expires_at=now()-interval '1 second'")
    service.cleanup()
    expired = client.get('/maas/v1/tasks/'+task_id, headers=headers()).json()
    assert expired['usage'] == receipt and expired['result'] is None
    assert expired['error']['code'] == 'RESULT_EXPIRED'
    receipt_path = '/maas/v1/usages/'+receipt['id']
    assert client.get(receipt_path, headers=headers()).json() == receipt

    historical_receipt = {**receipt, 'tokens': {**receipt['tokens'], 'reason': 'DOCUMENT_WINDOW_USAGE_UNVERIFIED'}}
    with service.db.transaction() as connection:
        connection.execute('UPDATE ocr_usage_records SET receipt=%s WHERE id=%s',
                           (Jsonb(historical_receipt), receipt['id']))
    assert client.get(receipt_path, headers=headers()).json() == historical_receipt
    assert client.get('/maas/v1/tasks/'+task_id+'/usage', headers=headers()).json() == historical_receipt


def test_invalid_mime_encryption_and_document_options_rejected(env, monkeypatch):
    client, service, _, calls = setup(env, monkeypatch)
    encrypted = Path(__file__).with_name('fixtures').joinpath('document-encrypted.pdf').read_bytes()
    for data in (b'fake', encrypted, pdf(11)):
        assert upload(client, data).status_code in (413, 422)
    artifact = upload(client, pdf(), 'application/octet-stream').json()['id']
    assert submit(client, artifact).status_code == 415
    artifact = upload(client).json()['id']
    assert submit(client, artifact, max_attempts=4).status_code == 422
    for dpi in (149, 151, 199, 201, 300, 301, '150', 150.0):
        response = submit(client, artifact, parameters={'dpi': dpi})
        assert response.status_code == 422 and response.json()['error']['code'] == 'INPUT_INVALID'
    assert submit(client, artifact, parameters={'custom_logit_processor': 'external'}).status_code == 422
    assert not calls
    with service.db.transaction() as connection:
        assert connection.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 0


@pytest.mark.parametrize('parameters,dpi', [({}, 150), ({'dpi': 200}, 200)])
def test_pdf_pixel_budget_is_enforced_before_dispatch(env, monkeypatch, parameters, dpi):
    client, service, _, calls = setup(env, monkeypatch)
    worker = Worker(service)
    details = []
    for over in (True, False):
        artifact = upload(client, pixel_budget_pdf(dpi, over=over))
        assert artifact.status_code == 201
        accepted = submit(client, artifact.json()['id'], idem=f'pixels-{dpi}-{over}', parameters=parameters)
        assert accepted.status_code == 202 and worker.run_once()
        details.append(client.get(accepted.headers['location'], headers=headers()).json())
        if over:
            assert not calls
            with service.db.transaction() as connection:
                assert connection.execute('SELECT count(*) n FROM backend_activity').fetchone()['n'] == 0

    rejected, complete = details
    assert rejected['status'] == 'FAILED' and rejected['error']['code'] == 'DOCUMENT_PIXELS'
    assert '150 DPI' in rejected['error']['message']
    assert rejected['execution_state'] is None
    assert complete['status'] == 'SUCCEEDED' and complete['execution_state'] == 'COMPLETED'
    assert complete['result']['parameters'] == {'dpi': dpi}
    pages = complete['result']['pages']
    assert sum(page['width'] * page['height'] for page in pages) == 21_770_000
    assert [page['number'] for page in pages] == list(range(1, 6))
    assert len(calls) == 1 and len(calls[0]['messages'][0]['content']) == 6


def test_document_image_dpi_does_not_change_native_pixels(env, monkeypatch):
    client, service, _, _ = setup(env, monkeypatch)
    artifact = upload(client, png(), 'image/png').json()['id']
    accepted = submit(client, artifact, parameters={'dpi': 300})
    assert accepted.status_code == 202 and Worker(service).run_once()
    detail = client.get(accepted.headers['location'], headers=headers()).json()
    assert detail['status'] == 'SUCCEEDED'
    page = detail['result']['pages'][0]
    assert (page['width'], page['height']) == (100, 100)


@pytest.mark.parametrize('status,incomplete,expected', [(503, False, 'UNKNOWN_BACKEND_ACTIVITY'),
    (403, False, 'UPSTREAM_REJECTED'), (200, True, 'OUTPUT_INVALID')])
def test_no_receipt_or_replay_on_ambiguous_rejected_or_partial_results(env, monkeypatch, status, incomplete, expected):
    client, service, _, calls = setup(env, monkeypatch, status=status, incomplete=incomplete,
                                     usage={'document_tokens': {'input_tokens': 100, 'output_tokens': 30}})
    artifact = upload(client).json()['id'];task_id = submit(client, artifact).json()['id']
    assert Worker(service).run_once()
    detail = client.get('/maas/v1/tasks/'+task_id, headers=headers()).json()
    assert detail['status'] == 'FAILED' and detail['error']['code'] == expected
    assert detail['usage'] is None and len(calls) == 1
    assert submit(client, artifact).status_code == 200 and not Worker(service).run_once()
    with service.db.transaction() as connection:
        assert connection.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 0
        assert connection.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n'] == 0
    if status == 503:
        assert service.metrics()['unknown_backend_activity'] == 1
        assert submit(client, artifact, idem='second').status_code == 202
        assert not Worker(service).run_once() and len(calls) == 1


def enable_native_document_routing(service, settings, tmp_path):
    settings.capacity_policy_file = tmp_path / 'ready.json'
    settings.capacity_policy_file.write_text(json.dumps(dict(replica_source='gpustack_ready', sync_percent=0,
        pools={NAME: dict(cluster_id=1, model_id=1, owner_principal_id=1, routes={NAME: 1}, queue_limit=5)})))
    settings.capacity_policy_file.chmod(0o600)
    policy, _, revision = configuration(settings)
    budget = ready_replica_budget(policy, {1: dict(cluster_id=1, owner_principal_id=1, ready_replicas=1)})
    with service.db.transaction() as c:
        c.execute("""INSERT INTO capacity_snapshot(id,policy_hash,observed_at,expires_at,budget)
                     VALUES(1,%s,now(),now()+interval '1 minute',%s)""", (revision, Jsonb(budget)))
    service.pause(True)
    service.set_capacity_mode(True)
    service.pause(False)


@pytest.mark.parametrize('extra', [0, 1])
def test_final_document_json_exact_limit_after_route_binding(env, monkeypatch, tmp_path, extra):
    actual_sizes = []
    client, service, settings, calls = setup(env, monkeypatch, received=actual_sizes.append)
    enable_native_document_routing(service, settings, tmp_path)
    routed_model = 'verified-longer-gateway-alias'
    monkeypatch.setattr('maas_platform.capacity_admission.Admission.dispatch',
                        lambda *_: (routed_model, None, None))
    prepare = DocumentOCRAdapter._prepare

    def padded(self, ctx):
        body, pages = prepare(self, ctx)
        difference = len(self._model_prefix(routed_model)) - len(self._model_prefix(ctx.model['upstream_model']))
        assert difference > extra
        return body.ljust(MAX_RENDERED_REQUEST_BYTES + extra - difference), pages

    monkeypatch.setattr(DocumentOCRAdapter, '_prepare', padded)
    task = submit(client, upload(client, pdf(4)).json()['id'])
    assert task.status_code == 202 and Worker(service).run_once()
    detail = client.get(task.headers['location'], headers=headers()).json()
    with service.db.transaction() as c:
        activity = c.execute('SELECT state,dispatch_route FROM backend_activity').fetchall()
    if extra:
        assert detail['error']['code'] == 'DOCUMENT_RENDER_SIZE'
        assert activity == calls == actual_sizes == []
    else:
        assert detail['status'] == 'SUCCEEDED'
        assert actual_sizes == [MAX_RENDERED_REQUEST_BYTES]
        assert activity == [{'state': 'COMPLETED', 'dispatch_route': routed_model}]
        assert len(calls) == 1 and calls[0]['model'] == routed_model


@pytest.mark.parametrize('fault', [502, 503, httpx.ReadTimeout, httpx.RemoteProtocolError])
@pytest.mark.parametrize('maximum', [1, 2])
def test_full_document_attempt_after_send_failure(env, monkeypatch, tmp_path, fault, maximum):
    def status(attempt):
        if attempt == 1:
            if isinstance(fault, int):
                return fault
            raise fault('Injected failure after test upstream received the request')
        return 200

    client, service, settings, calls = setup(env, monkeypatch, status=status)
    enable_native_document_routing(service, settings, tmp_path)
    artifact = upload(client, pdf(4)).json()['id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        submissions = list(pool.map(lambda _: submit(client, artifact, max_attempts=maximum), range(4)))
    assert sorted(result.status_code for result in submissions) == [200, 200, 200, 202]
    assert len({result.json()['id'] for result in submissions}) == 1
    path = '/maas/v1/tasks/' + submissions[0].json()['id']
    worker = Worker(service)
    assert worker.run_once()
    first = client.get(path, headers=headers()).json()
    assert first['execution_state'] == 'UNKNOWN' and first['usage'] is None
    assert first['status'] == ('RETRY_WAIT' if maximum == 2 else 'FAILED')
    assert submit(client, artifact, max_attempts=maximum).status_code == 200
    assert worker.run_once() is (maximum == 2)
    assert not worker.run_once()
    final = client.get(path, headers=headers()).json()
    assert final['status'] == ('SUCCEEDED' if maximum == 2 else 'FAILED')
    assert len(calls) == final['attempts'] == maximum
    assert all(call == calls[0] for call in calls)
    assert len(calls[0]['messages'][0]['content']) == 5
    assert final['deadline'] == first['deadline']


def test_document_deadlines_include_queue_and_result_commit(env, monkeypatch):
    import maas_platform.service as service_module
    from maas_platform import metering

    client, service, settings, calls = setup(env, monkeypatch)
    catalog = json.loads(settings.catalog_file.read_text())
    catalog[NAME]['max_runtime_s'] = 600
    settings.catalog_file.write_text(json.dumps(catalog))
    artifact = upload(client).json()['id']
    assert submit(client, artifact, timeout_seconds=3601).status_code == 422
    extended = submit(client, artifact, idem='document-hour', timeout_seconds=3600)
    assert extended.status_code == 202
    extended_task = extended.json()
    extended_deadline = datetime.fromisoformat(extended_task['deadline'])
    assert (extended_deadline - datetime.fromisoformat(extended_task['created_at'])).total_seconds() == 3600
    assert client.post(extended.headers['location'] + '/cancel', headers=headers()).status_code == 200

    response = submit(client, artifact)
    task = response.json()
    assert (datetime.fromisoformat(task['deadline']) - datetime.fromisoformat(task['created_at'])).total_seconds() == 900
    # Simulate 550 seconds already spent queued, while preserving an actual task deadline.
    with service.db.transaction() as c:
        c.execute("""UPDATE tasks SET created_at=created_at-interval '550 seconds',
                     deadline=deadline-interval '550 seconds' WHERE id=%s""", (task['id'],))
    worker = Worker(service)
    make_context = worker._context

    def check_budget(row, started):
        ctx = make_context(row, started)
        assert 345 < ctx.deadline - time.monotonic() <= 350
        assert 595 < make_context({**row, 'deadline': extended_deadline},
                                  started).deadline - time.monotonic() <= 600
        return ctx

    monkeypatch.setattr(worker, '_context', check_budget)
    persist = metering.persist

    def late(*args):
        persist(*args)
        # Advance the publication check after staging the result and successful usage inside the transaction.
        monkeypatch.setattr(service_module, 'time', SimpleNamespace(monotonic=lambda: time.monotonic() + 601))

    monkeypatch.setattr(metering, 'persist', late)
    assert worker.run_once() and len(calls) == 1
    detail = client.get(response.headers['location'], headers=headers()).json()
    assert detail['status'] == 'FAILED' and detail['error']['code'] == 'RUNTIME_EXCEEDED'
    assert detail['result'] is None and detail['usage'] is None
    with service.db.transaction() as c:
        for table in ('ocr_usage_records', 'task_usage_events'):
            assert c.execute(f'SELECT count(*) AS n FROM {table}').fetchone()['n'] == 0
        assert c.execute("SELECT count(*) AS n FROM artifacts WHERE kind='result'").fetchone()['n'] == 0


@pytest.mark.parametrize('maximum,failures,recover,expected', [
    (1, 1, False, 'FAILED'),
    (None, 1, False, 'SUCCEEDED'),
    (2, 2, False, 'FAILED'),
    (3, 2, False, 'SUCCEEDED'),
    (2, 0, True, 'SUCCEEDED'),
])
def test_native_document_unknown_retries_with_single_metering(env, monkeypatch, tmp_path,
                                                             maximum, failures, recover, expected, trace_rows):
    client, service, settings, calls = setup(env, monkeypatch,
        status=lambda attempt: 503 if attempt <= failures else 200)
    enable_native_document_routing(service, settings, tmp_path)
    artifact = upload(client).json()['id']
    fields = {} if maximum is None else {'max_attempts': maximum}
    task_id = submit(client, artifact, **fields).json()['id']

    def get():
        return client.get('/maas/v1/tasks/'+task_id, headers=headers()).json()

    if recover:
        old = service.claim()
        service.begin_backend(old)
        with service.db.transaction() as c:
            c.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task_id,))
        assert service.recover() == 1 and service.recover() == 0
    else:
        assert Worker(service).run_once()
        with service.db.transaction() as c:
            old = c.execute("""SELECT t.id,t.project,b.token FROM backend_activity b
                JOIN tasks t ON t.id=b.task_id WHERE t.id=%s""", (task_id,)).fetchone()
    assert get()['status'] == ('FAILED' if maximum == 1 else 'RETRY_WAIT')
    with pytest.raises(ServiceError, match='already recorded as unknown'):
        service.complete_backend(old)
    assert not service.finish(old, output={'late': True})
    assert get()['usage'] is None
    while Worker(service).run_once():
        pass
    final = get()
    assert final['status'] == expected
    assert final['attempts'] == min(maximum or 2, max(2, failures+1))
    assert all(call == calls[0] for call in calls)
    with service.db.transaction() as c:
        states = c.execute('''SELECT b.state FROM backend_activity b JOIN task_attempts a ON a.token=b.token
                              WHERE b.task_id=%s ORDER BY a.attempt''', (task_id,)).fetchall()
        successes = int(expected == 'SUCCEEDED')
        assert [row['state'] for row in states] == ['UNKNOWN'] * (final['attempts']-successes) + ['COMPLETED'] * successes
        for table,column in (('task_usage_events','task_id'),('ocr_usage_records','source_id')):
            assert c.execute(f'SELECT count(*) AS n FROM {table} WHERE {column}=%s', (task_id,)).fetchone()['n'] == successes
    summaries = trace_rows('task_settled')
    assert len(summaries) == final['attempts'] - int(recover)
    assert len({r['attempt_ref'] for r in summaries}) == len(summaries)
    assert [r['backend_state'] for r in summaries] == [r['state'] for r in states[int(recover):]]
    assert all(r['commit'] == 'ack' and r['task_id'] == task_id for r in summaries)
    assert sum(r['receipt'] == 'written' for r in summaries) == successes
    if successes:
        assert final['usage']['successful_pages'] == 2 and final['usage']['status'] == 'final'
    else:
        assert final['usage'] is None


def test_omitted_attempts_replays_old_single_attempt_document(env, monkeypatch):
    client, service, _, _ = setup(env, monkeypatch)
    artifact = upload(client).json()['id']
    old = submit(client, artifact, max_attempts=1).json()['id']
    repeated = submit(client, artifact)
    assert repeated.status_code == 200 and repeated.json()['id'] == old
    assert submit(client, artifact, max_attempts=2).status_code == 409


def test_ledger_failure_rolls_back_document_success(env, monkeypatch):
    client, service, _, _ = setup(env, monkeypatch)
    task_id = submit(client, upload(client).json()['id']).json()['id']
    def unavailable(*args):
        raise RuntimeError('ledger unavailable')
    monkeypatch.setattr('maas_platform.metering.persist', unavailable)
    assert Worker(service).run_once()
    with service.db.transaction() as connection:
        assert connection.execute('SELECT state FROM tasks WHERE id=%s', (task_id,)).fetchone()['state'] == 'RUNNING'
        assert connection.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 0
        assert connection.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n'] == 0


@pytest.mark.parametrize('event', ['cancel', 'lease'])
def test_document_completion_after_cancel_or_lease_loss_has_no_receipt_or_replay(env, monkeypatch, event, trace_rows):
    client, service, _, calls = setup(env, monkeypatch)
    task_id = submit(client, upload(client).json()['id']).json()['id']
    complete = service.complete_backend
    def interrupted(task):
        complete(task)
        if event == 'cancel':
            assert client.post('/maas/v1/tasks/'+task_id+'/cancel', headers=headers()).status_code == 200
        else:
            with service.db.transaction() as connection:
                connection.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task_id,))
    monkeypatch.setattr(service, 'complete_backend', interrupted)
    assert Worker(service).run_once()
    summary, = [row for row in trace_rows('task_settled') if 'attempt_ref' in row]
    assert summary['receipt'] == 'not_written'
    if event == 'cancel':
        assert summary['commit'] == 'ack' and summary['task_state'] == 'CANCELLED'
    else:
        assert summary['commit'] == 'no_change' and 'task_state' not in summary
    service.recover()
    detail = client.get('/maas/v1/tasks/'+task_id, headers=headers()).json()
    assert detail['status'] == ('CANCELLED' if event == 'cancel' else 'FAILED')
    if event == 'lease':
        assert detail['error']['code'] == 'RESULT_NOT_COMMITTED'
    assert detail['result'] is None and detail['usage'] is None
    assert not Worker(service).run_once() and len(calls) == 1
    with service.db.transaction() as connection:
        assert connection.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 0
        assert connection.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n'] == 0


def test_document_queue_shares_one_execution_slot(env, monkeypatch):
    client, service, _, calls = setup(env, monkeypatch)
    artifact = upload(client).json()['id']
    first = submit(client, artifact).json()['id']
    second = submit(client, artifact, idem='second').json()['id']
    claimed = service.claim()
    assert claimed['id'] == first and service.claim() is None
    assert client.post('/maas/v1/tasks/'+first+'/cancel', headers=headers()).status_code == 200
    assert service.finish(claimed, error=None)
    assert Worker(service).run_once() and len(calls) == 1
    second_detail = client.get('/maas/v1/tasks/'+second, headers=headers()).json()
    assert second_detail['usage'] == client.get('/maas/v1/tasks/'+second+'/usage', headers=headers()).json()
    assert second_detail['usage']['successful_pages'] == 2


@pytest.mark.parametrize('status', [200, 503])
def test_private_document_recovery_probe_is_unmetered_and_quarantines_unknown(env, monkeypatch, tmp_path, status):
    from maas_platform.maintenance import Maintenance
    from maas_platform.recovery import probe_registered_models
    from maas_platform.errors import ServiceError
    from test_document_ocr import png
    client, service, _, calls = setup(env, monkeypatch, status=status)
    image = tmp_path/'probe.png';image.write_bytes(png())
    service.pause(True, 'document maintenance trial')
    probe = lambda: probe_registered_models(service, 'a', image)
    if status == 200:
        assert Maintenance(service).resume(probe)['paused'] is False
    else:
        with pytest.raises(ServiceError) as error:
            Maintenance(service).resume(probe)
        assert error.value.code == 'UNKNOWN_BACKEND_ACTIVITY'
        assert Maintenance(service).status()['paused'] is True
        assert service.metrics()['unknown_sync_activity'] == 1
    assert len(calls) == 1
    with service.db.transaction() as connection:
        assert connection.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n'] == 0
        assert connection.execute('SELECT count(*) n FROM sync_usage_events').fetchone()['n'] == 0
