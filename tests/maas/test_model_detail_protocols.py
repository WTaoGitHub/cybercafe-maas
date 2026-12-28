"""Compare customer-visible model capabilities to inference validators, without upstream I/O."""
import base64
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest
from pydantic import ValidationError

from maas_platform.adapters import adapter_for
from maas_platform.chat_connector import chat_input, vision_chat_input
from maas_platform.consumer_ocr import AsyncConsumerOCRRequest
from maas_platform.documents import validate_pdf_dpi
from maas_platform.errors import ServiceError
from maas_platform.model_detail import ModelDetail, build_capabilities, context_window, validate_protocol
from maas_platform.model_ids import PUBLIC_MODEL_IDS
from maas_platform.responses_connector import TEXT_MODEL, VISION_CHAT_MODEL, VISION_CHAT_MODELS, responses_input
from maas_platform.schemas import ListedModel


EXAMPLES = Path(__file__).resolve().parents[2] / 'docs/framework/examples/model-detail'
CHAT = '/maas/v1/chat/completions'
RESPONSES = '/maas/v1/responses'
TASKS = '/maas/v1/tasks'
OCR = '/maas/v1/ocr'
PP, OVIS, DOCUMENT = 'ocr.default', 'ocr.ovisocr3', 'document.unlimited-ocr-2'
PROFILES = {
    TEXT_MODEL: ('gpustack.chat', 60), **{key: ('gpustack.responses', 300) for key in VISION_CHAT_MODELS},
    PP: ('gpustack.ocr', 25), OVIS: ('gpustack.ovisocr3', 60), DOCUMENT: ('gpustack.document_ocr', 600),
}
MIB = 1024**2


def capabilities(name, *, meta=None, runtime=None, byte_limit=10 * MIB):
    driver, budget = PROFILES[name]
    model = {'driver': driver, 'max_runtime_s': runtime if runtime is not None else budget}
    if name in VISION_CHAT_MODELS:
        model['streaming'] = dict(first_output_timeout_s=120, idle_timeout_s=120)
    settings = SimpleNamespace(max_input_bytes=byte_limit)
    return build_capabilities(name, model, context_window(meta), settings).model_dump(exclude_none=True)


@pytest.mark.parametrize('name,example,size', [(VISION_CHAT_MODEL, 'qwen4', 1138), (PP, 'pp-ocrv4', 1138)])
def test_accepted_examples(name, example, size):
    expected = json.loads((EXAMPLES / (example + '.json')).read_text())
    snapshot = capabilities(name, meta={'n_ctx': 33792, 'private': 'hidden'})
    assert set(snapshot).isdisjoint(ListedModel.model_fields)
    listed = ListedModel(id=PUBLIC_MODEL_IDS.get(name, name), object='model',
                         created=expected['created'], owned_by='gpustack')
    actual = ModelDetail(**listed.model_dump(), **snapshot).model_dump(exclude_none=True)
    assert actual == expected
    assert len(json.dumps(actual, separators=(',', ':')).encode()) == size


@pytest.mark.parametrize('meta', [None, [], 'invalid', {}, {'n_ctx': False}, {'n_ctx': 0},
                                  {'max_model_len': -1}, {'n_ctx': 5.0}, {'n_ctx': '8192'},
                                  {'max_model_len': 100, 'n_ctx': None}, {'n_ctx': 6, 'max_model_len': 7}])
def test_omit_unusable_context_only(meta):
    result = capabilities(VISION_CHAT_MODEL, meta=meta)
    expected = capabilities(VISION_CHAT_MODEL, meta={'n_ctx': 33792, 'max_model_len': 33792})
    assert expected['limits'].pop('context_window_tokens') == 33792
    assert result == expected


def test_unusable_context_logs_only_the_reason(caplog):
    assert context_window({'n_ctx': 'private-value', 'path': 'private-path'}) is None
    assert caplog.messages == ['model_context_omitted reason=invalid']


def test_text_capabilities():
    result = capabilities(TEXT_MODEL, meta={'max_model_len': 2048})
    assert result['input'] == result['output_formats'] == ['text']
    assert result['limits'] == {'max_request_bytes': 20 * MIB, 'context_window_tokens': 2048,
                                'default_output_tokens': 512, 'max_output_tokens': 2048,
                                'execution_timeout_seconds': 60}
    assert 'task_result' not in result and set(result['endpoints']) == {CHAT, RESPONSES}
    assert result['endpoints'][CHAT] == dict(
        mode='sync', streaming=True, required=['model', 'messages'],
        optional=['stream', 'stream_options', 'max_completion_tokens', 'max_tokens',
                  'temperature', 'top_p', 'min_tokens'], at_most_one_of=['max_completion_tokens', 'max_tokens'])
    assert result['endpoints'][RESPONSES] == dict(
        mode='sync', streaming=True, required=['model', 'input'],
        optional=['instructions', 'stream', 'max_output_tokens', 'temperature', 'top_p'])


@pytest.mark.parametrize('name', [TEXT_MODEL, *VISION_CHAT_MODELS])
def test_generation_limits_match_both_protocols(name):
    result = capabilities(name)
    if name in VISION_CHAT_MODELS:
        assert 'max_output_tokens' not in result['limits']
        high, invalid = 30960, 0
    else:
        high = result['limits']['max_output_tokens']
        invalid = high + 1
    default = result['limits']['default_output_tokens']
    chat = chat_input if name == TEXT_MODEL else lambda body: vision_chat_input(body, 10 * MIB)
    request = dict(model=name, messages=[{'role': 'user', 'content': 'Hello'}])
    assert chat(request)['max_tokens'] == default
    for field in result['endpoints'][CHAT]['at_most_one_of']:
        assert chat({**request, field: high})['max_tokens'] == high
        with pytest.raises(ServiceError):
            chat({**request, field: invalid})
    with pytest.raises(ServiceError):
        chat(dict(request, max_tokens=1, max_completion_tokens=1))
    response = dict(model=name, input='Hello')
    assert responses_input(response, 1024)['max_output_tokens'] == default
    assert responses_input(dict(response, max_output_tokens=high), 1024)['max_output_tokens'] == high
    with pytest.raises(ServiceError):
        responses_input(dict(response, max_output_tokens=invalid), 1024)


@pytest.mark.parametrize('name', [TEXT_MODEL, *VISION_CHAT_MODELS])
def test_generation_options_match_inference_validators(name):
    endpoints = capabilities(name)['endpoints']
    chat = dict(model=name, messages=[{'role': 'user', 'content': 'Hello'}])
    responses = dict(model=name, input='Hello')
    shared = dict(stream=True, temperature=0.5, top_p=0.9)
    chat_options = dict(shared, stream_options={'include_usage': True}, max_completion_tokens=32)
    response_options = dict(shared, instructions='Be brief', max_output_tokens=32)
    if name == TEXT_MODEL:
        chat_options['min_tokens'] = 2
        chat_input(dict(chat, **chat_options))
        for invalid in ({'seed': 1}, {'response_format': {'type': 'json_object'}}):
            with pytest.raises(ServiceError):
                chat_input(dict(chat, **invalid))
        for invalid in ({'seed': 1}, {'text': {'format': {'type': 'json_object'}}}):
            with pytest.raises(ServiceError):
                responses_input(dict(responses, **invalid), MIB)
    else:
        chat_options.update(seed=42, response_format={'type': 'json_object'})
        response_options.update(seed=42, text={'format': {'type': 'json_object'}})
        vision_chat_input(dict(chat, **chat_options), MIB)
    responses_input(dict(responses, **response_options), MIB)
    assert set(endpoints[CHAT]['optional']) == {*chat_options, 'max_tokens'}
    assert set(endpoints[RESPONSES]['optional']) == {
        'text.format' if field == 'text' else field for field in response_options
    }


def test_q4_pixels_are_per_image_and_scoped_to_the_model():
    def photo(width, height):
        raw = BytesIO()
        Image.new('L', (width, height)).save(raw, format='PNG')
        return 'data:image/png;base64,' + base64.b64encode(raw.getvalue()).decode()

    assert capabilities(VISION_CHAT_MODEL)['limits']['max_pixels_per_image'] == 6_000_000
    exact = photo(3000, 2000)
    over = photo(49, 122449)  # 6,000,001 pixels
    for validator, key, part in (
        (vision_chat_input, 'messages', lambda url: {'type': 'image_url', 'image_url': {'url': url}}),
        (responses_input, 'input', lambda url: {'type': 'input_image', 'image_url': url}),
    ):
        message = {'role': 'user', 'content': [part(exact), part(exact)]}
        body = {'model': VISION_CHAT_MODEL, key: [message]}
        assert validator(body, 10 * MIB)[key] == [message]
        message['content'][1] = part(over)
        with pytest.raises(ServiceError) as exc:
            validator(body, 10 * MIB)
        assert (exc.value.status, exc.value.code) == (413, 'IMAGE_PIXELS')

    other = 'qwen4-35b-a3b-ud-iq4-xs'
    inputs = [{'role': 'user', 'content': [{'type': 'input_image', 'image_url': over}]}]
    assert responses_input({'model': other, 'input': inputs}, 10 * MIB)['input'] == inputs
    for name in (PP, OVIS, DOCUMENT):
        assert capabilities(name)['limits']['max_pixels_per_image'] == 20_000_000


def test_image_roles_count_and_total_byte_limit():
    raw = BytesIO()
    Image.new('RGB', (2, 2)).save(raw, format='PNG')
    data = raw.getvalue()
    url = 'data:image/png;base64,' + base64.b64encode(data).decode()
    result = capabilities(VISION_CHAT_MODEL)
    count = result['limits']['max_images']
    for path, part, validator, key in (
        (CHAT, {'type': 'image_url', 'image_url': {'url': url}}, vision_chat_input, 'messages'),
        (RESPONSES, {'type': 'input_image', 'image_url': url}, responses_input, 'input'),
    ):
        for role in ('user', 'assistant', 'system'):
            body = {'model': VISION_CHAT_MODEL, key: [{'role': 'user', 'content': 'Hello'},
                                                     {'role': role, 'content': [part] * count}]}
            if role in result['endpoints'][path]['image_roles']:
                validator(body, count * len(data))
                with pytest.raises(ServiceError):
                    validator(body, count * len(data) - 1)
                body[key][-1]['content'].append(part)
            with pytest.raises(ServiceError):
                validator(body, 10 * MIB)


@pytest.mark.parametrize('name', [PP, OVIS, DOCUMENT])
def test_ocr_sources_and_idempotency(name):
    result = capabilities(name, meta={'n_ctx': 4096})
    assert 'context_window_tokens' not in result['limits']
    assert result['limits']['max_images'] == 1
    assert result['limits']['execution_timeout_seconds'] == PROFILES[name][1]
    task = result['endpoints'][TASKS]
    assert task['mode'] == 'async' and task['required'] == ['model', 'input']
    assert task['idempotency_key_required'] and not task['streaming']
    assert task['default_task_timeout_seconds'] == (900 if name == DOCUMENT else 120)
    source = 'document' if name == DOCUMENT else 'image'
    choices = ['artifact_id', source + '_base64', source + '_url']
    assert task['exactly_one_of'] == [f'input.{source}.{key}' for key in choices]
    adapter = adapter_for(PROFILES[name][0])
    for key in choices:
        adapter.validate({source: {key: 'value'}}, {})
    for invalid in ({}, {key: 'value' for key in choices}):
        with pytest.raises(ValidationError):
            adapter.validate({source: invalid}, {})
    if name == PP:
        for key in result['endpoints'][OCR]['exactly_one_of']:
            AsyncConsumerOCRRequest(model=name, **{key: 'value'})
        with pytest.raises(ValidationError):
            AsyncConsumerOCRRequest(model=name, image_url='value', image_base64='value')
    else:
        assert set(result['endpoints']) == {TASKS}


def test_ovis_options_and_limits():
    result = capabilities(OVIS)
    assert result['input'] == ['image'] and result['output_formats'] == ['text', 'json_object', 'json_schema']
    assert result['task_result'] == dict(path=TASKS + '/{ident}', result_pointer='/result/text')
    assert result['endpoints'][TASKS]['optional'] == [
        'input.prompt', 'parameters.max_tokens', 'parameters.temperature', 'parameters.response_format',
        'timeout_seconds', 'max_attempts']
    limits = result['limits']
    assert limits['default_output_tokens'] == 4096 and limits['max_output_tokens'] == 8192
    assert limits['max_prompt_chars'] == 8000
    adapter = adapter_for('gpustack.ovisocr3')
    inp = dict(image={'artifact_id': 'file'}, prompt='x' * limits['max_prompt_chars'])
    params = dict(max_tokens=limits['max_output_tokens'])
    adapter.validate(inp, params)
    with pytest.raises(ValidationError):
        adapter.validate(dict(inp, prompt=inp['prompt'] + 'x'), params)
    with pytest.raises(ValidationError):
        adapter.validate(inp, dict(max_tokens=params['max_tokens'] + 1))


def test_pdf_limits_and_effective_dpi():
    result = capabilities(DOCUMENT)
    assert result['input'] == ['image', 'pdf'] and result['output_formats'] == ['document_json']
    assert result['task_result'] == dict(path=TASKS + '/{ident}', result_pointer='/result')
    assert result['endpoints'][TASKS]['optional'] == ['parameters.dpi', 'timeout_seconds', 'max_attempts']
    pdf = result['limits']['pdf']
    assert pdf == dict(max_bytes_by_source=dict(artifact_id=90 * MIB, document_base64=10 * MIB,
                                                document_url=90 * MIB), max_pages=10, dpi=[150, 200],
                       default_dpi=150, max_pixels_per_page=10_000_000, max_total_pixels=21_770_000)
    for dpi in pdf['dpi']:
        validate_pdf_dpi(dpi)
    with pytest.raises(ServiceError):
        validate_pdf_dpi(151)
    assert capabilities(DOCUMENT, byte_limit=MIB)['limits']['pdf']['max_bytes_by_source'] == dict(
        artifact_id=90 * MIB, document_base64=MIB, document_url=90 * MIB)


def test_execution_budget_and_json_body_limits_are_effective():
    assert capabilities(TEXT_MODEL, runtime=180)['limits']['execution_timeout_seconds'] == 120
    assert 'execution_timeout_seconds' not in capabilities(TEXT_MODEL, runtime=.5)['limits']
    mixed = capabilities(PP, runtime=180)
    assert 'execution_timeout_seconds' not in mixed['limits']
    for path, ep in mixed['endpoints'].items():
        assert ep['execution_timeout_seconds'] == (120 if path == CHAT else 180)
    assert capabilities(OVIS, byte_limit=512)['limits']['max_request_bytes'] == 65536
    assert capabilities(VISION_CHAT_MODEL, byte_limit=20 * MIB)['limits']['max_request_bytes'] == 20 * MIB
    assert capabilities(PP, byte_limit=MIB)['limits']['max_request_bytes'] == 2 * MIB


@pytest.mark.parametrize('name', [PP, DOCUMENT])
def test_image_limit_obeys_both_platform_and_backend(name):
    for configured, expected in [(MIB, MIB), (20 * MIB, 10 * MIB)]:
        assert capabilities(name, byte_limit=configured)['limits']['max_total_image_bytes'] == expected


def test_unknown_protocol_rejected_before_discovery():
    for driver in ('gpustack.responses', 'unknown'):
        with pytest.raises(ValueError):
            validate_protocol('unregistered', {'driver': driver})
    validate_protocol('local', {'driver': 'mock'})
