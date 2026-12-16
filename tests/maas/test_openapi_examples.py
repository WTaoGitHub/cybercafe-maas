import importlib.util
import json
from pathlib import Path
from typing import get_args
from unittest.mock import Mock
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from maas_platform.api import create_app
from maas_platform.config import Settings
from maas_platform.consumer_ocr import AsyncConsumerOCRRequest
from maas_platform.metering import UsageType
from maas_platform.schemas import TaskDetail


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
    client = TestClient(create_app(settings, auth=Mock()))
    removed = '/maas/v1/models/{name}/capabilities'
    removed_usage = '/maas/v1/usage/{ident}'
    for spec in (json.loads(spec_path.read_text()), client.get('/openapi.json').json()):
        assert removed not in spec['paths']
        assert removed_usage not in spec['paths']
        assert '/maas/v1/models' in spec['paths']
    assert client.get(removed.format(name='PP-OCRv4')).status_code == 404
    assert client.get('/maas/v1/usage/usage_example').status_code == 404


def test_schema_keyword_check_allows_property_names_and_examples_named_ge():
    validator_spec=importlib.util.spec_from_file_location('validate_openapi',Path(__file__).resolve().parents[2]/'scripts/api/validate_openapi.py')
    validator=importlib.util.module_from_spec(validator_spec);validator_spec.loader.exec_module(validator)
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
    validator.check_schema_keywords(valid_doc)

    invalid_doc={'components':{'schemas':{'Bad':{'type':'object','properties':{'x':{'type':'number','ge':0}}}}},'paths':{}}
    with pytest.raises(AssertionError):
        validator.check_schema_keywords(invalid_doc)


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
    expected = {'qwen3.5-9b-fp8', 'qwen4-35b-a3b-ud-q4-k-xl'}
    assert set(spec['components']['schemas']['ResponsesRequest']['properties']['model']['enum']) == expected
    examples = spec['paths']['/maas/v1/responses']['post']['requestBody']['content']['application/json']['examples']
    assert {e['value']['model'] for e in examples.values()} == expected


def test_non_streaming_chat_response_contract():
    """Validate the published Chat examples and optional usage offline with pytest."""
    spec = json.loads((Path(__file__).resolve().parents[2] / 'docs/api/openapi.json').read_text())
    media = spec['paths']['/maas/v1/chat/completions']['post']['responses']['200']['content']['application/json']
    validator = Draft202012Validator({'components': spec['components'], **media['schema']})
    examples = media['examples']
    validator.validate(examples['realChatOCR']['value'])
    for key, model in [('textChat', 'qwen3.5-9b-fp8'), ('visionReport', 'qwen4-35b-a3b-ud-q4-k-xl')]:
        body = examples[key]['value']
        assert body['model'] == model
        validator.validate(body)
        choice, = body['choices']
        usage = body['usage']
        assert usage['total_tokens'] == usage['prompt_tokens'] + usage['completion_tokens']
        minimal = {k: v for k, v in body.items() if k not in ('usage', 'timings')}
        validator.validate(minimal)
        validator.validate({**minimal, 'choices': [{**choice, 'finish_reason': 'length', 'logprobs': None}]})
        for field in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            partial = {k: v for k, v in usage.items() if k != field}
            assert not validator.is_valid({**body, 'usage': partial})
        for invalid in ({'usage': None}, {'choices': []}, {'choices': [choice, choice]},
                        {'choices': [{**choice, 'finish_reason': 'unknown'}]}):
            assert not validator.is_valid({**body, **invalid})

    report = examples['visionReport']['value']
    assert 'logprobs' not in report['choices'][0]
    assert json.loads(report['choices'][0]['message']['content']) == {
        'report_id': 'QSR-2026-0410', 'ticket_count': 128, 'average_minutes': 12, 'status': 'Complete',
    }
    assert set(report['timings']) == set(spec['components']['schemas']['ChatCompletionTimings']['properties'])
