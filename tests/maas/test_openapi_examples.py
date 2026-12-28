import json
from pathlib import Path
from typing import get_args
from unittest.mock import AsyncMock, MagicMock, Mock
import httpx
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, ValidationError
from maas_platform.api import create_app
from maas_platform.capacity_admission import unavailable
from maas_platform.chat_connector import CHAT_DRIVER, VISION_CHAT_MODEL, chat_output
from maas_platform.config import Settings
from maas_platform.consumer_ocr import AsyncConsumerOCRRequest
from maas_platform.errors import ServiceError
from maas_platform.metering import UsageType, tokens_from_response
from maas_platform.model_ids import external_model_id, external_record, input_model_id
from maas_platform.responses_connector import (NVFP4_MODEL, RESPONSES_DRIVER, TEXT_MODEL,
                                               response_metering_success, response_output)
from maas_platform.schemas import TaskDetail
from scripts.api.validate_openapi import (
    check_schema_keywords, edge_allows, resolve, validate_chat_stream, validate_qwen_request, validate_response_example,
    validate_response_stream, validate_sync_errors,
)


TEXT_ID = external_model_id(TEXT_MODEL)
VISION_ID = external_model_id(VISION_CHAT_MODEL)
NVFP4_ID = external_model_id(NVFP4_MODEL)


def test_task_detail_schema_matches_runtime_envelope():
    spec_path = Path(__file__).resolve().parents[2] / 'docs/api/openapi.json'
    schemas = json.loads(spec_path.read_text())['components']['schemas']
    published = schemas['TaskDetail']
    runtime = TaskDetail.model_json_schema(ref_template='#/components/schemas/{model}')
    assert published['required'] == runtime['required']
    assert {'input_artifact', 'result_artifact'} <= set(published['required'])
    for field, schema_key in (('status', 'title'), ('error', 'anyOf')):
        assert published['properties'][field][schema_key] == schemas['TaskResponse']['properties'][field][schema_key]


def test_removed_capabilities_route_is_absent_from_specs_and_returns_404(tmp_path):
    spec_path = Path(__file__).resolve().parents[2] / 'docs/api/openapi.json'
    settings = Settings('unused', tmp_path, 'http://localhost', tmp_path, tmp_path, tmp_path)
    settings.catalog = Mock(return_value={})
    client = TestClient(create_app(settings, auth=Mock()))
    removed = '/maas/v1/models/{name}/capabilities'
    removed_usage = '/maas/v1/usage/{ident}'
    for spec in (json.loads(spec_path.read_text()), client.get('/openapi.json').json()):
        assert removed not in spec['paths']
        assert removed_usage not in spec['paths']
        assert '/maas/v1/models' in spec['paths']
        assert set(spec['paths']['/maas/v1/models']) == {'get'}
        path = spec['paths']['/maas/v1/models/{model_id}']
        assert set(path) == {'get'} and path['get']['operationId'] == 'getModel'
    assert client.get(removed.format(name='PP-OCRv4')).status_code == 404
    assert client.get('/maas/v1/usage/usage_example').status_code == 404


@pytest.mark.parametrize('path,allowed', [
    ('/maas/v1/models', True),
    ('/maas/v1/models/ocr.default', True),
    ('/maas/v1/models/' + VISION_ID, True),
    ('/maas/v1/models/' + TEXT_ID, True),
    ('/maas/v1/models/' + 'x' * 128, True),
    ('/maas/v1/models/' + 'x' * 129, False),
    ('/maas/v1/models/.x', False),
    ('/maas/v1/models/', False),
    ('/maas/v1/models/PP-OCRv4/capabilities', False),
    ('/v1/models/PP-OCRv4', False),
])
def test_customer_path_allowlist(path, allowed):
    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    assert edge_allows(template, path, 'get') is allowed
    if path.startswith('/maas/v1/models'):
        assert not edge_allows(template, path, 'post')


def test_model_detail_contract_and_examples():
    docs = Path(__file__).resolve().parents[2] / 'docs'
    spec = json.loads((docs / 'api/openapi.json').read_text())
    op = spec['paths']['/maas/v1/models/{model_id}']['get']
    parameter, = op['parameters']
    assert (parameter['name'], parameter['in'], parameter['required']) == ('model_id', 'path', True)
    assert 'requestBody' not in op
    responses = op['responses']
    assert set(responses) == {'200', '401', '403', '404', '422', '503'}
    for response in responses.values():
        assert {'X-Request-ID', 'Cache-Control'} <= response['headers'].keys()
        assert response['headers']['Cache-Control'] == {'$ref': '#/components/headers/CacheControlNoStore'}
    assert responses['404']['content']['application/json']['example']['error']['code'] == 'MODEL_NOT_FOUND'
    media = responses['200']['content']['application/json']
    assert media['schema'] == {'$ref': '#/components/schemas/ModelDetail'}
    assert set(media['examples']) == {'ppOCRv4', 'qwen4'}
    listing = spec['paths']['/maas/v1/models']['get']['responses']['200']['content']['application/json']
    listed = {item['id']: item for item in listing['examples']['authorizedModels']['value']['data']}
    for key, filename in (('ppOCRv4', 'pp-ocrv4.json'), ('qwen4', 'qwen4.json')):
        body = media['examples'][key]['value']
        assert listed[body['id']] == {field: body[field] for field in ('id', 'object', 'created', 'owned_by')}
        assert body == json.loads((docs / 'framework/examples/model-detail' / filename).read_text())
        Draft202012Validator(parameter['schema']).validate(body['id'])
        Draft202012Validator({'components': spec['components'], **media['schema']}).validate(body)


def test_schema_keyword_check_allows_property_names_and_examples_named_ge():
    valid_doc={
        'components':{
            'schemas':{
                'Payload':{
                    'type':'object',
                    'properties':{'ge':{'type':'integer','minimum':0}},
                }
            }
        },
        'paths':{
            '/maas/v1/tasks':{
                'post':{
                    'requestBody':{
                        'content':{
                            'application/json':{
                                'schema':{'$ref':'#/components/schemas/Payload'},
                                'examples':{
                                    'ovis':{
                                        'value':{
                                            'parameters':{
                                                'response_format':{
                                                    'type':'json_schema',
                                                    'json_schema':{
                                                        'name':'fields',
                                                        'schema':{
                                                            'type':'object',
                                                            'properties':{'ge':{'type':'integer'}},
                                                        },
                                                    },
                                                }
                                            }
                                        }
                                    }
                                },
                            }
                        }
                    },
                    'responses':{},
                }
            }
        },
    }
    check_schema_keywords(valid_doc)

    invalid_doc={'components':{'schemas':{'Bad':{'type':'object','properties':{'x':{'type':'number','ge':0}}}}},'paths':{}}
    with pytest.raises(AssertionError):
        check_schema_keywords(invalid_doc)


def test_openapi_enum_and_open_string_contracts():
    spec_path = Path(__file__).resolve().parents[2] / 'docs/api/openapi.json'
    spec = json.loads(spec_path.read_text())
    components = spec['components']
    schemas = components['schemas']
    params = components['parameters']
    paths = spec['paths']

    reason = schemas['TokenUsage']['properties']['reason']
    assert 'enum' not in reason and 'const' not in reason and 'example' in reason

    for schema_name, field in (
        ('ApiErrorDetail', 'code'),
        ('TaskError', 'code'),
        ('TaskView', 'error_code'),
    ):
        prop = schemas[schema_name]['properties'][field]
        assert 'enum' not in prop and 'example' in prop

    published_lang = schemas['AsyncOCRRequest']['properties']['language']
    runtime_lang = AsyncConsumerOCRRequest.model_json_schema()['properties']['language']
    assert 'enum' not in published_lang
    assert published_lang['anyOf'] == runtime_lang['anyOf']

    public_units = params['UsageType']['schema']['enum']
    assert public_units == ['images', 'tokens']
    assert set(public_units) <= set(get_args(UsageType))
    assert set(params['UsageType']['examples']) == set(public_units)
    assert 'UsageTypeDetail' not in params and 'UsageTypeReceipt' not in params
    detail_usage_one_of = schemas['TaskDetail']['properties']['usage']['oneOf']
    assert {'$ref': '#/components/schemas/OCRUsage'} in detail_usage_one_of
    assert {'type': 'null'} in detail_usage_one_of

    assert {'/maas/v1/usages', '/maas/v1/usages/{ident}', '/maas/v1/tasks/{ident}/usage'} <= paths.keys()
    assert {'$ref': '#/components/parameters/UsageType'} in paths['/maas/v1/tasks/{ident}']['get']['parameters']
    for receipt_path, not_found_ref in (
        ('/maas/v1/usages/{ident}', '#/components/responses/NotFoundUsage'),
        ('/maas/v1/tasks/{ident}/usage', '#/components/responses/NotFoundTaskUsage'),
    ):
        op = paths[receipt_path]['get']
        assert {'$ref': '#/components/parameters/UsageType'} not in op['parameters']
        expected = {'OCRUsage'}
        if receipt_path == '/maas/v1/usages/{ident}':
            expected.add('TextChatUsage')
        variants = op['responses']['200']['content']['application/json']['schema']['oneOf']
        assert {ref['$ref'] for ref in variants} == {f'#/components/schemas/{name}' for name in expected}
        assert op['responses']['404']['$ref'] == not_found_ref

    list_op = paths['/maas/v1/usages']['get']
    assert [params[p['$ref'].split('/')[-1]]['name'] for p in list_op['parameters']] == [
        'start_time', 'end_time', 'source_type', 'model', 'limit', 'cursor',
    ]
    assert list_op['responses']['200']['content']['application/json']['schema'] == {'$ref': '#/components/schemas/UsageList'}

    assert 'image_base64' in schemas['InlineImage']['properties']


def test_customer_openapi_only_publishes_standard_ocr_tasks():
    """Check the exported specs offline with pytest tests/maas/test_openapi_examples.py."""
    docs = Path(__file__).resolve().parents[2] / 'docs/api'
    hidden_markers = (
        'ovisocr', 'ovisjson', 'unlimited-ocr', 'documentinput', 'documentresult',
        'documentusage', 'document_url', 'successful_pages', 'application/pdf', '单图信息提取', '文档解析',
    )
    for name in ('openapi.json', 'openapi.yaml'):
        text = (docs / name).read_text().lower()
        for marker in hidden_markers:
            assert marker not in text, (name, marker)

    spec = json.loads((docs / 'openapi.json').read_text())
    schemas = spec['components']['schemas']
    task = schemas['TaskCreate']['properties']
    assert task['input']['$ref'] == '#/components/schemas/OCRInput'
    assert task['parameters']['$ref'] == '#/components/schemas/OCRParameters'
    assert schemas['TaskDetail']['properties']['result']['oneOf'] == [
        {'$ref': '#/components/schemas/OCRResult'}, {'type': 'null'},
    ]
    examples = spec['paths']['/maas/v1/tasks']['post']['requestBody']['content']['application/json']['examples']
    assert {example['value']['model'] for example in examples.values()} == {'PP-OCRv4'}


def test_customer_docs_only_advertise_listed_qwen_models():
    docs = Path(__file__).resolve().parents[2] / 'docs/api'
    for name in ('openapi.json', 'openapi.yaml', 'README.md', 'RESPONSES.md', 'MULTIMODAL.md', 'OPENAPI.md', 'TEXT.md'):
        assert 'qwen4-35b-a3b-ud-iq4-xs' not in (docs / name).read_text(), name
    spec = json.loads((docs / 'openapi.json').read_text())
    expected = {TEXT_ID, VISION_ID, NVFP4_ID}
    schemas = spec['components']['schemas']
    for schema in ('ChatResponse', 'ChatCompletionChunk', 'ModelResponse', 'ResponseInProgressSnapshot'):
        assert set(schemas[schema]['properties']['model']['enum']) == expected
    assert set(schemas['ResponsesRequest']['properties']['model']['enum']) == expected | {TEXT_MODEL, VISION_CHAT_MODEL, NVFP4_MODEL}
    assert set(schemas['TextChatRequest']['properties']['model']['enum']) == {TEXT_MODEL, TEXT_ID}
    assert set(schemas['VisionChatRequest']['properties']['model']['enum']) == {
        VISION_CHAT_MODEL, VISION_ID, NVFP4_MODEL, NVFP4_ID}
    examples = spec['paths']['/maas/v1/responses']['post']['requestBody']['content']['application/json']['examples']
    assert {e['value']['model'] for e in examples.values()} == expected
    receipt_model = Draft202012Validator(schemas['TextChatUsage']['properties']['model'])
    for name in (TEXT_ID, VISION_ID, NVFP4_ID, 'historical-model'):
        receipt_model.validate(name)
    for name in (TEXT_MODEL, VISION_CHAT_MODEL, NVFP4_MODEL):
        assert not receipt_model.is_valid(name)


CHAT = '/maas/v1/chat/completions'
RESPONSES = '/maas/v1/responses'


@pytest.fixture(params=[CHAT, RESPONSES])
def sync_client(request, tmp_path):
    """Exercise the real API and connectors offline, without startup migrations or a live backend."""
    path = request.param
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    settings = Settings('unused', tmp_path, 'http://unused.invalid', tmp_path, tmp_path, tmp_path,
                        max_input_bytes=1024, sync_slot_wait_seconds=0)
    settings.catalog = Mock(return_value={
        name: dict(driver=driver, revision='1', max_runtime_s=60, upstream_model=name)
        for name, driver in ((TEXT_MODEL, CHAT_DRIVER), (VISION_CHAT_MODEL, RESPONSES_DRIVER))
    })
    auth = Mock()
    auth.key_for.return_value = 'mock'
    app = create_app(settings, auth=auth)
    client = TestClient(app, raise_server_exceptions=False)
    ingress = app.state.sync_ingress
    ingress.service.db = MagicMock()
    ingress.service.expire_sync = Mock()
    ingress.finish = Mock(return_value='committed')
    upstream = Mock()
    ingress.client_factory = lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(upstream), **kw)
    return path, spec, client, ingress, upstream


@pytest.fixture
def sync_http(sync_client):
    path, spec, client, ingress, upstream = sync_client
    op = spec['paths'][path]['post']

    def check(body, status, code, phase=None):
        response = client.post(path, json=body)
        assert response.status_code == status, response.text
        media = resolve(spec, op['responses'][str(status)])['content']['application/json']
        value = response.json()
        Draft202012Validator({'components': spec['components'], **media['schema']}).validate(value)
        error = value['error']
        if code != 'SERVICE_UNAVAILABLE':
            assert response.headers['X-Request-ID'] == error['request_id']
        assert 'Retry-After' not in response.headers
        example = media['examples'][code]['value']['error']
        # The message and generated request ID can differ across failures with the same code.
        assert error['message'] and error['request_id']
        if phase:
            example = {**example, 'timeout_phase': phase}
        assert {**example, 'message': error['message'], 'request_id': error['request_id']} == error

    body = {'messages': [{'role': 'user', 'content': 'test'}]} if path == CHAT else {'input': 'test'}
    return path, body, check, ingress, upstream


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('reported', ['input', 'output', 'total', 'empty', 'null'])
def test_partial_usage_is_forwarded_but_not_metered_as_counts(sync_client, stream, reported):
    """Compare actual HTTP responses with the published schemas and the receipt passed to finish()."""
    path, spec, client, ingress, upstream = sync_client
    chat = path == CHAT
    op = spec['paths'][path]['post']
    input_key, output_key = ('prompt_tokens', 'completion_tokens') if chat else ('input_tokens', 'output_tokens')
    usage = {'input': {input_key: 7}, 'output': {output_key: 3, 'total_tokens': 10},
             'total': {'total_tokens': 10}, 'empty': {}, 'null': None}[reported]
    ingress._admit = AsyncMock(return_value=('token', TEXT_MODEL))
    key = ('textChat' if chat else 'text') + ('Stream' if stream else '')
    body = op['requestBody']['content']['application/json']['examples'][key]['value']
    media_type = 'text/event-stream' if stream else 'application/json'
    media = op['responses']['200']['content'][media_type]
    example = media['examples'][key if chat else 'textCompleted' + ('Stream' if stream else '')]['value']
    if stream:
        records = example.rstrip().split('\n\n')
        index = -2 if chat else -1  # Chat ends with [DONE], Responses with response.completed.
        prefix, data = records[index].split('data: ', 1)
        frame = json.loads(data)
        target = frame if chat else frame['response']
        target['usage'] = usage
        records[index] = prefix + 'data: ' + json.dumps(frame)
        upstream.return_value = httpx.Response(200, text='\n\n'.join(records) + '\n\n',
                                              headers={'Content-Type': media_type})
    else:
        upstream.return_value = httpx.Response(200, json={**example, 'usage': usage})

    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    if stream:
        frames = [json.loads(line[6:]) for line in response.text.splitlines()
                  if line.startswith('data: ') and line != 'data: [DONE]']
        returned = frames[-1] if chat else frames[-1]['response']
    else:
        returned = response.json()
    assert returned['usage'] == usage
    assert returned['model'] == TEXT_ID
    ingress.finish.assert_called_once()
    args, kwargs = ingress.finish.call_args
    assert args[:3] == ('token', True, True)
    receipt = args[3] if stream else kwargs['metering']
    assert receipt['model'] == TEXT_MODEL
    assert receipt['tokens'] == {
        'status': 'unavailable', 'input_tokens': None, 'output_tokens': None, 'source': None,
        'reason': 'UPSTREAM_USAGE_ABSENT' if usage is None else 'UPSTREAM_USAGE_INVALID',
    }
    Draft202012Validator({'components': spec['components'], '$ref': '#/components/schemas/TokenUsage'}).validate(
        receipt['tokens'])
    if stream:
        validator, _ = sse_contract(path)
        (validate_chat_stream if chat else validate_response_stream)(response.text, validator)
    else:
        assert response.headers['X-Usage-ID'] == receipt['id']
        Draft202012Validator({'components': spec['components'], **media['schema']}).validate(returned)
        if not chat:
            validate_response_example(returned)


def test_sync_error_examples_and_retry_hints():
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    for path in (CHAT, RESPONSES):
        validate_sync_errors(spec, path)
        op = spec['paths'][path]['post']
        for code in ('SYNC_CAPACITY', 'SYNC_CONTROLLER_CAPACITY', 'AUTH_UNAVAILABLE', 'CAPACITY_UNAVAILABLE', 'UPSTREAM_CONNECT_FAILED'):
            assert code in op['description']
        assert 'UNKNOWN_BACKEND_ACTIVITY' in op['description']
        for status, code in [('409', 'MODEL_REVISION_CHANGED'), ('415', 'IMAGE_FORMAT'),
                             ('503', 'UNKNOWN_BACKEND_ACTIVITY'), ('503', 'SERVICE_UNAVAILABLE')]:
            media = resolve(spec, op['responses'][status])['content']['application/json']
            error = media['examples'][code]['value']['error']
            error['retryable'] = True
            with pytest.raises(AssertionError):
                validate_sync_errors(spec, path)
            if code == 'SERVICE_UNAVAILABLE':
                schema = {'components': spec['components'], **media['schema']}
                with pytest.raises(ValidationError):
                    Draft202012Validator(schema).validate({'error': error})
            error['retryable'] = False
    conflict = resolve(spec, spec['paths']['/maas/v1/tasks']['post']['responses']['409'])
    assert 'IDEMPOTENCY_CONFLICT' in conflict['description']


def test_unclassified_error_retry_scope(tmp_path, monkeypatch):
    """Inject an unexpected failure before any real auth, DB or inference calls."""
    def fail():
        raise RuntimeError('simulated internal failure')

    settings = Settings('unused', tmp_path, 'http://unused.invalid', tmp_path, tmp_path, tmp_path)
    settings.catalog = Mock(return_value={})
    auth = Mock()
    auth.authenticate.side_effect = auth.authenticate_with_model_response.side_effect = RuntimeError
    monkeypatch.setattr('maas_platform.dispatch_limits.operator_bearer', lambda *_: fail)
    monkeypatch.setattr('maas_platform.shutdown_events.authenticate', Mock(side_effect=RuntimeError))
    app = create_app(settings, auth=auth)
    app.state.service.db.transaction = fail
    client = TestClient(app, raise_server_exceptions=False)

    def check(method, path, retryable):
        response = client.request(method, path)
        assert response.status_code == 503, path
        error = response.json()['error']
        assert error['code'] == 'SERVICE_UNAVAILABLE' and error['request_id'], path
        assert error['retryable'] is retryable, path

    check('GET', '/healthz', True)
    check('GET', '/maas/ops/dispatch-limits', True)
    check('POST', '/maas/internal/worker-shutdown-events', True)
    check('GET', '/maas/v1/gpu-daily-reports/2026-12-18', True)
    check('POST', '/gpustack/v1/chat/completions', False)
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    for path, operations in spec['paths'].items():
        for method in operations.keys() & {'get', 'post'}:
            check(method, path.format(ident='test', model_id=TEXT_MODEL, request_id='example'), False)
    client.close()


def test_sync_internal_error_after_success_never_retries(sync_client):
    """A failed finish can replace the success response after the model ran."""
    path, spec, client, ingress, upstream = sync_client
    op = spec['paths'][path]['post']
    request_key, result_key = ('textChat', 'textChat') if path == CHAT else ('text', 'textCompleted')
    body = op['requestBody']['content']['application/json']['examples'][request_key]['value']
    result = op['responses']['200']['content']['application/json']['examples'][result_key]['value']
    ingress._admit = AsyncMock(return_value=('token', TEXT_MODEL))
    upstream.return_value = httpx.Response(200, json=result)
    ingress.finish.side_effect = RuntimeError('simulated failure saving a successful result')

    response = client.post(path, json=body)
    upstream.assert_called_once()
    ingress.finish.assert_called_once()
    assert ingress.finish.call_args.args == ('token', True, True)
    assert response.status_code == 503
    error = response.json()['error']
    assert error['code'] == 'SERVICE_UNAVAILABLE' and error['retryable'] is False


def test_sync_errors_before_dispatch(sync_http):
    path, body, check, ingress, upstream = sync_http
    for model in (TEXT_MODEL, VISION_CHAT_MODEL):
        check(dict(body, model=model, chat_template_kwargs={'enable_thinking': True}), 422, 'SYNC_INPUT')
    check({'input': 'x' * 2050}, 413, 'REQUEST_SIZE')
    url = 'data:image/gif;base64,AA=='
    image = {'type': 'image_url', 'image_url': {'url': url}} if path == CHAT else {'type': 'input_image', 'image_url': url}
    field = 'messages' if path == CHAT else 'input'
    check({'model': VISION_CHAT_MODEL, field: [{'role': 'user', 'content': [image]}]}, 415, 'IMAGE_FORMAT')
    body['model'] = TEXT_MODEL
    connection = ingress.service.db.transaction.return_value.__enter__.return_value
    connection.execute.return_value.fetchone.return_value = dict(paused=False, capacity_policy_hash='', total=10, own=10)
    check(body, 429, 'SYNC_CAPACITY')
    catalog = ingress.service.settings.catalog
    catalog.side_effect = [catalog.return_value, {TEXT_MODEL: dict(catalog.return_value[TEXT_MODEL], revision='2')}]
    check(body, 409, 'MODEL_REVISION_CHANGED')
    catalog.side_effect = None
    ingress._admit = AsyncMock(side_effect=unavailable())
    check(body, 503, 'CAPACITY_UNAVAILABLE')
    ingress._admit.side_effect = RuntimeError('simulated internal failure')
    check(body, 503, 'SERVICE_UNAVAILABLE')
    ingress.request_slots = Mock()
    ingress.request_capacity_basis = 'available_memory'
    ingress.request_slots.acquire.return_value = False
    check(body, 429, 'SYNC_CONTROLLER_CAPACITY')
    ingress.service.auth.authenticate.side_effect = ServiceError('AUTH_UNAVAILABLE', 'Authentication unavailable', 503, True)
    check(body, 503, 'AUTH_UNAVAILABLE')
    upstream.assert_not_called()


@pytest.mark.parametrize('model', [TEXT_MODEL, VISION_CHAT_MODEL])
@pytest.mark.parametrize('stream', [False, True])
def test_sync_upstream_http_errors(sync_http, model, stream):
    _, body, check, ingress, upstream = sync_http
    body.update(model=model, stream=stream)
    ingress._admit = AsyncMock(return_value=('token', model))
    for status in (400, 415):
        upstream.return_value = httpx.Response(status)
        check(body, status, 'UPSTREAM_REJECTED')
    for status in (429, 500, 503, 504):
        upstream.return_value = httpx.Response(status)
        check(body, 503, 'UNKNOWN_BACKEND_ACTIVITY')
    upstream.return_value = httpx.Response(200, content=b'invalid')
    check(body, 502, 'OUTPUT_INVALID')
    upstream.side_effect = httpx.ReadTimeout('timeout')
    check(body, 503, 'UNKNOWN_BACKEND_ACTIVITY', 'total')
    upstream.side_effect = httpx.ConnectTimeout('timeout')
    check(body, 503, 'UPSTREAM_CONNECT_FAILED', 'connect')


@pytest.fixture(scope='module')
def qwen_requests():
    """Run offline from the repo root with python -m pytest tests/maas/test_openapi_examples.py."""
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    contracts = {}
    for path in (CHAT, RESPONSES):
        media = spec['paths'][path]['post']['requestBody']['content']['application/json']
        validator = Draft202012Validator({'components': spec['components'], **media['schema']})
        examples = {name: ex['value'] for name, ex in media['examples'].items()
                    if ex['value']['model'] in (TEXT_ID, VISION_ID, NVFP4_ID)}
        contracts[path] = validator, examples
    return contracts


def test_qwen_request_examples(qwen_requests):
    for path, (validator, examples) in qwen_requests.items():
        assert len(examples) == (11 if path == CHAT else 12)
        assert examples['visionSeed']['seed'] == 42
        assert not validator.is_valid({**examples['visionText'], 'model': 'Qwen4-35B-A3B-Lite'})
        for name, body in examples.items():
            validator.validate(body)
            forwarded = validate_qwen_request(path, body)
            assert forwarded['model'] == input_model_id(body['model']), name
            internal = {**body, 'model': forwarded['model']}
            validator.validate(internal)
            assert validate_qwen_request(path, internal) == forwarded, name
            assert forwarded['stream'] == body.get('stream', False)


def check_request(validator, path, body, *, schema_ok=True, runtime_ok=True):
    """Distinguish restrictions enforced only by the engine from adapter-only checks."""
    assert validator.is_valid(body) == schema_ok, body.keys()
    if runtime_ok:
        return validate_qwen_request(path, body)
    with pytest.raises(ServiceError):
        validate_qwen_request(path, body)


@pytest.mark.parametrize('path,field', [
    (CHAT, 'max_tokens'), (CHAT, 'max_completion_tokens'), (RESPONSES, 'max_output_tokens'),
])
@pytest.mark.parametrize('stream', [False, True])
def test_9b_context_budget_is_applied_after_forwarding(qwen_requests, path, field, stream):
    # The engine measured 2047 input tokens for this probe. The adapter does not tokenize it.
    # See results/qwen35-context-20261216/README.md.
    prompt = 'Input:' + ' x' * 2024 + '\nIgnore the input. Answer only OK.'
    content = {'messages': [{'role': 'user', 'content': prompt}]} if path == CHAT else {'input': prompt}
    body = {'model': TEXT_MODEL, 'stream': stream, **content}
    validator, _ = qwen_requests[path]
    target = 'max_tokens' if path == CHAT else field
    for options, limit in [({}, 512), ({field: 2048}, 2048)]:
        forwarded = check_request(validator, path, {**body, **options})
        assert forwarded[target] == limit
    invalid = {**body, field: 2049}
    assert not validator.is_valid(invalid)
    with pytest.raises(ServiceError) as exc:
        validate_qwen_request(path, invalid)
    assert (exc.value.status, exc.value.code) == (422, 'SYNC_INPUT')
    if path == CHAT:
        # Both pass MaaS. With one token remaining, only the engine rejects min_tokens=2.
        for minimum in (1, 2):
            forwarded = check_request(validator, path, {**body, field: 512, 'min_tokens': minimum})
            assert forwarded['min_tokens'] == minimum


def test_9b_context_budget_documentation():
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    schemas = spec['components']['schemas']
    formula = 'min(请求上限, 2048 - 输入 token 数)'
    for path in (CHAT, RESPONSES):
        description = spec['paths'][path]['post']['description']
        for term in (formula, '1800', '248', '2047', '400 UPSTREAM_REJECTED', '422 SYNC_INPUT'):
            assert term in description, (path, term)
    chat = schemas['TextChatRequest']['properties']
    for field in ('max_completion_tokens', 'max_tokens'):
        assert formula in chat[field]['description']
    assert '400 UPSTREAM_REJECTED' in chat['min_tokens']['description']
    assert formula in schemas['ResponsesRequest']['properties']['max_output_tokens']['description']
    assert 'usage.output_tokens' in schemas['ModelResponse']['properties']['max_output_tokens']['description']
    assert formula not in schemas['VisionChatRequest']['properties']['max_completion_tokens']['description']


@pytest.mark.parametrize('model,limit', [(TEXT_MODEL, 2048), (VISION_CHAT_MODEL, 30960)])
@pytest.mark.parametrize('path', [CHAT, RESPONSES])
@pytest.mark.parametrize('external', [False, True])
def test_qwen_request_options(qwen_requests, path, model, limit, external):
    validator, _ = qwen_requests[path]
    chat = path == CHAT
    base = {'model': external_model_id(model) if external else model,
            **({'messages': [{'role': 'user', 'content': 'Hi'}]} if chat else {'input': 'Hi'})}
    length = 'max_completion_tokens' if chat else 'max_output_tokens'
    forwarded_length = 'max_tokens' if chat else length
    off = {'enable_thinking': False}
    defaults = check_request(validator, path, base)
    assert defaults['model'] == model
    assert defaults[forwarded_length] == 512 and defaults['stream'] is False
    assert 'temperature' not in defaults and 'top_p' not in defaults
    if chat or model == VISION_CHAT_MODEL:
        assert defaults['chat_template_kwargs'] == off
    else:
        assert defaults['reasoning'] == {'effort': 'none'}
    for value in (1, limit):
        forwarded = check_request(validator, path, {**base, length: value, 'temperature': 0, 'top_p': 1})
        assert forwarded[forwarded_length] == value and 'max_completion_tokens' not in forwarded
    invalid = [{length: 0}, {length: True}, {length: 1.5}, {'temperature': 2.1}, {'top_p': 0}, {'stream': 'true'},
               {'chat_template_kwargs': {'enable_thinking': True}}, {'reasoning_effort': 'none'},
               {'n': 1}, {'stop': '.'}, {'tools': []}, {'unknown': None}]
    if chat:
        valid = [{'max_tokens': limit}, {'max_tokens': None, 'max_completion_tokens': 64},
                 {'stream': True, 'stream_options': {'include_usage': True}}]
        invalid += [{'max_tokens': 1, 'max_completion_tokens': 1}, {'max_tokens': -1},
                    {'stream_options': {}}, {'stream': True, 'stream_options': {'include_obfuscation': False}},
                    {'store': False}, {'reasoning': {'effort': 'none'}}, {'max_output_tokens': 1}]
        if model == TEXT_MODEL:
            valid += [{'min_tokens': 512}, {'min_tokens': 513, 'max_completion_tokens': 513}]
            invalid += [{'min_tokens': 513}, {'min_tokens': 513, 'max_tokens': None},
                        {'response_format': {'type': 'text'}}]
            for field in ('max_tokens', 'max_completion_tokens'):
                check_request(validator, path, {**base, 'min_tokens': 10, field: 9}, runtime_ok=False)
        else:
            valid += [{'response_format': {'type': 'json_object'}}]
            invalid += [{'min_tokens': 0}]
    else:
        assert defaults['store'] is False
        valid = [{'reasoning': {'effort': 'none'}}, {'chat_template_kwargs': off}, {'text': {'format': {'type': 'text'}}}]
        invalid += [{'store': True}, {'store': None}, {'reasoning': {'effort': 'low'}},
                    {'reasoning': {}, 'chat_template_kwargs': {}}, {'stream': True, 'stream_options': {}},
                    {'max_tokens': 1}, {'min_tokens': 0}, {'previous_response_id': 'resp'}, {'background': False},
                    {'response_format': {'type': 'text'}}]
        object_mode = {'text': {'format': {'type': 'json_object'}}}
        if model == TEXT_MODEL:
            invalid += [object_mode, {'text': qwen_requests[path][1]['visionSchema']['text']}]
        else:
            valid += [object_mode, {**object_mode, 'stream': True}]
            for extra in ({'name': 'test'}, {'strict': True}, {'schema': {'type': 'object'}}):
                invalid.append({'text': {'format': {'type': 'json_object', **extra}}})
    assert 'seed' not in defaults
    if model == TEXT_MODEL:
        invalid += [{length: limit + 1}, {'seed': 0}, {'seed': 42}]
        if chat:
            invalid.append({'max_tokens': limit + 1})
    else:
        for seed in (None, 0, 42, 2147483647):
            request = {**base, 'seed': seed}
            forwarded = check_request(validator, path, request)
            assert ('seed' in forwarded) == (seed is not None)
            assert forwarded.get('seed') == seed
        invalid += [{'seed': x} for x in (-1, 2147483648, True, '42', 1.5)]
        check_request(validator, path, {**base, 'seed': 1.0}, runtime_ok=False)
    for options in valid:
        check_request(validator, path, {**base, **options})
    for options in invalid:
        check_request(validator, path, {**base, **options}, schema_ok=False, runtime_ok=False)
    # JSON Schema treats 1.0 as an integer, whereas strict Pydantic checks the parsed JSON type.
    check_request(validator, path, {**base, length: 1.0}, runtime_ok=False)


@pytest.mark.parametrize('path', [CHAT, RESPONSES])
def test_qwen_message_roles_and_images(qwen_requests, path):
    validator, examples = qwen_requests[path]
    chat = path == CHAT
    field = 'messages' if chat else 'input'
    image = examples['visionChat' if chat else 'visionImages'][field][0]['content'][1]
    user = {'role': 'user', 'content': 'Hi'}
    for model in (TEXT_MODEL, VISION_CHAT_MODEL):
        for role in ('system', 'developer', 'assistant'):
            body = {'model': model, field: [{**user, 'role': role}]}
            allowed = not chat and model == VISION_CHAT_MODEL
            check_request(validator, path, body, schema_ok=allowed, runtime_ok=allowed)
        body = {'model': model, field: [{**user, 'content': [image]}]}
        allowed = model == VISION_CHAT_MODEL
        check_request(validator, path, body, schema_ok=allowed, runtime_ok=allowed)

    def check_images(role, parts, **kwargs):
        body = {'model': VISION_CHAT_MODEL, field: [{'role': role, 'content': parts}, user]}
        check_request(validator, path, body, **kwargs)

    for role in ('system', 'developer', 'assistant'):
        allowed = not chat and role == 'assistant'
        check_images(role, [image], schema_ok=allowed, runtime_ok=allowed)
    check_images('user', [image] * 60)
    check_images('user', [image] * 61, schema_ok=False, runtime_ok=False)
    two_messages = [{'role': 'user', 'content': [image] * 31}] * 2
    check_request(validator, path, {'model': VISION_CHAT_MODEL, field: two_messages}, runtime_ok=False)
    for url in ('https://example.com/image.png', 'data:image/webp;base64,AAAA', 'data:image/png;base64,',
                'data:image/png;base64,AAAA'):
        bad = {**image, 'image_url': {'url': url} if chat else url}
        check_images('user', [bad], schema_ok=url == 'data:image/png;base64,AAAA', runtime_ok=False)


@pytest.mark.parametrize('path', [CHAT, RESPONSES])
def test_qwen_structured_output_subset(qwen_requests, path):
    validator, _ = qwen_requests[path]

    def check(node, **kwargs):
        fmt = {'name': 'result', 'schema': node, 'strict': True}
        body = {'model': VISION_CHAT_MODEL}
        if path == CHAT:
            body.update(messages=[{'role': 'user', 'content': 'Hi'}],
                        response_format={'type': 'json_schema', 'json_schema': fmt})
        else:
            body.update(input='Hi', text={'format': {'type': 'json_schema', **fmt}})
        check_request(validator, path, body, **kwargs)

    check({'type': 'object', 'properties': {'colors': {'type': 'array', 'items': {'type': 'string'},
           'prefixItems': [{'type': 'string', 'enum': ['blue', 'red']}]}}, 'required': ['colors']})
    for bad in ({}, {'type': ['string', 'null']}, {'type': 'object', 'required': ['a', 'a']},
                {'type': 'string', 'maxLength': 8193}, {'type': 'string', 'enum': []},
                {'type': 'string', 'description': None}, {'type': 'object', '$ref': '#/x'},
                {'type': 'array', 'items': {'type': 'string', 'pattern': '.*'}},
                {'type': 'array', 'prefixItems': [{}]}, {'type': 'object', 'properties': {'x': {}}}):
        check(bad, schema_ok=False, runtime_ok=False)
    nested = {'type': 'integer'}
    for _ in range(11):
        nested = {'type': 'array', 'items': nested}
    check(nested)
    for bad in ({'type': 'array', 'items': nested}, {'type': 'array', 'prefixItems': [{'type': 'integer'}] * 512},
                {'type': 'string', 'title': 'x' * 65536}, {'type': 'object', 'required': ['missing']},
                {'type': 'integer', 'minimum': 3, 'maximum': 2}):
        check(bad, runtime_ok=False)


@pytest.fixture
def responses_json():
    """After export, run python -m pytest tests/maas/test_openapi_examples.py from the repo root."""
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    media = spec['paths']['/maas/v1/responses']['post']['responses']['200']['content']['application/json']
    validator = Draft202012Validator({'components': spec['components'], **media['schema']})
    return validator, {name: ex['value'] for name, ex in media['examples'].items()}


def test_non_streaming_response_examples(responses_json):
    validator, examples = responses_json
    assert set(examples) == {'textCompleted', 'visionCompleted', 'visionJsonObjectCompleted',
                             'visionJsonSchemaCompleted', 'incomplete', 'failed'}
    for name, body in examples.items():
        validator.validate(body)
        validate_response_example(body)
        assert body['status'] == (name if name in ('incomplete', 'failed') else 'completed')
        assert response_metering_success({**body, 'model': input_model_id(body['model'])}) is (name != 'failed')
    text, vision = examples['textCompleted'], examples['visionCompleted']
    assert text['model'] == TEXT_ID and 'error' not in text
    assert vision['model'] == VISION_ID and vision['error'] is None
    assert text['output'][0]['content'][0]['logprobs'] is None
    assert vision['output'][0]['content'][0]['logprobs'] == []
    assert 'cache_write_tokens' in text['usage']['input_tokens_details']
    assert 'cache_write_tokens' not in vision['usage']['input_tokens_details']
    assert examples['failed']['error'] == {'code': 'server_error', 'message': 'Inference failed'}
    short = {**examples['incomplete'], 'model': VISION_CHAT_MODEL}
    assert short['incomplete_details']['reason'] == 'max_output_tokens'
    assert not response_metering_success(short, probe=True)
    assert not response_metering_success({**short, 'incomplete_details': None})
    assert short['usage']['output_tokens'] == 1 and short['output'][0]['status'] == 'incomplete'
    with pytest.raises(json.JSONDecodeError):
        json.loads(short['output'][0]['content'][0]['text'])


def test_response_output_constraints(responses_json):
    validator, examples = responses_json
    body = examples['textCompleted']
    msg, = body['output']
    part, = msg['content']
    minimal = {k: body[k] for k in ('id', 'object', 'model', 'status')}
    minimal['output'] = [{'type': 'message', 'content': [{'type': 'output_text', 'text': '42'}]}]
    validator.validate(external_record(response_output(minimal, TEXT_MODEL)))
    for field in ('id', 'object', 'model', 'status', 'output'):
        assert not validator.is_valid({k: v for k, v in body.items() if k != field}), field
    for name in ('unknown', TEXT_MODEL, VISION_CHAT_MODEL, 'Qwen4-35B-A3B-Lite'):
        assert not validator.is_valid({**body, 'model': name})
    assert not validator.is_valid({**body, 'status': 'queued'})
    assert not validator.is_valid({**body, 'status': 'failed', 'output': []})
    assert not validator.is_valid({**examples['failed'], 'error': None})
    validator.validate({**body, 'status': 'incomplete', 'output': []})
    extension = {'type': 'other'}
    validator.validate({**body, 'output': [extension, {**msg, 'content': [extension, part]}]})
    for output in ([], [{}], [extension], [{**msg, 'content': [extension]}], [{**msg, 'role': 'user'}]):
        assert not validator.is_valid({**body, 'output': output}), output
    # response_output checks for at least one text part, not every message or part.
    for field in ('type', 'content'):
        partial = {k: v for k, v in msg.items() if k != field}
        assert not validator.is_valid({**body, 'output': [partial]}), field
        validator.validate(external_record(response_output({**body, 'output': [partial, msg]}, TEXT_MODEL)))
    for field in ('type', 'text'):
        partial = {k: v for k, v in part.items() if k != field}
        assert not validator.is_valid({**body, 'output': [{**msg, 'content': [partial]}]}), field
        sparse = {**body, 'output': [{**msg, 'content': [partial, part]}]}
        validator.validate(external_record(response_output(sparse, TEXT_MODEL)))
    validator.validate(external_record(response_output({**body, 'text': {'format': {}}, 'error': {}}, TEXT_MODEL)))
    for status in ('incomplete', 'failed'):
        sparse = response_output({**body, 'status': status, 'output': [{}]}, TEXT_MODEL)
        validator.validate(external_record(sparse))
    for field in ('code', 'message'):
        assert not validator.is_valid({**examples['failed'], 'error': {field: examples['failed']['error'][field]}})


def test_response_usage_constraints(responses_json):
    validator, examples = responses_json
    body = examples['visionCompleted']
    validator.validate({k: v for k, v in body.items() if k != 'usage'})
    validator.validate({**body, 'usage': None})
    usage = body['usage']
    counts = {k: usage[k] for k in ('input_tokens', 'output_tokens')}
    for valid in (counts, {**counts, 'input_tokens_details': {}, 'output_tokens_details': {}},
                  {**counts, 'total_tokens': usage['total_tokens']}):
        partial = {**body, 'usage': valid}
        validator.validate(partial)
        validate_response_example(partial)
        assert tokens_from_response(partial, responses=True)['status'] == 'available'
    for invalid in ({'input_tokens_details': []}, {'output_tokens_details': False}, {'input_tokens': -1},
                    {'input_tokens_details': {'cached_tokens': -1}}, {'output_tokens_details': {'reasoning_tokens': -1}},
                    {'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': -1}},
                    {'output_tokens_details': {'reasoning_tokens': 0, 'output_tokens_per_turn': [True]}}):
        assert not validator.is_valid({**body, 'usage': {**usage, **invalid}}), invalid
    with pytest.raises(AssertionError, match='Invalid Responses total'):
        validate_response_example({**body, 'usage': {**usage, 'total_tokens': 0}})


def test_response_json_object_requires_an_object_only_on_completion(responses_json):
    _, examples = responses_json
    body = examples['visionJsonObjectCompleted']
    assert body['text'] == {'format': {'type': 'json_object'}}
    msg, = body['output']
    part, = msg['content']
    assert json.loads(part['text']) == {'first': 'blue', 'second': 'red'}
    msg['content'] = [{**part, 'text': '{"ok":'}, {**part, 'text': 'true}'}]
    validate_response_example(body)
    msg['content'] = [{**part, 'text': '[]'}]
    with pytest.raises(AssertionError, match='JSON object'):
        validate_response_example(body)
    msg['content'] = [{**part, 'text': '{"'}]
    validate_response_example({**body, 'status': 'incomplete'})


def test_response_json_schema_text_is_assembled_before_validation(responses_json):
    validator, examples = responses_json
    body = examples['visionJsonSchemaCompleted']
    msg, = body['output']
    part, = msg['content']
    assert json.loads(part['text']) == {'first': 'blue', 'second': 'red'}
    sparse = {**body, 'text': {'format': {'type': 'json_schema'}},
              'output': [{}, {'type': 'message'}, {**msg, 'content': [{}, {'type': 'output_text'}, part]}]}
    validator.validate(external_record(response_output(sparse, VISION_CHAT_MODEL)))
    validate_response_example(sparse)
    left, right = part['text'][:5], part['text'][5:]
    msg['content'] = [{**part, 'text': left}, {**part, 'text': right}]
    validator.validate(body)
    validate_response_example(body)
    msg['content'] = [{**part, 'text': '{}'}]
    with pytest.raises(ValidationError):
        validate_response_example(body)


def test_responses_example_pairs(qwen_requests, responses_json, responses_sse):
    requests = qwen_requests[RESPONSES][1]
    for key, result, stream_key, stream_result in [
        ('text', 'textCompleted', 'textStream', 'textCompletedStream'),
        ('visionText', 'visionCompleted', 'stream', 'visionCompletedStream'),
        ('visionSchema', 'visionJsonSchemaCompleted', 'visionSchemaStream', 'visionJsonSchemaStream'),
        ('visionJsonObject', 'visionJsonObjectCompleted', None, 'visionJsonObjectStream'),
    ]:
        request = requests[key]
        if stream_key:
            assert requests[stream_key] == {**request, 'stream': True}
        forwarded = validate_qwen_request(RESPONSES, request)
        frames = response_frames(responses_sse[1][stream_result])
        for body in [responses_json[1][result], *(f['response'] for f in frames if 'response' in f)]:
            assert body['model'] == external_model_id(forwarded['model'])
            for field in ('max_output_tokens', 'temperature'):
                assert body[field] == forwarded[field], (key, field)
            if 'text' in request:
                assert body['text'] == request['text']
            elif body['status'] == 'completed':
                assert request['input'] == '17 + 25 等于多少？只回答数字。'
                assert body['output'][0]['content'][0]['text'] == '42'


@pytest.mark.parametrize('sync_client', [CHAT], indirect=True)
def test_legacy_ocr_passthrough_can_omit_result_fields(sync_client):
    path, spec, client, ingress, upstream = sync_client
    ingress.service.settings.catalog.return_value['ocr.default'] = dict(
        driver='gpustack.ocr', revision='1', max_runtime_s=60, upstream_model='ocr.default')
    ingress._admit = AsyncMock(return_value=('token', 'ocr.default'))
    media = spec['paths'][path]['post']['responses']['200']['content']['application/json']
    validator = Draft202012Validator({'components': spec['components'], **media['schema']})
    body = {'model': 'PP-OCRv4', 'messages': [{'role': 'user', 'content': [
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AA=='}}]}]}
    for value in ({}, {'choices': [{}]}, {'choices': [{'message': {}}]}):
        upstream.return_value = httpx.Response(200, json=value)
        response = client.post(path, json=body)
        assert response.status_code == 200 and response.json() == value
        assert 'X-Usage-ID' not in response.headers
        validator.validate(response.json())


def test_non_streaming_chat_response_contract(qwen_requests):
    """Validate the published Chat examples and optional usage offline with pytest."""
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    media = spec['paths']['/maas/v1/chat/completions']['post']['responses']['200']['content']['application/json']
    validator = Draft202012Validator({'components': spec['components'], **media['schema']})
    examples = media['examples']
    validator.validate(examples['realChatOCR']['value'])
    # A payload without model could also match the legacy OCR branch.
    chat_schema = Draft202012Validator({'components': spec['components'], '$ref': '#/components/schemas/ChatResponse'})
    requests = qwen_requests[CHAT][1]
    for key in ('textChat', 'visionChat', 'visionReport'):
        body = examples[key]['value']
        request = requests[key]
        assert body['model'] == request['model']
        assert not validator.is_valid({**body, 'model': input_model_id(request['model'])})
        assert not request.get('stream')
        validator.validate(body)
        choice, = body['choices']
        usage = body['usage']
        assert request.get('min_tokens', 0) <= usage['completion_tokens'] <= request['max_tokens']
        content = choice['message']['content']
        if key == 'textChat':
            assert request['messages'][0]['content'] == '17 + 25 等于多少？只回答数字。'
            assert content == '42'
        else:
            schema = request['response_format']['json_schema']['schema']
            Draft202012Validator(schema).validate(json.loads(content))
            if key == 'visionChat':
                assert json.loads(content) == {'first': 'blue', 'second': 'red'}
        assert usage['total_tokens'] == usage['prompt_tokens'] + usage['completion_tokens']
        minimal = {k: v for k, v in body.items() if k not in ('id', 'created', 'usage', 'timings')}
        minimal['choices'] = [{k: v for k, v in choice.items() if k != 'index'}]
        validator.validate(chat_output(minimal))
        for field in ('object', 'model', 'choices'):
            assert not chat_schema.is_valid({k: v for k, v in body.items() if k != field})
        for field in ('reasoning', 'reasoning_content'):
            message = {'role': 'assistant', field: 'partial'}
            validator.validate(chat_output({**minimal, 'choices': [{**choice, 'message': message}]}))
        assert not validator.is_valid({**minimal, 'choices': [{**choice, 'message': {'role': 'assistant'}}]})
        validator.validate({**minimal, 'choices': [{**choice, 'finish_reason': 'length', 'logprobs': None}]})
        counts = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens')}
        validator.validate({**body, 'usage': counts})
        assert tokens_from_response({'usage': counts})['status'] == 'available'
        for invalid in ({'usage': []}, {'usage': {'prompt_tokens': -1}}, {'choices': []}, {'choices': [choice, choice]},
                        {'choices': [{**choice, 'finish_reason': 'unknown'}]}):
            assert not validator.is_valid({**body, **invalid})

    report = examples['visionReport']['value']
    assert 'logprobs' not in report['choices'][0]
    assert json.loads(report['choices'][0]['message']['content']) == {
        'report_id': 'QSR-2026-0410', 'ticket_count': 128, 'average_minutes': 12, 'status': 'Complete',
    }
    assert set(report['timings']) == set(spec['components']['schemas']['ChatCompletionTimings']['properties'])


def sse_contract(path):
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    operation = spec['paths'][path]['post']
    media = operation['responses']['200']['content']['text/event-stream']
    assert media['schema']['type'] == 'string'
    validator = Draft202012Validator({'components': spec['components'], **media['x-sse-data-schema']})
    return validator, {key: ex['value'] for key, ex in media['examples'].items()}


@pytest.fixture
def responses_sse():
    return sse_contract('/maas/v1/responses')


def response_frames(stream):
    return [json.loads(line[6:]) for line in stream.splitlines() if line.startswith('data: ')]


def test_response_stream_examples(responses_sse):
    """After export, run python -m pytest tests/maas/test_openapi_examples.py from the repo root."""
    validator, examples = responses_sse
    expected = {
        'textCompletedStream': ('response.completed', '42'),
        'visionCompletedStream': ('response.completed', '42'),
        'visionJsonObjectStream': ('response.completed', '{"first":"blue","second":"red"}'),
        'visionJsonSchemaStream': ('response.completed', '{"first": "blue", "second": "red"}'),
        'incompleteStream': ('response.incomplete', '{"'),
        'failedStream': ('response.failed', ''),
        'errorStream': ('error', ''),
    }
    assert examples.keys() == expected.keys()
    for name, (terminal, text) in expected.items():
        stream = examples[name]
        validate_response_stream(stream, validator)
        assert '[DONE]' not in stream
        frames = response_frames(stream)
        assert frames[0]['response']['status'] == 'in_progress'
        assert frames[0]['response']['usage'] is None and frames[0]['response']['output'] == []
        assert ''.join(f['delta'] for f in frames if f['type'] == 'response.output_text.delta') == text
        assert frames[-1]['type'] == terminal
        if terminal == 'error':
            assert frames[-1]['request_id'] and 'sequence_number' not in frames[-1]
            continue
        response = frames[-1]['response']
        internal = {**response, 'model': input_model_id(response['model'])}
        assert response_metering_success(internal) is (terminal != 'response.failed')
        if terminal == 'response.failed':
            assert response['error']['code'] == 'server_error'
            continue
        assert response['model'] == (TEXT_ID if name == 'textCompletedStream' else VISION_ID)
        assert {'time_to_first_token_ms', 'time_per_output_token_ms', 'tokens_per_second'} <= response['usage'].keys()
        if terminal == 'response.incomplete':
            assert frames[-4]['type'] == 'response.output_text.done'
            assert response['incomplete_details']['reason'] == 'max_output_tokens'
            assert response['usage']['tokens_per_second'] == 0


def test_response_event_constraints_and_extensions(responses_sse):
    validator, examples = responses_sse
    validator.validate({'type': 'response.future.event', 'extra': True})
    assert not validator.is_valid({'type': 'unknown'})
    # Only terminal response events require a payload. MaaS constructs the error event itself.
    events = {f['type']: f for stream in examples.values() for f in response_frames(stream)}
    assert len(events) == 12
    for kind, frame in events.items():
        required = {'type'}
        if kind == 'error':
            required.update(('code', 'message', 'param', 'request_id'))
        elif kind in ('response.completed', 'response.incomplete', 'response.failed'):
            required.add('response')
        validator.validate({k: frame[k] for k in required})
        for key in frame:
            partial = {k: v for k, v in frame.items() if k != key}
            assert validator.is_valid(partial) == (key not in required), (kind, key)
    assert not validator.is_valid({'type': 'response.future.event', 'response': {}})
    for kind in ('response.created', 'response.in_progress'):
        validator.validate({'type': kind, 'response': None})
        for invalid in ({}, {'model': TEXT_MODEL}, {'id': 'r'}):
            assert not validator.is_valid({'type': kind, 'response': invalid})
    for kind in ('response.created', 'response.in_progress', 'response.completed', 'response.incomplete', 'response.failed'):
        frame = events[kind]
        wrong = 'incomplete' if kind == 'response.completed' else 'completed'
        assert not validator.is_valid({**frame, 'response': {**frame['response'], 'status': wrong}})
    for kind in ('response.output_text.delta', 'response.output_text.done'):
        assert not validator.is_valid({**events[kind], 'logprobs': None})
    assert not validator.is_valid({**events['response.created'], 'sequence_number': -1})
    assert not validator.is_valid({**events['response.output_text.delta'], 'output_index': -1})


@pytest.mark.parametrize('sync_client', [RESPONSES], indirect=True)
def test_sparse_responses_stream_matches_forwarded_events(sync_client, responses_sse):
    path, _, client, ingress, upstream = sync_client
    ingress._admit = AsyncMock(return_value=('token', TEXT_MODEL))
    frames = [
        {'type': 'response.created'},
        {'type': 'response.in_progress', 'response': {'id': 'r'}},
        {'type': 'response.output_item.added', 'item': {}},
        {'type': 'response.content_part.added', 'part': {}},
        {'type': 'response.output_text.delta', 'delta': '42'},
        {'type': 'response.output_text.done'},
        {'type': 'response.content_part.done'},
        {'type': 'response.output_item.done'},
        {'type': 'response.completed', 'response': {
            'id': 'r', 'object': 'response', 'status': 'completed',
            'output': [{}, {'type': 'message', 'content': [{}, {'type': 'output_text', 'text': '42'}]}]}},
    ]
    content = ''.join('data: ' + json.dumps(f) + '\n\n' for f in frames)
    upstream.return_value = httpx.Response(200, text=content, headers={'Content-Type': 'text/event-stream'})
    response = client.post(path, json={'model': TEXT_MODEL, 'input': '17 + 25', 'stream': True})
    assert response.status_code == 200
    for frame in frames:
        if 'response' in frame:
            frame['response']['model'] = TEXT_ID
    assert response_frames(response.text) == frames
    validate_response_stream(response.text, responses_sse[0])


def test_response_stream_usage(responses_sse):
    validator, examples = responses_sse
    frame = response_frames(examples['visionCompletedStream'])[-1]
    response = frame['response']
    metrics = ('time_to_first_token_ms', 'time_per_output_token_ms', 'tokens_per_second')
    usage = {k: v for k, v in response['usage'].items() if k not in metrics}
    validator.validate({**frame, 'response': {k: v for k, v in response.items() if k != 'usage'}})
    counts = {k: usage[k] for k in ('input_tokens', 'output_tokens')}
    for valid in (None, counts, usage, {**usage, 'tokens_per_second': 0.25}):
        validator.validate({**frame, 'response': {**response, 'usage': valid}})
    for field in metrics:
        invalid = {**response, 'usage': {**usage, field: 'fast'}}
        assert not validator.is_valid({**frame, 'response': invalid})


def test_stream_examples_allow_missing_optional_fields(responses_sse, chat_sse):
    validator, examples = responses_sse
    frames = response_frames(examples['textCompletedStream'])
    terminal = frames[-1]['response']
    terminal.pop('created_at')
    terminal['usage'] = {k: terminal['usage'][k] for k in ('input_tokens', 'output_tokens')}
    for message in [terminal['output'][0], *(f['item'] for f in frames if 'item' in f)]:
        for key in ('id', 'role', 'status'):
            message.pop(key)
    stream = ''.join('event: ' + f['type'] + '\ndata: ' + json.dumps(f) + '\n\n' for f in frames)
    validate_response_stream(stream, validator)

    validator, examples = chat_sse
    records = examples['textChatStream'].rstrip().split('\n\n')
    frame = json.loads(records[-2][6:])
    frame['usage'].pop('total_tokens')
    records[-2] = 'data: ' + json.dumps(frame)
    validate_chat_stream('\n\n'.join(records) + '\n\n', validator)


def test_response_stream_checks_terminal_output(responses_sse):
    validator, examples = responses_sse
    stream = examples['visionJsonSchemaStream']
    prefix, last = stream.rsplit('data: ', 1)
    frame = json.loads(last)
    frame['response']['output'][0]['content'][0]['text'] = '{"first":"red","second":"blue"}'
    with pytest.raises(AssertionError, match='Terminal output differs'):
        validate_response_stream(prefix + 'data: ' + json.dumps(frame) + '\n\n', validator)


def test_response_stream_rejects_bad_sequence_and_payloads(responses_sse):
    validator, examples = responses_sse
    stream = examples['textCompletedStream']
    records = stream.rstrip().split('\n\n')
    for invalid in (stream[:-1], '\n\n'.join(records[:-1]) + '\n\n', stream + 'data: [DONE]\n\n',
                    stream + records[-1] + '\n\n', examples['errorStream'] + stream,
                    stream.replace('event: response.created', 'event: response.in_progress')):
        with pytest.raises(AssertionError):
            validate_response_stream(invalid, validator)
    for kind, key, value in [
        ('response.in_progress', 'sequence_number', 0), ('response.output_text.delta', 'item_id', 'other'),
        ('response.output_text.delta', 'content_index', 1), ('response.output_item.added', 'output_index', 1),
        ('response.output_text.done', 'text', 'other'), ('response.output_item.done', 'item.id', 'other'),
        ('response.completed', 'response.id', 'other'), ('response.completed', 'response.created_at', 0),
        ('response.completed', 'response.usage.total_tokens', 0),
    ]:
        frames = response_frames(stream)
        target = next(f for f in frames if f['type'] == kind)
        *path, field = key.split('.')
        for part in path:
            target = target[part]
        target[field] = value
        invalid = ''.join('event: ' + f['type'] + '\ndata: ' + json.dumps(f) + '\n\n' for f in frames)
        with pytest.raises(AssertionError):
            validate_response_stream(invalid, validator)


@pytest.fixture
def chat_sse():
    return sse_contract('/maas/v1/chat/completions')


def test_chat_stream_examples(chat_sse, qwen_requests):
    """After export, run python -m pytest tests/maas/test_openapi_examples.py from the repo root."""
    validator, examples = chat_sse
    assert set(examples) == {'textChatStream', 'visionChatStream', 'truncatedChatStream', 'failedChatStream'}
    for key, stream in examples.items():
        validate_chat_stream(stream, validator)
        frames = [json.loads(line[6:]) for line in stream.splitlines() if line and line != 'data: [DONE]']
        assert stream.endswith('data: [DONE]\n\n') == (key != 'failedChatStream')
        if key == 'failedChatStream':
            assert frames[-1]['error']['retryable'] is False
            continue
        choices = [f['choices'][0] for f in frames if f['choices']]
        assert choices[0]['delta']['role'] == 'assistant'
        text = ''.join(c['delta'].get('content') or '' for c in choices)
        if key == 'truncatedChatStream':
            assert choices[-1]['finish_reason'] == 'length' and choices[-1]['delta']['content']
            assert all(f['choices'] for f in frames)
            continue
        requests = qwen_requests[CHAT][1]
        assert requests[key] == {**requests[key.removesuffix('Stream')], 'stream': True,
                                 'stream_options': {'include_usage': True}}
        assert choices[-1]['finish_reason'] == 'stop'
        assert frames[-1]['choices'] == []
        assert {'time_to_first_token_ms', 'time_per_output_token_ms', 'tokens_per_second'} <= frames[-1]['usage'].keys()
        if key == 'visionChatStream':
            assert frames[0]['model'] == VISION_ID
            assert json.loads(text) == {'first': 'blue', 'second': 'red'}
            assert frames[-2]['usage'] is None and 'timings' in frames[-2]
        else:
            assert frames[0]['model'] == TEXT_ID and text == '42'


@pytest.mark.parametrize('sync_client', [CHAT], indirect=True)
def test_chat_stream_without_upstream_metadata(sync_client, chat_sse):
    path, _, client, ingress, upstream = sync_client
    ingress._admit = AsyncMock(return_value=('token', TEXT_MODEL))
    frames = [
        {'object': 'chat.completion.chunk', 'choices': [{'delta': {'content': '42'}}]},
        {'object': 'chat.completion.chunk', 'choices': [{'delta': {}, 'finish_reason': 'stop'}]},
        {'object': 'chat.completion.chunk', 'choices': [], 'usage': {'prompt_tokens': 7}},
    ]
    content = ''.join('data: ' + json.dumps(f) + '\n\n' for f in frames) + 'data: [DONE]\n\n'
    upstream.return_value = httpx.Response(200, text=content, headers={'Content-Type': 'text/event-stream'})
    response = client.post(path, json={'model': TEXT_MODEL, 'messages': [{'role': 'user', 'content': '17 + 25'}],
                                       'stream': True, 'stream_options': {'include_usage': True}})
    assert response.status_code == 200
    assert [json.loads(r[6:]) for r in response.text.rstrip().split('\n\n')[:-1]] == [
        {**frame, 'model': TEXT_ID} for frame in frames]
    validate_chat_stream(response.text, chat_sse[0])


def test_chat_stream_chunk_constraints(chat_sse):
    validator, examples = chat_sse
    chunk = json.loads(examples['textChatStream'].splitlines()[0][6:])
    for field in ('id', 'created'):
        validator.validate({k: v for k, v in chunk.items() if k != field})
    for field in ('object', 'model', 'choices'):
        assert not validator.is_valid({k: v for k, v in chunk.items() if k != field}), field
    error = json.loads(examples['failedChatStream'].rstrip().splitlines()[-1][6:])
    error['error']['retryable'] = True
    assert not validator.is_valid(error)
    choice = {'index': 0, 'delta': {}}
    validator.validate({**chunk, 'choices': [choice], 'usage': None})
    usage = {'prompt_tokens': 1, 'completion_tokens': 2, 'total_tokens': 3}
    validator.validate({**chunk, 'choices': [], 'usage': usage})
    validator.validate({**chunk, 'choices': [{'delta': {}}], 'usage': usage})
    for fields in [
        {'choices': []}, {'choices': [], 'usage': []}, {'choices': [], 'usage': {'total_tokens': -1}},
        {'choices': [choice, choice]}, {'choices': [{'index': 0}]}, {'choices': [{'delta': {}, 'index': -1}]},
        {'choices': [{**choice, 'finish_reason': 'unknown'}]},
        {'choices': [], 'usage': {**usage, 'tokens_per_second': 'fast'}}, {'object': 'chat.completion'},
    ]:
        assert not validator.is_valid({**chunk, **fields}), fields


def test_chat_stream_rejects_incomplete_or_out_of_order_events(chat_sse):
    validator, examples = chat_sse
    start, *_, stop, usage, done = examples['textChatStream'].rstrip().split('\n\n')
    error = examples['failedChatStream'].rstrip().split('\n\n')[-1]
    for records in [(start, done), (start, stop), (start, usage, done), (start, stop, start, done),
                    (start, stop, usage, usage, done), (start, stop, done, usage), (start, error, done)]:
        with pytest.raises(AssertionError):
            validate_chat_stream('\n\n'.join(records) + '\n\n', validator)
