"""Unit tests for the single-image OvisOCR3 multimodal adapter."""
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from maas_platform.ocr_connector import OCRAdapter
from maas_platform.ovis_ocr import (
    DEFAULT_MAX_TOKENS,
    MAX_JSON_SCHEMA_BYTES,
    MAX_OUTPUT_TOKENS,
    MAX_PROMPT_CHARS,
    PLAIN_OCR_PROMPT,
    OvisOCRAdapter,
)


def _ctx(task):
    service = SimpleNamespace(
        cancelled=lambda _: False,
        read_task_input=lambda _: (b'\x89PNG\r\n\x1a\npayload', 'image/png'),
    )
    return SimpleNamespace(
        task=task,
        model={'upstream_model': 'ovisocr3'},
        service=service,
        check=lambda: None,
        read_input=lambda: (b'\x89PNG\r\n\x1a\npayload', 'image/png'),
    )


def test_accepts_three_image_sources_and_optional_prompt():
    adapter = OvisOCRAdapter()
    for image in (
        {'artifact_id': 'art_1'},
        {'image_base64': 'data:image/png;base64,AA=='},
        {'image_url': 'https://example.org/doc.png'},
    ):
        inp, params, art_id = adapter.validate({'image': image, 'prompt': 'Extract invoice ID'}, {})
        assert inp == {'image': image, 'prompt': 'Extract invoice ID'}
        assert params == {}
        assert art_id == image.get('artifact_id')

    inp_default, _, _ = adapter.validate({'image': {'artifact_id': 'art_1'}}, {})
    assert inp_default == {'image': {'artifact_id': 'art_1'}}


@pytest.mark.parametrize('payload', [
    {'image': {'artifact_id': 'art_1', 'image_base64': 'AA=='}},
    {'image': {'image_base64': 'AA==', 'image_url': 'https://example.org/a.png'}},
    {'image': {'artifact_id': 'art_1'}, 'prompt': ''},
    {'image': {'artifact_id': 'art_1'}, 'prompt': '   \n\t  '},
    {'image': {'artifact_id': 'art_1'}, 'prompt': 'x' * (MAX_PROMPT_CHARS + 1)},
    {'image': {'artifact_id': 'art_1'}, 'prompt': 123},
    {'image': {'artifact_id': 'art_1'}, 'extra': 'no'},
])
def test_rejects_invalid_inputs(payload):
    with pytest.raises(ValidationError):
        OvisOCRAdapter().validate(payload, {})


@pytest.mark.parametrize('params,expected', [
    ({}, {}),
    ({'max_tokens': 1}, {'max_tokens': 1}),
    ({'max_tokens': MAX_OUTPUT_TOKENS}, {'max_tokens': MAX_OUTPUT_TOKENS}),
    ({'max_tokens': DEFAULT_MAX_TOKENS, 'temperature': 0.0}, {}),
    ({'temperature': 0}, {}),
    ({'temperature': 0.25}, {'temperature': 0.25}),
    ({'temperature': 1}, {'temperature': 1}),
    ({'response_format': {'type': 'text'}}, {'response_format': {'type': 'text'}}),
    ({'response_format': {'type': 'json_object'}}, {'response_format': {'type': 'json_object'}}),
    (
        {
            'response_format': {
                'type': 'json_schema',
                'json_schema': {
                    'name': 'invoice',
                    'schema': {'type': 'object', 'properties': {'total': {'type': 'string'}}},
                    'strict': True,
                    'description': 'Invoice fields',
                },
            }
        },
        {
            'response_format': {
                'type': 'json_schema',
                'json_schema': {
                    'name': 'invoice',
                    'schema': {'type': 'object', 'properties': {'total': {'type': 'string'}}},
                    'strict': True,
                    'description': 'Invoice fields',
                },
            }
        },
    ),
])
def test_accepts_whitelisted_parameters(params, expected):
    _, normalized, _ = OvisOCRAdapter().validate({'image': {'artifact_id': 'art_1'}}, params)
    assert normalized == expected


@pytest.mark.parametrize('params', [
    {'max_tokens': 0},
    {'max_tokens': MAX_OUTPUT_TOKENS + 1},
    {'max_tokens': True},
    {'max_tokens': 1024.5},
    {'max_tokens': '1024'},
    {'temperature': -0.1},
    {'temperature': 1.1},
    {'temperature': True},
    {'temperature': False},
    {'temperature': '0.5'},
    {'temperature': float('nan')},
    {'temperature': float('inf')},
    {'enable_thinking': True},
    {'enable_thinking': False},
    {'unknown': 1},
    {'response_format': {'type': 'xml'}},
    {'response_format': {'type': 'json_object', 'extra': 1}},
    {'response_format': {'type': 'json_schema'}},
    {'response_format': {'type': 'json_schema', 'json_schema': {'name': '   ', 'schema': {'type': 'object'}}}},
    {'response_format': {'type': 'json_schema', 'json_schema': {'name': 'empty', 'schema': {}}}},
    {'response_format': {'type': 'json_schema', 'json_schema': {'name': 'bad_val', 'schema': {'x': float('nan')}}}},
    {
        'response_format': {
            'type': 'json_schema',
            'json_schema': {
                'name': 'too_big',
                'schema': {'type': 'object', 'description': 'a' * MAX_JSON_SCHEMA_BYTES},
            },
        }
    },
])
def test_rejects_invalid_parameters(params):
    with pytest.raises(ValidationError):
        OvisOCRAdapter().validate({'image': {'artifact_id': 'art_1'}}, params)


def test_prepare_handles_minimal_probe_task_and_preserves_first_model_key():
    adapter = OvisOCRAdapter()
    raw_probe, _ = adapter._prepare(_ctx({'parameters': {}}))
    assert raw_probe.startswith(b'{"model": "ovisocr3",')
    probe_body = json.loads(raw_probe)
    assert probe_body['temperature'] == 0.0
    assert probe_body['max_completion_tokens'] == DEFAULT_MAX_TOKENS
    assert probe_body['chat_template_kwargs'] == {'enable_thinking': False}
    assert probe_body['messages'][0]['content'][1] == {'type': 'text', 'text': PLAIN_OCR_PROMPT}
    assert 'response_format' not in probe_body

    raw_custom, _ = adapter._prepare(_ctx({
        'input': {'image': {'artifact_id': 'art_1'}, 'prompt': 'Extract fields'},
        'parameters': {
            'max_tokens': 2048,
            'temperature': 0.2,
            'response_format': {
                'type': 'json_schema',
                'json_schema': {'name': 'fields', 'schema': {'type': 'object'}, 'strict': True},
            },
        },
    }))
    assert raw_custom.startswith(b'{"model": "ovisocr3",')
    custom_body = json.loads(raw_custom)
    assert custom_body['temperature'] == 0.2
    assert custom_body['max_completion_tokens'] == 2048
    assert custom_body['chat_template_kwargs'] == {'enable_thinking': False}
    assert custom_body['messages'][0]['content'][1] == {'type': 'text', 'text': 'Extract fields'}
    assert custom_body['response_format'] == {
        'type': 'json_schema',
        'json_schema': {'name': 'fields', 'schema': {'type': 'object'}, 'strict': True},
    }


def test_default_ocr_adapter_still_rejects_ovis_parameters():
    with pytest.raises(ValidationError):
        OCRAdapter().validate({'image': {'artifact_id': 'art_1'}}, {'max_tokens': 1024})
    with pytest.raises(ValidationError):
        OCRAdapter().validate({'image': {'artifact_id': 'art_1'}, 'prompt': 'hi'}, {})


def test_ovis_parameters_json_schema_uses_standard_bounds():
    schema = OvisOCRAdapter.parameter_schema.model_json_schema()
    temp = schema['properties']['temperature']
    assert 'ge' not in temp and 'le' not in temp
    assert len(temp['anyOf']) == 2
    for branch in temp['anyOf']:
        assert branch['minimum'] == 0
        assert branch['maximum'] == 1
