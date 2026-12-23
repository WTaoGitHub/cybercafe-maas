"""Q4_K_XL native Chat. Run with pytest and a disposable MAAS_TEST_DATABASE_URL ending in _test."""

import asyncio
import base64
import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event

import httpx
import pytest
from PIL import Image

from maas_platform.chat_connector import VISION_CHAT_MODEL as MODEL, vision_chat_input
from maas_platform.model_ids import PUBLIC_MODEL_IDS, input_model_id
from test_chat_integration import CHAT, chat_env, completion, mock_upstream
from test_chat_stream_integration import DONE, TERMINAL, USAGE, WORD, Upstream, frame, records, response
from test_integration import env, headers
from test_responses_integration import PATH, SCHEMA, image, models


def message(parts):
    return {'role': 'user', 'content': parts}


def photo():
    return {'type': 'image_url', 'image_url': {'url': image()['image_url']}}


BODY = {'model': MODEL, 'messages': [message('Reply with OK.')]}
LITE = PUBLIC_MODEL_IDS[MODEL]
FORMAT = {'type': 'json_schema', 'json_schema': {k: v for k, v in SCHEMA.items() if k != 'type'}}


@pytest.mark.parametrize('stream,include_usage', [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize('name,fmt', [(MODEL, None), (MODEL, {'type': 'json_object'}), (MODEL, FORMAT), (LITE, None)])
def test_native_multimodal_and_metering(models, stream, include_usage, name, fmt):
    client, service = models
    photos = [photo(), photo()]
    photos[1]['image_url']['detail'] = 'auto'
    parts = [{'type': 'text', 'text': 'Return JSON.'}, *photos]
    body = {**BODY, 'model': name, 'messages': [message(parts)], 'stream': stream, 'max_completion_tokens': 30960}
    if include_usage:
        body['stream_options'] = {'include_usage': True}
    if fmt:
        body['response_format'] = fmt
    sent = []

    def upstream(req):
        sent.append(req.url.path)
        assert req.headers['authorization'] == headers()['Authorization']
        value = json.loads(req.content)
        assert value['model'] == service.model(MODEL)['upstream_model']
        assert value['messages'] == body['messages'] and value.get('response_format') == fmt
        assert value['max_tokens'] == 30960 and 'max_completion_tokens' not in value
        assert value['chat_template_kwargs'] == {'enable_thinking': False}
        assert 'min_tokens' not in value and 'input' not in value
        if stream:
            assert value['stream_options'] == {'include_usage': True}
            chunks = [frame([{'index': 0, 'delta': {'content': s}, 'finish_reason': None}])
                      for s in ('{"ok":', 'true}')]
            return response(Upstream(*chunks, TERMINAL, USAGE, DONE))
        value = completion().json()
        value['choices'][0]['message']['content'] = '{"ok":true}'
        return httpx.Response(200, json=value)

    mock_upstream(client, upstream)
    r = client.post(CHAT, json=body, headers=headers())
    assert r.status_code == 200 and sent == ['/v1/chat/completions']
    if stream:
        frames = records(r)
        assert r.text.endswith('data: [DONE]\n\n')
        assert all(item['model'] == LITE for item in frames)
        assert ('usage' in frames[-1]) == include_usage
        text = ''.join(c['delta'].get('content', '') for item in frames for c in item['choices'])
    else:
        assert r.json()['model'] == LITE
        text = r.json()['choices'][0]['message']['content']
    assert json.loads(text) == {'ok': True}
    receipt, = client.get('/maas/v1/usages', headers=headers()).json()['items']
    if name == LITE:
        assert client.get('/maas/v1/usages', headers=headers(), params={'model': LITE}).json()['items'] == [receipt]
    assert receipt['model'] == LITE and 'successful_images' not in receipt
    assert client.get('/maas/v1/usages/' + receipt['id'], headers=headers()).json() == receipt
    assert receipt['tokens']['input_tokens'] == 9 and receipt['tokens']['output_tokens'] == 1
    if not stream:
        assert receipt['id'] == r.headers['x-usage-id']


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('options', [{}, {'seed': None}, {'seed': 0}, {'seed': 42}, {'seed': 2147483647}])
def test_sampling_seed_forwarded(models, stream, options):
    client, _ = models
    sent = []

    def upstream(req):
        sent.append(json.loads(req.content))
        if stream:
            return response(Upstream(WORD, TERMINAL, USAGE, DONE))
        return completion()

    mock_upstream(client, upstream)
    r = client.post(CHAT, headers=headers(), json={**BODY, 'stream': stream, **options})
    assert r.status_code == 200
    body, = sent
    assert ('seed' in body) == (options.get('seed') is not None)
    assert body.get('seed') == options.get('seed')
    assert body['stream'] is stream
    if stream:
        assert r.text.endswith('data: [DONE]\n\n')
    assert len(client.get('/maas/v1/usages', headers=headers()).json()['items']) == 1


@pytest.mark.parametrize('name', [MODEL, LITE])
@pytest.mark.parametrize('stream', [False, True])
def test_oversized_photo_rejected_before_dispatch(models, name, stream):
    client, service = models
    mock_upstream(client, lambda _: pytest.fail('Oversized photo reached the engine'))
    buf = BytesIO()
    Image.new('L', (3001, 2000)).save(buf, format='JPEG')
    url = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()
    for path, payload in (
        (CHAT, {'messages': [message([photo(), {'type': 'image_url', 'image_url': {'url': url}}])]}),
        (PATH, {'input': [message([image()]), {'role': 'assistant', 'content': [
            {'type': 'input_image', 'image_url': url}]}]}),
    ):
        r = client.post(path, headers=headers(), json={'model': name, 'stream': stream, **payload})
        assert r.status_code == 413
        error = r.json()['error']
        assert error['code'] == 'IMAGE_PIXELS' and error['retryable'] is False
        assert '6,000,000 pixels' in error['message']
    with service.db.transaction() as c:
        assert not c.execute('SELECT 1 FROM sync_activity').fetchone()
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']


def test_reject_before_dispatch(models):
    client, service = models
    mock_upstream(client, lambda _: pytest.fail('Invalid request reached the engine'))
    assert client.post(CHAT, headers=headers('b'), json=BODY).status_code == 403
    assert client.post(CHAT, headers=headers('b'), json={**BODY, 'model': LITE}).status_code == 403
    assert client.post(CHAT, headers=headers(), json={**BODY, 'model': 'Qwen4-35B-A3B-Lite'}).status_code == 404
    assert client.post('/gpustack/v1/chat/completions', headers=headers(), json=BODY).status_code == 422
    img = photo()
    for extra in [
        {'min_tokens': 0}, {'max_tokens': 0}, {'max_tokens': True}, {'max_completion_tokens': 1.5}, {'max_completion_tokens': 1, 'max_tokens': 2},
        {'seed': -1}, {'seed': 2147483648, 'stream': True},
        {'seed': True}, {'seed': '42'}, {'seed': 1.0},
        {'stream_options': {'include_usage': True}}, {'chat_template_kwargs': {'enable_thinking': True}},
        {'messages': [message([img] * 61)]}, {'messages': [message([image()])]},
        {'messages': [message('hi'), {'role': 'system', 'content': [img]}]},
        {'messages': [message([{'type': 'image_url', 'image_url': {'url': 'https://example.org/a.jpg'}}])]},
        {'response_format': SCHEMA}, {'response_format': {'type': 'json_schema', 'json_schema': {
            'name': 'unsupported', 'schema': {'type': 'object', '$ref': '#'}}}},
    ]:
        assert client.post(CHAT, headers=headers(), json={**BODY, **extra}).status_code == 422
    service.settings.max_input_bytes = len(base64.b64decode(img['image_url']['url'].split(',')[1]))
    assert vision_chat_input({**BODY, 'messages': [message([img])]}, service.settings.max_input_bytes)
    assert client.post(CHAT, headers=headers(), json={**BODY, 'messages': [message([img, img])]}).status_code == 413
    assert not client.get('/maas/v1/usages', headers=headers()).json()['items']


@pytest.mark.parametrize('name', [MODEL, LITE])
def test_chat_and_responses_share_model_capacity(models, name):
    client, _ = models
    entered, release = Event(), Event()

    async def upstream(req):
        assert req.url.path == '/v1/chat/completions'
        entered.set()
        assert await asyncio.to_thread(release.wait, 10)
        return completion()

    mock_upstream(client, upstream)
    with ThreadPoolExecutor(max_workers=1) as pool:
        chat = pool.submit(client.post, CHAT, json={**BODY, 'model': name}, headers=headers())
        try:
            assert entered.wait(5)
            r = client.post(PATH, json={'model': MODEL, 'input': 'Hello'}, headers=headers())
            assert r.status_code == 429 and r.json()['error']['code'] == 'SYNC_CAPACITY'
        finally:
            release.set()
        assert chat.result().status_code == 200


def test_published_chat_examples_match_runtime():
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    examples = spec['paths'][CHAT]['post']['requestBody']['content']['application/json']['examples']
    for key, stream in [('visionChat', False), ('visionChatStream', True)]:
        body = examples[key]['value']
        assert body['model'] == LITE
        args = vision_chat_input({**body, 'model': input_model_id(body['model'])}, 10 * 1024**2)
        assert args['model'] == MODEL and args['stream'] is stream
        assert args['response_format']['type'] == 'json_schema'
        assert sum(p['type'] == 'image_url' for p in args['messages'][0]['content']) == 2
    images = [photo()] * 60
    assert vision_chat_input({**BODY, 'messages': [message(images)]}, 10 * 1024**2)['max_tokens'] == 512
