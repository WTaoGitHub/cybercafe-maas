import copy,importlib.util
import json
from pathlib import Path
from typing import get_args
import pytest
from maas_platform.consumer_ocr import AsyncConsumerOCRRequest
from maas_platform.metering import UsageType
from maas_platform.schemas import TaskDetail
spec=importlib.util.spec_from_file_location('schema_examples',Path(__file__).resolve().parents[2]/'scripts/api/schema_examples.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
inline=module.inline_local_schema_refs


def test_task_detail_schema_matches_runtime_envelope():
    spec_path = Path(__file__).resolve().parents[2] / 'docs/api/openapi.json'
    schemas = json.loads(spec_path.read_text())['components']['schemas']
    published = schemas['TaskDetail']
    runtime = TaskDetail.model_json_schema(ref_template='#/components/schemas/{model}')
    assert published['required'] == runtime['required']
    assert {'input_artifact', 'result_artifact'} <= set(published['required'])
    for field, schema_key in (('status', 'title'), ('error', 'anyOf')):
        assert published['properties'][field][schema_key] == schemas['TaskResponse']['properties'][field][schema_key]


def test_example_refs_inlined_without_changing_original_or_constraints():
    source={'$defs':{'X':{'type':'string','minLength':1}},'type':'object','properties':{'image':{'$ref':'#/$defs/X','description':'original annotation'}}}
    old=copy.deepcopy(source);value=inline(source)
    assert source==old and '$defs' not in value
    assert value['properties']['image']=={'allOf':[{'type':'string','minLength':1}],'description':'original annotation'}


def test_json_pointer_escaping_and_arrays():
    assert inline({'$defs':{'a/b':{'type':'integer'}},'anyOf':[{'$ref':'#/$defs/a~1b'}]})=={'anyOf':[{'type':'integer'}]}


@pytest.mark.parametrize('schema',[{'$ref':'https://example.org/schema'}, {'$defs':{'X':{'$ref':'#/$defs/X'}},'$ref':'#/$defs/X'}])
def test_unsupported_external_or_recursive_examples_fail_explicitly(schema):
    with pytest.raises(ValueError):inline(schema)


def test_allof_siblings_do_not_overwrite_reference_constraints():
    schema={'$defs':{'X':{'type':'string'}},'$ref':'#/$defs/X','allOf':[{'minLength':2}]}
    assert inline(schema)=={'allOf':[{'type':'string'},{'allOf':[{'minLength':2}]}]}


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
    components = json.loads(spec_path.read_text())['components']
    schemas = components['schemas']
    params = components['parameters']

    version = schemas['Capabilities']['properties']['output_schema_version']
    assert version['type'] == 'string' and 'example' in version
    assert 'enum' not in version and 'const' not in version

    reason = schemas['TokenUsage']['properties']['reason']
    assert 'enum' not in reason and 'const' not in reason and 'example' in reason

    for schema_name, field in (
        ('ApiErrorDetail', 'code'),
        ('TaskError', 'code'),
        ('TaskView', 'error_code'),
        ('DocumentLayoutBlock', 'label'),
    ):
        prop = schemas[schema_name]['properties'][field]
        assert 'enum' not in prop and 'example' in prop

    published_lang = schemas['AsyncOCRRequest']['properties']['language']
    runtime_lang = AsyncConsumerOCRRequest.model_json_schema()['properties']['language']
    assert 'enum' not in published_lang
    assert published_lang['anyOf'] == runtime_lang['anyOf']

    expected_usage_types = list(get_args(UsageType))
    assert params['UsageType']['schema']['enum'] == expected_usage_types
    assert 'UsageTypeDetail' not in params and 'UsageTypeReceipt' not in params
    assert schemas['Capabilities']['properties']['usage_types']['items']['enum'] == expected_usage_types
    detail_usage_one_of = schemas['TaskDetail']['properties']['usage']['oneOf']
    assert {'$ref': '#/components/schemas/OCRUsage'} in detail_usage_one_of
    assert {'$ref': '#/components/schemas/DocumentUsage'} in detail_usage_one_of
    assert {'type': 'null'} in detail_usage_one_of
