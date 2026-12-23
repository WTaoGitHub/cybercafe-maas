import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from threading import Event, get_ident

import httpx
from PIL import Image
import pytest

from maas_platform.errors import ServiceError
from maas_platform.metering import persist, receipt
from maas_platform.model_ids import PUBLIC_MODEL_IDS
from maas_platform.recovery import probe_registered_models
from maas_platform.responses_connector import VISION_CHAT_MODEL, VISION_MODELS, responses_input
from test_chat_integration import MODEL, ROUTE, CHAT, BODY, chat_env, apply_ready_capacity, completion, mock_upstream
from test_chat_stream_integration import Upstream, records, response
from test_integration import env, headers


PATH = '/maas/v1/responses'
REQUEST = {'model': MODEL, 'input': 'Reply with OK.'}
USAGE = {'input_tokens': 27, 'output_tokens': 3, 'total_tokens': 30,
         'input_tokens_details': {'cached_tokens': 2}, 'output_tokens_details': {'reasoning_tokens': 1}}
SCHEMA = {'type': 'json_schema', 'name': 'result', 'strict': True, 'schema': {
    'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok'], 'additionalProperties': False}}


def result(status='completed', usage=USAGE, text='OK'):
    return {'object': 'response', 'model': ROUTE, 'id': 'resp_test', 'status': status,
            'output': [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}],
            'usage': usage}


def event(kind, **data):
    return ('event: ' + kind + '\r\ndata: ' + json.dumps({'type': kind, **data}, ensure_ascii=False) + '\r\n\r\n').encode()


def reply(body, value):
    if not body['stream']:
        return httpx.Response(200, json=value)
    final = event('response.' + value['status'], response=value)
    first = event('response.created', response=result('in_progress'))
    delta = event('response.output_text.delta', delta=value['output'][0]['content'][0]['text'])
    return response(Upstream(first[:5], first[5:] + delta, final[:3], final[3:] + final))


@pytest.fixture
def models(chat_env):
    client, service = chat_env
    settings = service.settings
    catalog = json.loads(settings.catalog_file.read_text())
    policy = json.loads(settings.capacity_policy_file.read_text())
    bindings = json.loads(settings.bindings_file.read_text())
    for i, name in enumerate(VISION_MODELS, 12):
        catalog[name] = {'driver': 'gpustack.responses', 'upstream_model': f'vision-{i}',
                         'revision': 'r1', 'max_runtime_s': 10}
        policy['pools'][name] = {'cluster_id': 2, 'model_id': i, 'owner_principal_id': 1,
                                 'routes': {name: i + 100}, 'queue_limit': 1}
        bindings['credentials'][0]['models'].append(name)
    for file, obj in ((settings.catalog_file, catalog), (settings.capacity_policy_file, policy),
                      (settings.bindings_file, bindings)):
        file.write_text(json.dumps(obj))
    budget = apply_ready_capacity(service, {i: {'cluster_id': 2, 'owner_principal_id': 1, 'ready_replicas': 1}
                                            for i in (11, 12, 13)})
    assert budget['global'] == {'total': 3, 'sync_reserved': 3, 'async_limit': 0}
    service.pause(False)
    return client, service


def image():
    buf = BytesIO()
    Image.new('RGB', (128, 128), 'red').save(buf, format='JPEG')
    return {'type': 'input_image', 'image_url': 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()}


@pytest.mark.parametrize('path,payload', [(CHAT, BODY), (PATH, REQUEST)])
def test_slow_model_authorization_allows_health_check(models, monkeypatch, path, payload):
    client, service = models
    loop_thread = client.portal.call(get_ident)
    entered, release = Event(), Event()
    calls = []

    def watch(target, name):
        original = getattr(target, name)

        def checked(*args, **kwargs):
            calls.append((name, get_ident()))
            if name == 'authorize':
                entered.set()
                assert release.wait(3), 'health check stalled behind authorization'
            return original(*args, **kwargs)

        monkeypatch.setattr(target, name, checked)

    watch(service, 'model')
    watch(service.auth, 'authorize')
    watch(service.auth, 'key_for')
    mock_upstream(client, lambda _: completion() if path == CHAT else httpx.Response(200, json=result()))
    with ThreadPoolExecutor(1) as pool:
        request = pool.submit(client.post, path, headers=headers(), json={**payload, 'model': VISION_CHAT_MODEL})
        try:
            assert entered.wait(3)
            assert client.get('/healthz').status_code == 200
        finally:
            release.set()
        assert request.result().status_code == 200
    assert {name for name, _ in calls} == {'model', 'authorize', 'key_for'}
    assert not [name for name, thread in calls if thread == loop_thread]


def test_unlisted_model_remains_callable_only_when_authorized(models, monkeypatch):
    client, service = models
    unlisted = 'qwen4-35b-a3b-ud-iq4-xs'
    listed = 'qwen4-35b-a3b-ud-q4-k-xl'
    routes = [{'id': service.model(name)['upstream_model'], 'object': 'model',
               'created': 1700000000, 'owned_by': 'gpustack'} for name in (MODEL, listed, unlisted)]

    def auth(req):
        if req.url.path == '/v1/models':
            return httpx.Response(200, json={'object': 'list', 'data': routes})
        assert req.url.path == '/token-auth'
        return httpx.Response(200)

    monkeypatch.setattr(service.auth, 'client', httpx.Client(transport=httpx.MockTransport(auth)))
    listing = client.get('/maas/v1/models', headers=headers())
    assert listing.status_code == 200
    assert [item['id'] for item in listing.json()['data']] == [PUBLIC_MODEL_IDS[MODEL], PUBLIC_MODEL_IDS[listed]]

    sent = []

    def upstream(req):
        body = json.loads(req.content)
        sent.append(body['model'])
        return reply(body, result())

    mock_upstream(client, upstream)
    payload = {**REQUEST, 'model': unlisted}
    assert client.post(PATH, headers=headers('b'), json=payload).status_code == 403
    assert client.post(PATH, headers=headers(), json=payload).status_code == 200
    assert sent == [service.model(unlisted)['upstream_model']]


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('requested,name', [(m, m) for m in (MODEL, *VISION_MODELS)] +
                         [(PUBLIC_MODEL_IDS[m], m) for m in (MODEL, VISION_CHAT_MODEL)])
def test_authorized_default_thinking_and_receipt(models, stream, requested, name):
    client, service = models
    public = PUBLIC_MODEL_IDS.get(name, name)
    sent = []
    payload = {**REQUEST, 'model': requested, 'stream': stream}
    if name != MODEL:
        payload.update(input=[{'role': 'user', 'content': [{'type': 'input_text', 'text': 'Check.'}] + [image()] * 60}],
                       text={'format': SCHEMA}, max_output_tokens=8193 if name == VISION_CHAT_MODEL else 8192, seed=42)
        assert len(json.dumps(payload)) > 65536

    def upstream(req):
        assert req.url.path == '/v1/responses' and req.headers['authorization'] == headers()['Authorization']
        body = json.loads(req.content)
        sent.append(body)
        return reply(body, result(text='OK' if name == MODEL else '{"ok":true}'))

    mock_upstream(client, upstream)
    r = client.post(PATH, headers=headers(), json=payload)
    assert r.status_code == 200, r.text
    body, = sent
    assert body['model'] == service.model(name)['upstream_model']
    assert body['store'] is False and body['stream'] == stream and 'stream_options' not in body
    if name == MODEL:
        assert body['reasoning'] == {'effort': 'none'} and 'chat_template_kwargs' not in body
    else:
        assert body['chat_template_kwargs'] == {'enable_thinking': False}
        assert body['max_output_tokens'] == payload['max_output_tokens']
        assert body['input'] == payload['input'] and body['text'] == payload['text']
    if stream:
        assert 'x-usage-id' not in r.headers and r.headers['x-accel-buffering'] == 'no'
        assert '[DONE]' not in r.text and 'event: response.completed' in r.text
        created, delta, terminal = records(r)
        assert created['response']['model'] == public and delta['type'] == 'response.output_text.delta'
        value = terminal['response']
    else:
        value = r.json()
    assert value['model'] == public and value['usage'] == USAGE
    url = '/maas/v1/usages'
    usage, = client.get(url, headers=headers(), params={'source_type': 'sync', 'model': name}).json()['items']
    assert usage['model'] == public and usage['revision'] == service.model(name)['revision']
    assert not {'successful_images','successful_pages'} & usage.keys()
    assert usage['tokens'] == dict(status='available', source='upstream_reported', input_tokens=27,
                                   output_tokens=3, reason=None)
    if not stream:
        assert r.headers['x-usage-id'] == usage['id']
    assert client.get(url + '/' + usage['id'], headers=headers()).json() == usage
    assert client.get(url + '/' + usage['id'], headers=headers('b')).status_code == 404
    with service.db.transaction() as db:
        row = db.execute('SELECT receipt FROM ocr_usage_records WHERE id=%s', (usage['id'],)).fetchone()
        assert row['receipt'] == {**usage, 'model': name}


@pytest.mark.parametrize('name', [MODEL, VISION_CHAT_MODEL])
def test_external_ids_on_existing_receipts_and_cross_name_pagination(models, name):
    client, service = models
    public = PUBLIC_MODEL_IDS[name]
    url = '/maas/v1/usages'
    # The revision and generated text can contain the logical key. Only the model field changes.
    old = receipt('sync', 'previous', name, name + '-v1', tokens_only=True)
    with service.db.transaction() as db:
        persist(db, 'a', old)
    mock_upstream(client, lambda req: reply(json.loads(req.content), result(text=name)))
    r = client.post(PATH, headers=headers(), json={**REQUEST, 'model': public})
    assert r.json()['output'][0]['content'][0]['text'] == name
    first = client.get(url, headers=headers(), params={'model': name, 'limit': 1}).json()
    expected = {**old, 'model': public}
    assert first['items'] == [expected] and first['has_more']
    assert client.get(url + '/' + old['id'], headers=headers()).json() == expected
    second = client.get(url, headers=headers(), params={'model': public, 'cursor': first['next_cursor']}).json()
    current, = second['items']
    assert not second['has_more'] and current['id'] == r.headers['x-usage-id'] and current['model'] == public
    for spelling in (name, public):
        assert client.get(url, headers=headers(), params={'model': spelling}).json()['items'] == [expected, current]
    if name == VISION_CHAT_MODEL:
        assert client.get(url, headers=headers(), params={'model': 'Qwen4-35B-A3B-Lite'}).json()['items'] == []
    with service.db.transaction() as db:
        assert db.execute('SELECT receipt FROM ocr_usage_records WHERE id=%s', (old['id'],)).fetchone()['receipt'] == old


def test_rejections_before_admission(models):
    client, service = models
    mock_upstream(client, lambda _: pytest.fail('Rejected input reached GPUStack'))
    assert client.post(PATH, json=REQUEST).status_code == 401
    assert client.post(PATH, json=REQUEST, headers=headers('b')).status_code == 403
    assert client.post(PATH, json={**REQUEST, 'model': 'Qwen4-35B-A3B-Lite'}, headers=headers()).status_code == 404
    for name in (MODEL, VISION_CHAT_MODEL):
        denied = client.post(PATH, json={**REQUEST, 'model': PUBLIC_MODEL_IDS[name]}, headers=headers('b'))
        assert denied.status_code == 403
    assert client.post('/gpustack/v1/responses', json=REQUEST, headers=headers()).status_code == 404
    vision = VISION_MODELS[0]
    assert client.post(CHAT, json={**BODY, 'model': VISION_MODELS[1]}, headers=headers()).status_code == 422
    assert client.post('/maas/v1/tasks', json={'model': vision, 'input': {}},
                       headers=headers(idem='reject')).json()['error']['code'] == 'ASYNC_UNSUPPORTED'
    bad = [{'store': True}, {'background': True}, {'previous_response_id': 'resp_old'}, {'tools': []},
           {'max_output_tokens': 2049}, {'stream': 1}, {'text': {'format': SCHEMA}},
           {'input': [{'role': 'user', 'content': [image()]}]},
           {'model': vision, 'text': {'format': {**SCHEMA, 'schema': {'$ref': 'https://example.org'}}}},
           {'model': vision, 'input': [{'role': 'user', 'content': [image()] * 61}]},
           {'model': vision, 'input': [{'role': 'user', 'content': [{'type': 'input_image',
                                                                     'image_url': 'https://example.org/a.jpg'}]}]}]
    for fields in bad:
        r = client.post(PATH, json={**REQUEST, **fields}, headers=headers())
        assert r.status_code == 422 and r.json()['error']['type'] == 'invalid_request_error'
    with service.db.transaction() as db:
        assert not db.execute('SELECT 1 FROM sync_activity').fetchone()


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('truncated', [False, True])
def test_json_object_vision_responses(models, stream, truncated):
    client, _ = models
    fmt = {'format': {'type': 'json_object'}}
    messages = [{'role': 'assistant', 'content': [image()]},
                {'role': 'user', 'content': [{'type': 'input_text', 'text': 'Compare both in JSON.'}, image()]}]
    obj = result('incomplete' if truncated else 'completed', text='{"' if truncated else '{"ok":true}')
    obj['text'] = fmt
    if truncated:
        obj['incomplete_details'] = {'reason': 'max_output_tokens'}

    def upstream(req):
        body = json.loads(req.content)
        assert body['text'] == fmt and body['input'] == messages and body['stream'] == stream
        assert 'response_format' not in body
        return reply(body, obj)

    mock_upstream(client, upstream)
    payload = {'model': VISION_CHAT_MODEL, 'input': messages, 'stream': stream, 'text': fmt}
    r = client.post(PATH, json=payload, headers=headers())
    assert r.status_code == 200
    end = records(r)[-1]['response'] if stream else r.json()
    assert end == {**obj, 'model': PUBLIC_MODEL_IDS[VISION_CHAT_MODEL]}
    item, = client.get('/maas/v1/usages', headers=headers()).json()['items']
    assert item['tokens']['output_tokens'] == USAGE['output_tokens']
    assert r.headers.get('x-usage-id') == (None if stream else item['id'])


@pytest.mark.parametrize('stream', [False, True])
def test_json_object_restricted_to_public_vision_model(models, stream):
    client, service = models
    mock_upstream(client, lambda _: pytest.fail('Invalid format reached GPUStack'))
    for model in (MODEL, VISION_MODELS[1]):
        payload = {**REQUEST, 'model': model, 'stream': stream, 'text': {'format': {'type': 'json_object'}}}
        r = client.post(PATH, json=payload, headers=headers())
        assert r.status_code == 422 and r.json()['error']['param'] == 'text.format'
        assert VISION_CHAT_MODEL not in r.json()['error']['message']
    with service.db.transaction() as db:
        assert not db.execute('SELECT 1 FROM sync_activity').fetchone()


@pytest.mark.parametrize('stream', [False, True])
def test_message_roles_checked_before_admission(models, stream):
    client, service = models
    mock_upstream(client, lambda _: pytest.fail('Invalid roles reached GPUStack'))
    user = {'role': 'user', 'content': 'Hi'}
    cases = [(MODEL, [{'role': role, 'content': 'Hi'}]) for role in ('system', 'developer', 'assistant')]
    cases.extend((VISION_CHAT_MODEL, [user, {'role': role, 'content': [
        {'type': 'input_text', 'text': 'Hi'}, image()]}]) for role in ('system', 'developer'))
    for name, messages in cases:
        payload = {'model': name, 'input': messages, 'stream': stream}
        r = client.post(PATH, headers=headers(), json=payload)
        assert r.status_code == 422
        error = r.json()['error']
        assert (error['code'], error['param'], error['retryable']) == ('SYNC_INPUT', 'input', False)
    with service.db.transaction() as db:
        assert not db.execute('SELECT 1 FROM sync_activity').fetchone()
        assert not db.execute('SELECT 1 FROM ocr_usage_records').fetchone()


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('name', [MODEL, VISION_CHAT_MODEL])
@pytest.mark.parametrize('usage,reason', [
    ({'input_tokens': 2047, 'output_tokens': 1, 'total_tokens': 2048}, None),
    (None, 'UPSTREAM_USAGE_ABSENT'),
    ({**USAGE, 'total_tokens': 31}, 'UPSTREAM_USAGE_INVALID'),
])
def test_output_limit_records_one_success(models, stream, name, usage, reason, trace_rows):
    client, service = models
    # An incomplete structured output must remain truncated, even when metered.
    obj = result('incomplete', usage=usage, text='{"' if name == VISION_CHAT_MODEL else 'O')
    obj['incomplete_details'] = {'reason': 'max_output_tokens'}
    mock_upstream(client, lambda req: reply(json.loads(req.content), obj))
    payload = {**REQUEST, 'model': name, 'stream': stream, 'max_output_tokens': 512}
    if name == VISION_CHAT_MODEL:
        payload['text'] = {'format': SCHEMA}
        payload['max_output_tokens'] = 1
    r = client.post(PATH, json=payload, headers=headers())
    assert r.status_code == 200
    summary, = trace_rows('sync_settled')
    assert summary['terminal'] and summary['receipt'] == 'written' and summary['outcome'] == 'SUCCEEDED'
    assert summary['commit'] == 'ack' and summary['sync_state'] == 'COMPLETED'
    if stream:
        # reply() deliberately sends two terminal events. Only the first counts.
        _, _, terminal = records(r)
        assert terminal['type'] == 'response.incomplete' and 'x-usage-id' not in r.headers
        end = terminal['response']
    else:
        end = r.json()
    assert end == {**obj, 'model': PUBLIC_MODEL_IDS[name]}
    item, = client.get('/maas/v1/usages', headers=headers()).json()['items']
    if not stream:
        assert r.headers['x-usage-id'] == item['id']
    assert item['model'] == PUBLIC_MODEL_IDS[name] and item['status'] == 'final'
    if reason is None:
        assert item['tokens'] == dict(status='available', source='upstream_reported', input_tokens=2047,
                                      output_tokens=1, reason=None)
    else:
        assert item['tokens'] == dict(status='unavailable', source=None, input_tokens=None, output_tokens=None, reason=reason)
    with service.db.transaction() as db:
        activity, = db.execute('SELECT token,model,state,outcome FROM sync_activity').fetchall()
        assert activity == dict(token=item['source_id'], model=name, state='COMPLETED', outcome='SUCCEEDED')
        assert db.execute('SELECT token,model FROM sync_usage_events').fetchall() == [
            {'token': item['source_id'], 'model': name}]


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('name,status,details', [
    (MODEL, 'failed', {'reason': 'max_output_tokens'}),
    (VISION_CHAT_MODEL, 'failed', None),
    (MODEL, 'incomplete', None),
    (MODEL, 'incomplete', 'max_output_tokens'),
    (VISION_CHAT_MODEL, 'incomplete', {'reason': 'content_filter'}),
    (VISION_MODELS[1], 'incomplete', {'reason': 'max_output_tokens'}),
])
def test_terminal_non_success(models, stream, name, status, details, trace_rows):
    client, service = models
    obj = result(status)
    obj['incomplete_details'] = details
    obj['error'] = {'message': 'private failure'} if status == 'failed' else None
    mock_upstream(client, lambda req: reply(json.loads(req.content), obj))
    r = client.post(PATH, json={**REQUEST, 'model': name, 'stream': stream}, headers=headers())
    assert r.status_code == 200 and 'private failure' not in r.text
    summary, = trace_rows('sync_settled')
    assert summary['terminal'] and summary['receipt'] == 'not_written' and summary['outcome'] == 'REJECTED'
    assert summary['commit'] == 'ack' and summary['sync_state'] == 'COMPLETED'
    end = records(r)[-1]['response'] if stream else r.json()
    assert end['model'] == PUBLIC_MODEL_IDS.get(name, name)
    assert end['status'] == status and end['usage'] == USAGE and 'x-usage-id' not in r.headers
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']
    with service.db.transaction() as db:
        assert db.execute('SELECT state,outcome FROM sync_activity').fetchone() == {
            'state': 'COMPLETED', 'outcome': 'REJECTED'}
        assert not db.execute('SELECT 1 FROM sync_usage_events').fetchone()


@pytest.mark.parametrize('usage', [None, {**USAGE, 'total_tokens': 31}, {**USAGE, 'output_tokens': True}])
def test_unavailable_usage(chat_env, usage):
    client, _ = chat_env
    mock_upstream(client, lambda req: reply(json.loads(req.content), result(usage=usage)))
    r = client.post(PATH, json=REQUEST, headers=headers())
    item = client.get('/maas/v1/usages/' + r.headers['x-usage-id'], headers=headers()).json()
    reason = 'UPSTREAM_USAGE_ABSENT' if usage is None else 'UPSTREAM_USAGE_INVALID'
    assert item['tokens'] == dict(status='unavailable', source=None, input_tokens=None, output_tokens=None, reason=reason)


@pytest.mark.parametrize('raw', [b'data: [DONE]\n\n', event('error', message='private'),
                                  event('response.completed', response=result('incomplete'))])
def test_unconfirmed_stream(chat_env, raw):
    client, service = chat_env
    mock_upstream(client, lambda req: response(Upstream(raw)))
    r = client.post(PATH, json={**REQUEST, 'stream': True}, headers=headers())
    assert records(r)[-1]['type'] == 'error' and 'private' not in r.text
    with service.db.transaction() as db:
        assert db.execute('SELECT state FROM sync_activity').fetchone()['state'] == 'UNKNOWN'
        assert not db.execute('SELECT 1 FROM ocr_usage_records').fetchone()


def test_recovery(models, monkeypatch):
    client, service = models
    from test_chat_integration import completion
    mock_upstream(client, lambda req: completion() if req.url.path.endswith('/completions') else httpx.Response(200, json=result()))
    monkeypatch.setattr('maas_platform.recovery.SyncIngress', lambda _: client.app.state.sync_ingress)
    service.pause(True)
    assert client.post(PATH, json=REQUEST, headers=headers()).status_code == 503
    probes = probe_registered_models(service, 'a', None)
    assert {r['model'] for r in probes} == {MODEL, *VISION_MODELS}
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']


@pytest.mark.parametrize('stream', [False, True])
def test_9b_rejects_thinking_before_admission(chat_env, stream):
    client, service = chat_env
    mock_upstream(client, lambda _: pytest.fail('Rejected input reached GPUStack'))
    for options in [{'reasoning': {'effort': effort}} for effort in ('low', 'medium', 'high')] + [
        {'chat_template_kwargs': {'enable_thinking': True}},
        {'reasoning': {'effort': 'none'}, 'chat_template_kwargs': {'enable_thinking': False}},
    ]:
        response = client.post(PATH, json={**REQUEST, 'stream': stream, **options}, headers=headers())
        assert response.status_code == 422 and response.json()['error']['code'] == 'SYNC_INPUT'
    with service.db.transaction() as db:
        assert not db.execute('SELECT 1 FROM sync_activity').fetchone()


@pytest.mark.parametrize('field,value', [
    ('reasoning', {'effort': 'none'}), ('chat_template_kwargs', {'enable_thinking': False}),
])
def test_9b_explicit_thinking_disabled(field, value):
    assert responses_input({**REQUEST, field: value}, 1000)[field] == value


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('status', ['completed', 'incomplete'])
@pytest.mark.parametrize('name', [MODEL, VISION_CHAT_MODEL])
def test_openai_sdk(models, stream, status, name):
    sdk = pytest.importorskip('openai')
    transport = pytest.importorskip('httpx2') if int(sdk.__version__.split('.')[0]) >= 3 else httpx
    client, _ = models
    payload = {**REQUEST, 'model': PUBLIC_MODEL_IDS[name]}
    text = 'OK'
    if name == VISION_CHAT_MODEL:
        payload.update(input='Reply with JSON.', text={'format': {'type': 'json_object'}})
        text = '{"ok":true}' if status == 'completed' else '{"'
    value = result(status, text=text)
    if 'text' in payload:
        value['text'] = payload['text']
    if status == 'incomplete':
        value['incomplete_details'] = {'reason': 'max_output_tokens'}
    mock_upstream(client, lambda req: reply(json.loads(req.content), value))

    def call(req):
        r = client.post(req.url.path, headers={'Authorization': req.headers['authorization']}, content=req.content)
        return transport.Response(r.status_code, headers=dict(r.headers), content=r.content)

    with sdk.OpenAI(api_key='gpustack_registered_a', base_url='https://test.invalid/maas/v1', max_retries=0,
                    http_client=transport.Client(transport=transport.MockTransport(call))) as api:
        obj = api.responses.create(**payload, stream=stream)
        if stream:
            created, delta, terminal = list(obj)
            assert created.type == 'response.created' and delta.delta == text and terminal.type == 'response.' + status
            assert created.response.model == PUBLIC_MODEL_IDS[name]
            obj = terminal.response
        assert obj.model == PUBLIC_MODEL_IDS[name]
        assert obj.status == status and obj.output_text == text and obj.usage.total_tokens == 30
        if name == VISION_CHAT_MODEL:
            assert obj.text.format.type == 'json_object'
        if status == 'incomplete':
            assert obj.incomplete_details.reason == 'max_output_tokens'


def test_hidden_vision_model_keeps_its_output_limit():
    body = dict(REQUEST, model=VISION_MODELS[1], max_output_tokens=8192)
    assert responses_input(body, 1024)['max_output_tokens'] == 8192
    with pytest.raises(ServiceError) as exc:
        responses_input(dict(body, max_output_tokens=8193), 1024)
    assert exc.value.status == 422 and exc.value.param == 'max_output_tokens'


@pytest.mark.parametrize('stream', [True, False])
@pytest.mark.parametrize('path', [CHAT, PATH])
def test_q4_engine_decides_context_budget(models, path, stream):
    client, service = models
    chat = path == CHAT
    payload = dict(BODY if chat else REQUEST, model=PUBLIC_MODEL_IDS[VISION_CHAT_MODEL], stream=stream)
    field = 'max_tokens' if chat else 'max_output_tokens'
    payload[field] = 33792

    def upstream(req):
        assert json.loads(req.content)[field] == 33792
        error = {'message': 'request exceeds the context window: private detail'} if chat else {
            'code': 'context_length_exceeded', 'message': 'private detail'}
        return httpx.Response(400, json={'error': error})

    mock_upstream(client, upstream)
    reply = client.post(path, headers=headers(), json=payload)
    assert reply.status_code == 400
    error = reply.json()['error']
    assert error['code'] == 'UPSTREAM_REJECTED' and not error['retryable']
    assert 'Context window exceeded' in error['message'] and 'private' not in reply.text
    assert 'x-usage-id' not in reply.headers
    with service.db.transaction() as c:
        assert c.execute('SELECT state, outcome FROM sync_activity').fetchall() == [
            {'state': 'COMPLETED', 'outcome': 'REJECTED'}]
        assert not c.execute('SELECT 1 FROM sync_usage_events').fetchone()


@pytest.mark.parametrize('stream', [True, False])
def test_q4_unrelated_400_stays_generic(models, stream):
    client, _ = models
    for raw in (b'other', b'{"error":null}', b'{"error":{"message":"private"}}',
                b'{"error":{"code":"context_length_exceeded","message":"' + b'x' * 5000 + b'"}}'):
        mock_upstream(client, lambda _: httpx.Response(400, content=raw))
        r = client.post(PATH, headers=headers(), json=dict(REQUEST, model=VISION_CHAT_MODEL, stream=stream))
        assert r.status_code == 400
        assert r.json()['error']['message'] == 'Inference rejected by upstream'
