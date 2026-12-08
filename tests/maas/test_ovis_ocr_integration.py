"""Run with a disposable PostgreSQL database ending in _test."""
import base64
import json
from pathlib import Path

import httpx
import pytest

from maas_platform.ovis_ocr import DEFAULT_MAX_TOKENS, PLAIN_OCR_PROMPT
from maas_platform.pp_ocr_execution import ATTEMPT_HEADER, PATH
from maas_platform.worker import Worker
from test_integration import env, headers


def _enable_ovis(settings):
    catalog = settings.catalog()
    catalog.update(json.loads(Path('deploy/maas/catalog.ovisocr3.example.json').read_text()))
    settings.catalog_file.write_text(json.dumps(catalog))
    bindings = json.loads(settings.bindings_file.read_text())
    if 'ocr.ovisocr3' not in bindings['credentials'][0]['models']:
        bindings['credentials'][0]['models'].append('ocr.ovisocr3')
    settings.bindings_file.write_text(json.dumps(bindings))
    return catalog


def test_ovis_rejects_invalid_inline_base64_and_allows_prompt_capabilities(env):
    client, service, settings, _, _ = env
    _enable_ovis(settings)

    bad = client.post('/maas/v1/tasks', headers=headers(idem='test_agent_ovis_bad_b64'),
                      json={'model': 'ocr.ovisocr3', 'input': {'image': {'image_base64': 'AA=='}}})
    assert bad.status_code == 422 and bad.json()['error']['code'] == 'IMAGE_INVALID'
    with service.db.transaction() as conn:
        assert conn.execute('SELECT count(*) AS n FROM tasks').fetchone()['n'] == 0

    caps = client.get('/maas/v1/models/OvisOCR3/capabilities', headers=headers())
    assert caps.status_code == 200
    body = caps.json()
    assert body['output_schema_version'] == 'ovisocr3.text.v1'
    assert 'prompt' in body['input_schema']['properties']
    param_props = body['parameters_schema']['properties']
    assert {'max_tokens', 'temperature', 'response_format'} <= set(param_props)
    json_schema_spec = body['parameters_schema']['$defs']['JsonSchemaSpec']['properties']
    assert 'schema' in json_schema_spec and 'schema_' not in json_schema_spec


def test_ovis_rejected_by_v1_ocr_shortcut(env):
    client, service, settings, _, _ = env
    _enable_ovis(settings)
    encoded = base64.b64encode(Path('tests/ovisocr3/fixtures/service-report.png').read_bytes()).decode()

    resp = client.post('/maas/v1/ocr', headers=headers(idem='test_agent_ovis_shortcut'),
                       json={'model': 'OvisOCR3', 'image_base64': encoded})
    assert resp.status_code == 422 and resp.json()['error']['code'] == 'INPUT_INVALID'
    with service.db.transaction() as conn:
        assert conn.execute('SELECT count(*) AS n FROM tasks').fetchone()['n'] == 0


@pytest.mark.parametrize('finish_reason, guarded', [('stop', False), ('length', False), ('stop', True), ('disconnect', True)])
def test_ovis_plain_text_task_and_receipt(env, monkeypatch, tmp_path, finish_reason, guarded):
    client, service, settings, auth, _ = env
    catalog = _enable_ovis(settings)
    if guarded:
        catalog['ocr.ovisocr3']['execution_guard'] = True
    gpu = 'GPU-11111111-1111-1111-1111-111111111111'
    worker_key = '2' * 64
    if guarded:
        settings.pp_ocr_worker_keys_file = tmp_path / 'test_agent_worker_keys.json'
        settings.pp_ocr_worker_keys_file.write_text(json.dumps({gpu: worker_key}))
        settings.pp_ocr_worker_keys_file.chmod(0o600)
    settings.catalog_file.write_text(json.dumps(catalog))
    calls = []
    original = httpx.AsyncClient
    events = []

    def callback(event, finished):
        assert client.post(PATH, json={**event, 'finished': finished},
                           headers={'Authorization': 'Bearer ' + worker_key}).status_code == 204

    def infer(request):
        body = json.loads(request.content)
        assert body['model'] == 'ovisocr3' and body['stream'] is False
        assert body['max_completion_tokens'] == DEFAULT_MAX_TOKENS
        assert body['temperature'] == 0.0
        assert body['chat_template_kwargs'] == {'enable_thinking': False}
        assert 'response_format' not in body
        image, prompt = body['messages'][0]['content']
        assert image['image_url']['url'].startswith('data:image/png;base64,')
        assert prompt == {'type': 'text', 'text': PLAIN_OCR_PROMPT}
        calls.append(body)
        if guarded:
            event = {'attempt': request.headers[ATTEMPT_HEADER], 'gpu_uuid': gpu, 'instance': '3' * 32, 'route': 'ovisocr3'}
            assert event['attempt'].startswith('task.')
            events.append(event)
            callback(event, False)
            if finish_reason == 'disconnect':
                raise httpx.ReadError('test_agent_disconnect', request=request)
            callback(event, True)
        else:
            assert ATTEMPT_HEADER not in request.headers
        return httpx.Response(200, json={'choices': [{'finish_reason': finish_reason, 'message': {'content': '128\n12 minutes'}}],
                                         'usage': {'prompt_tokens': 8, 'completion_tokens': 4, 'total_tokens': 12}})

    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient',
                        lambda **kw: original(transport=httpx.MockTransport(infer), **kw))
    upload = client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'image/png'},
                         content=Path('tests/ovisocr3/fixtures/service-report.png').read_bytes())
    assert upload.status_code == 201
    response = client.post('/maas/v1/tasks', headers=headers(idem='test_agent_ovis_plain'),
                           json={'model': 'OvisOCR3', 'max_attempts': 1,
                                 'input': {'image': {'artifact_id': upload.json()['id']}}})
    assert response.status_code == 202 and Worker(service).run_once() and len(calls) == 1
    ident = response.json()['id']
    identity = auth.authenticate('gpustack_registered_a')
    row = service.get(identity, ident)
    if finish_reason == 'disconnect':
        assert row['state'] == 'FAILED' and row['error_code'] == 'UNKNOWN_BACKEND_ACTIVITY'
        assert service.metrics()['unknown_backend_activity'] == 1
        callback(events[0], True)
        assert service.metrics()['unknown_backend_activity'] == 0
        assert service.get(identity, ident)['usage'] is None
        return
    assert service.metrics()['unknown_backend_activity'] == 0
    if finish_reason == 'length':
        assert row['state'] == 'FAILED' and row['error_code'] == 'OUTPUT_INVALID' and row['usage'] is None
        return
    assert row['state'] == 'SUCCEEDED' and row['attempts'] == 1
    data, _ = service.artifact(identity, row['result_artifact_id'])
    result = json.loads(data)
    assert result['outputs'] == {'text': '128\n12 minutes'}
    assert 'usage' not in result
    assert result['metering'] == row['usage']
    assert row['usage']['successful_images'] == 1
    assert row['usage']['tokens']['input_tokens'] == 8
    assert service.metrics()['successful_tasks'] == 1


@pytest.mark.parametrize('source_kind', ['image_base64', 'image_url'])
def test_ovis_inline_and_url_preserve_prompt_and_parameters(env, monkeypatch, source_kind):
    client, service, settings, _, _ = env
    _enable_ovis(settings)
    raw_png = Path('tests/ovisocr3/fixtures/service-report.png').read_bytes()

    async def fake_fetch(*args):
        return raw_png

    monkeypatch.setattr('maas_platform.task_image_url.fetch_image', fake_fetch)

    calls = []
    original = httpx.AsyncClient

    def infer(request):
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"report_id":"QSR-2026-0410"}'}}],
            'usage': {'prompt_tokens': 1200, 'completion_tokens': 15, 'total_tokens': 1215},
        })

    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient',
                        lambda **kw: original(transport=httpx.MockTransport(infer), **kw))

    image_obj = (
        {'image_base64': 'data:image/png;base64,' + base64.b64encode(raw_png).decode()}
        if source_kind == 'image_base64'
        else {'image_url': 'https://example.org/report.png'}
    )
    response_format = (
        {'type': 'json_object'}
        if source_kind == 'image_base64'
        else {
            'type': 'json_schema',
            'json_schema': {
                'name': 'report_fields',
                'schema': {'type': 'object', 'properties': {'report_id': {'type': 'string'}}},
                'strict': True,
            },
        }
    )
    payload = {
        'model': 'OvisOCR3',
        'max_attempts': 1,
        'input': {'image': image_obj, 'prompt': 'Extract report_id as JSON.'},
        'parameters': {'max_tokens': 2048, 'temperature': 0.2, 'response_format': response_format},
    }
    idem = 'test_agent_ovis_' + source_kind
    created = client.post('/maas/v1/tasks', headers=headers(idem=idem), json=payload)
    assert created.status_code == 202

    replay = client.post('/maas/v1/tasks', headers=headers(idem=idem), json=payload)
    assert replay.status_code == 200 and replay.json()['id'] == created.json()['id']

    conflict_prompt = client.post('/maas/v1/tasks', headers=headers(idem=idem), json={
        **payload, 'input': {**payload['input'], 'prompt': 'Different prompt'},
    })
    assert conflict_prompt.status_code == 409

    conflict_params = client.post('/maas/v1/tasks', headers=headers(idem=idem), json={
        **payload, 'parameters': {**payload['parameters'], 'max_tokens': 1024},
    })
    assert conflict_params.status_code == 409

    assert Worker(service).run_once() and len(calls) == 1
    sent = calls[0]
    assert sent['model'] == 'ovisocr3'
    assert sent['max_completion_tokens'] == 2048
    assert sent['temperature'] == 0.2
    assert sent['chat_template_kwargs'] == {'enable_thinking': False}
    assert sent['response_format'] == response_format
    assert sent['messages'][0]['content'][1] == {'type': 'text', 'text': 'Extract report_id as JSON.'}

    detail = client.get('/maas/v1/tasks/' + created.json()['id'], headers=headers()).json()
    receipt = client.get('/maas/v1/tasks/' + created.json()['id'] + '/usage', headers=headers()).json()
    assert detail['status'] == 'SUCCEEDED'
    assert detail['result'] == {'text': '{"report_id":"QSR-2026-0410"}'}
    assert detail['usage'] == receipt
    assert detail['usage']['successful_images'] == 1
    assert detail['usage']['tokens']['input_tokens'] == 1200
    assert detail['usage']['tokens']['output_tokens'] == 15
