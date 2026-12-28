"""Validate customer contract against implemented API and edge allowlist (no server access)."""
import ast
import json
import re
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate_spec

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from maas_platform.chat_connector import chat_input, vision_chat_input
from maas_platform.config import Settings
from maas_platform.model_ids import input_model_id
from maas_platform.responses_connector import TEXT_MODEL, VISION_CHAT_MODELS, responses_input
from maas_platform.schemas import TASK_DETAIL_PATH

SINGLE_SCHEMA_KEYS = (
    'items',
    'additionalProperties',
    'not',
    'if',
    'then',
    'else',
    'contains',
    'propertyNames',
    'contentSchema',
    'unevaluatedItems',
    'unevaluatedProperties',
)
ARRAY_SCHEMA_KEYS = ('anyOf', 'oneOf', 'allOf', 'prefixItems')
MAP_SCHEMA_KEYS = ('properties', 'patternProperties', '$defs', 'definitions', 'dependentSchemas')
NON_STANDARD_SCHEMA_KEYS = ('ge', 'le', 'gt', 'lt')


def walk_tree(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk_tree(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_tree(v)


def walk_schema(node):
    if not isinstance(node, dict):
        return
    yield node
    for key in SINGLE_SCHEMA_KEYS:
        val = node.get(key)
        if isinstance(val, dict):
            yield from walk_schema(val)
    for key in ARRAY_SCHEMA_KEYS:
        val = node.get(key)
        if isinstance(val, list):
            for item in val:
                yield from walk_schema(item)
    for key in MAP_SCHEMA_KEYS:
        val = node.get(key)
        if isinstance(val, dict):
            for subschema in val.values():
                yield from walk_schema(subschema)


def _schema_roots(doc):
    components = doc.get('components', {})
    yield from components.get('schemas', {}).values()
    for param in components.get('parameters', {}).values():
        if isinstance(param, dict) and 'schema' in param:
            yield param['schema']
    for header in components.get('headers', {}).values():
        if isinstance(header, dict) and 'schema' in header:
            yield header['schema']
    for resp in components.get('responses', {}).values():
        if isinstance(resp, dict):
            for header in resp.get('headers', {}).values():
                if isinstance(header, dict) and 'schema' in header:
                    yield header['schema']
            for media in resp.get('content', {}).values():
                if isinstance(media, dict) and 'schema' in media:
                    yield media['schema']
    for path_item in doc.get('paths', {}).values():
        if not isinstance(path_item, dict):
            continue
        for param in path_item.get('parameters', []):
            if isinstance(param, dict) and 'schema' in param:
                yield param['schema']
        for method in ('get', 'post'):
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            for param in op.get('parameters', []):
                if isinstance(param, dict) and 'schema' in param:
                    yield param['schema']
            req_body = op.get('requestBody')
            if isinstance(req_body, dict):
                for media in req_body.get('content', {}).values():
                    if isinstance(media, dict) and 'schema' in media:
                        yield media['schema']
            for resp in op.get('responses', {}).values():
                if not isinstance(resp, dict):
                    continue
                for header in resp.get('headers', {}).values():
                    if isinstance(header, dict) and 'schema' in header:
                        yield header['schema']
                for media in resp.get('content', {}).values():
                    if isinstance(media, dict) and 'schema' in media:
                        yield media['schema']


def check_schema_keywords(doc):
    for root in _schema_roots(doc):
        for schema_obj in walk_schema(root):
            for bad_key in NON_STANDARD_SCHEMA_KEYS:
                assert bad_key not in schema_obj, (
                    f'Non-standard JSON Schema keyword {bad_key!r} found in {schema_obj}'
                )


def resolve(doc, obj):
    seen = set()
    while isinstance(obj, dict) and isinstance(obj.get('$ref'), str) and obj['$ref'].startswith('#/'):
        pointer = obj['$ref']
        assert pointer not in seen, f'Cyclic $ref: {pointer}'
        seen.add(pointer)
        target = doc
        for part in pointer[2:].split('/'):
            target = target[part.replace('~1', '/').replace('~0', '~')]
        obj = target
    return obj


class SpecDumper(yaml.SafeDumper):
    """Keep SSE event separators visible in the published YAML."""


def represent_string(dumper, value):
    style = '|' if value.startswith(('data: ', 'event: ')) and value.endswith('\n\n') else None
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style=style)


SpecDumper.add_representer(str, represent_string)


def validate_chat_stream(value, validator):
    """Check complete Chat SSE examples, including the non-JSON end marker."""
    assert value.endswith('\n\n'), 'Missing final SSE blank line'
    records = value[:-2].split('\n\n')
    model = None
    finished = False
    for i, record in enumerate(records):
        assert record.startswith('data: '), 'Expected a Chat data event'
        data = record[6:]
        if data == '[DONE]':
            assert finished and i == len(records) - 1, 'Unexpected [DONE]'
            return
        frame = json.loads(data)
        validator.validate(frame)
        if 'error' in frame:
            assert i == len(records) - 1, 'Stream must end on error'
            return
        if model is None:
            model = frame['model']
        assert frame['model'] == model, 'Chunk model changed'
        if frame['choices']:
            assert not finished, 'Generation continued after finish_reason'
            finished = frame['choices'][0].get('finish_reason') is not None
        else:
            assert finished and records[i + 1:] == ['data: [DONE]'], 'Misplaced usage chunk'
            usage = frame['usage']
            if usage is not None and {'prompt_tokens', 'completion_tokens', 'total_tokens'} <= usage.keys():
                assert usage['total_tokens'] == usage['prompt_tokens'] + usage['completion_tokens']
    raise AssertionError('Stream did not end with [DONE] or error')


def validate_response_example(value):
    """Check totals and structured text for a terminal Response, streamed or not."""
    usage = value.get('usage')
    if usage is not None and {'input_tokens', 'output_tokens', 'total_tokens'} <= usage.keys():
        assert usage['total_tokens'] == usage['input_tokens'] + usage['output_tokens'], 'Invalid Responses total'
    if value['status'] != 'completed':
        return
    fmt = (value.get('text') or {}).get('format', {})
    if fmt.get('type') in ('json_object', 'json_schema'):
        text = ''.join(part['text'] for item in value['output'] if item.get('type') == 'message'
                       for part in item.get('content', []) if part.get('type') == 'output_text' and 'text' in part)
        parsed = json.loads(text)
        if fmt['type'] == 'json_object':
            assert isinstance(parsed, dict), 'Expected a JSON object in the completed response'
            return
        if 'schema' in fmt:
            Draft202012Validator.check_schema(fmt['schema'])
            Draft202012Validator(fmt['schema']).validate(parsed)


def validate_response_stream(value, validator):
    """Check the order and references in complete Responses SSE examples, including truncated text."""
    assert value.endswith('\n\n'), 'Missing final SSE blank line'
    records = value[:-2].split('\n\n')
    sequence = -1
    identity = None
    created_at = None
    in_progress = False
    # Compare the full example lifecycle only when the upstream supplied its payloads.
    output = []
    reconstruct = True
    message = part = item_id = None
    text_done = False
    for i, record in enumerate(records):
        event, _, data = record.partition('\n')
        assert data.startswith('data: '), 'Expected a Responses data line'
        frame = json.loads(data[6:])
        validator.validate(frame)
        kind = frame['type']
        assert event == 'event: ' + kind, 'SSE event and data.type differ'
        if 'sequence_number' in frame:
            assert frame['sequence_number'] > sequence, 'Responses sequence number did not increase'
            sequence = frame['sequence_number']
        if kind == 'error':
            assert i == len(records) - 1, 'Unexpected event after error'
            return
        terminal = kind in ('response.completed', 'response.incomplete', 'response.failed')
        response = frame.get('response')
        if response is not None:
            current = (response['id'], response['model'])
            assert identity in (None, current), 'Response identity changed'
            identity = current
            if 'created_at' in response:
                assert created_at in (None, response['created_at']), 'Response timestamp changed'
                created_at = response['created_at']
        if kind == 'response.created':
            assert i == 0, 'Unexpected response.created'
            continue
        if kind == 'response.in_progress':
            assert not in_progress, 'Duplicate response.in_progress'
            in_progress = True
            continue
        if terminal:
            assert i == len(records) - 1, 'Unexpected event after terminal response'
            if kind != 'response.failed' and reconstruct:
                assert message is None, 'Unfinished message at terminal response'
                if output:
                    assert response['output'] == output, 'Terminal output differs from streamed messages'
            validate_response_example(response)
            return
        if kind not in ('response.output_item.added', 'response.output_item.done',
                        'response.content_part.added', 'response.content_part.done',
                        'response.output_text.delta', 'response.output_text.done'):
            continue  # An extension event does not advance the text lifecycle.
        if not reconstruct:
            continue
        if kind.startswith('response.output_item.'):
            available = 'content' in frame.get('item', {})
        elif kind.startswith('response.content_part.'):
            available = 'text' in frame.get('part', {})
        else:
            available = ('delta' if kind.endswith('.delta') else 'text') in frame
        if not available or (kind != 'response.output_item.added' and message is None):
            reconstruct = False
            continue
        if 'output_index' in frame:
            assert frame['output_index'] == len(output), 'Wrong output_index'
        if 'item_id' in frame:
            assert item_id in (None, frame['item_id']), 'Wrong item_id'
            item_id = frame['item_id']
        if 'content_index' in frame:
            assert frame['content_index'] == len(message['content']), 'Wrong content_index'
        if kind == 'response.output_item.added':
            assert message is None and frame['item'].get('status', 'in_progress') == 'in_progress'
            message = frame['item']
            item_id = message.get('id')
            assert not message['content']
        elif kind == 'response.content_part.added':
            assert part is None and frame['part']['text'] == ''
            part = frame['part']
            text_done = False
        elif kind == 'response.output_text.delta':
            assert part is not None and not text_done, 'Text delta outside an open content part'
            part['text'] += frame['delta']
        elif kind == 'response.output_text.done':
            assert part is not None and not text_done and part['text'] == frame['text'], 'Text differs from deltas'
            text_done = True
        elif kind == 'response.content_part.done':
            assert part is not None and text_done and part['text'] == frame['part']['text']
            message['content'].append(frame['part'])
            part = None
        elif kind == 'response.output_item.done':
            assert message and part is None
            if item_id is not None and 'id' in frame['item']:
                assert frame['item']['id'] == item_id
            assert frame['item'].get('status', 'completed') in ('completed', 'incomplete')
            assert frame['item']['content'] == message['content'], 'Message differs from streamed parts'
            output.append(frame['item'])
            message = None
    raise AssertionError('Missing terminal Responses event')


def validate_qwen_request(path, body):
    """Use the production input adapters offline, without auth, dispatch or metering."""
    if path not in ('/maas/v1/chat/completions', '/maas/v1/responses'):
        return
    body = {**body, 'model': input_model_id(body['model'])}
    if path == '/maas/v1/responses':
        return responses_input(body, Settings.max_input_bytes)
    if body['model'] == TEXT_MODEL:
        return chat_input(body)
    if body['model'] in VISION_CHAT_MODELS:
        return vision_chat_input(body, Settings.max_input_bytes)


def validate_sync_errors(doc, path):
    """Check the published HTTP examples separately from errors inside a 200 stream."""
    op = doc['paths'][path]['post']
    assert 'max_retries=0' in op['description'], path
    retry_hints = {
        '429': {'SYNC_CAPACITY', 'SYNC_CONTROLLER_CAPACITY'},
        '503': {'AUTH_UNAVAILABLE', 'CAPACITY_UNAVAILABLE', 'UPSTREAM_CONNECT_FAILED'},
    }
    for status in ('400', '401', '403', '404', '408', '409', '413', '415', '422', '429', '502', '503', '504', 'default'):
        response = resolve(doc, op['responses'][status])
        content = response['content']
        if status in ('400', '408', '413', '502', '504'):
            html = content['text/html']
            Draft202012Validator(html['schema']).validate(html['example'])
        if status in ('408', '504', 'default'):
            continue
        examples = content['application/json']['examples']
        hints = retry_hints.get(status, set())
        assert examples and hints <= examples.keys(), (path, status)
        if status == '503':
            assert {'SERVICE_UNAVAILABLE', 'UNKNOWN_BACKEND_ACTIVITY'} <= examples.keys(), path
        for code, example in examples.items():
            error = example['value']['error']
            assert error['code'] == code and 'IDEMPOTENCY' not in code, (path, status, code)
            has_details = path.endswith('/responses') and code not in ('REQUEST_SIZE', 'SERVICE_UNAVAILABLE')
            if has_details:
                assert {'type', 'param'} <= error.keys(), (path, code)
            else:
                assert not {'type', 'param'} & error.keys(), (path, code)
            assert error['retryable'] is (code in hints), (path, code)


def edge_allows(edge, path, method):
    """Check the normalized customer path map, including quoted, GET-only patterns."""
    path_map = edge.split('map $uri $maas_path {', 1)[1].split('\n    }', 1)[0]
    for rule, target in re.findall(r'^\s*(\S+)\s+(1|\$maas_(?:model|usage)_get);', path_map, re.M):
        rule = rule.strip('"')
        if target != '1' and method != 'get':
            continue
        if (re.search(rule[1:], path) if rule.startswith('~') else rule == path):
            return True
    return False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    doc = json.loads((ROOT / 'docs/api/openapi.json').read_text())
    validate_spec(doc)

    if '--write-yaml' in argv:
        (ROOT / 'docs/api/openapi.yaml').write_text(
            yaml.dump(doc, Dumper=SpecDumper, allow_unicode=True, sort_keys=False, width=110)
        )
    assert yaml.safe_load((ROOT / 'docs/api/openapi.yaml').read_text()) == doc

    # 1. Verify the published customer routes against the API and edge nginx allowlist.
    tree = ast.parse((ROOT / 'maas_platform/api.py').read_text())
    actual = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if (
                    isinstance(d, ast.Call)
                    and isinstance(d.func, ast.Attribute)
                    and d.func.attr in ('get', 'post')
                    and d.args
                ):
                    arg = d.args[0]
                    if isinstance(arg, ast.Name) and arg.id == 'TASK_DETAIL_PATH':
                        path = TASK_DETAIL_PATH
                    else:
                        path = ast.literal_eval(arg)
                    # The legacy Chat alias still serves existing callers outside the published contract.
                    if path not in ('/healthz', '/gpustack/v1/chat/completions'):
                        actual.add((path, d.func.attr))

    documented = {
        (p, m)
        for p, v in doc['paths'].items()
        for m, op in v.items()
        if m in ('get', 'post')
    }
    assert documented == actual, (documented - actual, actual - documented)

    edge = (ROOT / 'deploy/maas/edge.nginx.conf').read_text()
    for path, method in actual:
        url = path.format(ident='task_example', model_id='ocr.default', request_id='example')
        assert edge_allows(edge, url, method), url
        op = doc['paths'][path][method]
        assert op['description'] and op['summary'] and op['responses']
        if method == 'post' and not path.endswith('/cancel'):
            assert op['requestBody']['required']
    assert doc['security'] == [{'BearerAuth': []}]
    assert '/v1/models' not in doc['paths'] and '/healthz' not in doc['paths']

    # 2. Regression assertions for contract hygiene and schema validity.
    for node in walk_tree(doc):
        assert node.get('x-implementation-status') != 'draft', f'Draft item leaked into contract: {node}'

    check_schema_keywords(doc)

    # Reachability check from paths -> all referenced schemas.
    reachable_schemas = set()
    queue = [doc['paths']]
    visited_ptrs = set()
    while queue:
        cur = queue.pop()
        for node in walk_tree(cur):
            ref_str = node.get('$ref')
            if isinstance(ref_str, str) and ref_str.startswith('#/'):
                if ref_str.startswith('#/components/schemas/'):
                    reachable_schemas.add(ref_str.split('/')[-1])
                if ref_str not in visited_ptrs:
                    visited_ptrs.add(ref_str)
                    queue.append(resolve(doc, {'$ref': ref_str}))
    unused_schemas = sorted(set(doc['components']['schemas']) - reachable_schemas)
    assert not unused_schemas, f'Unused schemas in components.schemas: {unused_schemas}'

    assert doc['components']['schemas']['TaskDetail']['title'] == 'TaskDetail'

    for path, path_item in doc['paths'].items():
        for method, operation in path_item.items():
            if method not in ('get', 'post'):
                continue
            if method == 'get' or path.endswith('/cancel'):
                assert '413' not in operation['responses'], f'Unexpected 413 on {method.upper()} {path}'
            for code, raw_resp in operation['responses'].items():
                resp = resolve(doc, raw_resp)
                headers = {k: resolve(doc, v) for k, v in resp.get('headers', {}).items()}
                assert 'X-Request-ID' in headers, f'Missing X-Request-ID on {method.upper()} {path} {code}'
                if path == '/maas/v1/usage-requests/{request_id}':
                    assert headers['Cache-Control']['schema']['const'] == 'no-store', code

    sync_path = '/maas/v1/chat/completions'
    sync_op = doc['paths'][sync_path]['post']
    ok_headers = resolve(doc, sync_op['responses']['200']).get('headers', {})
    assert 'Cache-Control' in ok_headers, f'Missing Cache-Control on {sync_path} 200'
    bad_req = resolve(doc, sync_op['responses']['400'])
    assert 'Idempotency-Key' not in bad_req['description'], f'Unexpected Idempotency-Key mention on {sync_path} 400'

    # 3. Validate all examples (inline responses, components.responses, requestBodies, schemas).
    count = 0
    for path, check_stream in [(sync_path, validate_chat_stream), ('/maas/v1/responses', validate_response_stream)]:
        params = [resolve(doc, p) for p in doc['paths'][path]['post']['parameters']]
        [request_id] = [p for p in params if p['in'] == 'header' and p['name'] == 'X-Request-ID']
        assert request_id['required'] is False and request_id['schema'] == {'type': 'string'}, path
        validate_sync_errors(doc, path)
        stream = doc['paths'][path]['post']['responses']['200']['content']['text/event-stream']
        validator = Draft202012Validator({'components': doc['components'], **stream['x-sse-data-schema']})
        for example in stream['examples'].values():
            check_stream(example['value'], validator)
            count += 1
    for path, path_item in doc['paths'].items():
        for method, operation in path_item.items():
            if method not in ('get', 'post'):
                continue
            for raw_response in operation['responses'].values():
                response = resolve(doc, raw_response)
                media = response.get('content', {}).get('application/json')
                if not media:
                    continue
                schema = {'allOf': [media['schema']], 'components': doc['components']}
                values = [e['value'] for e in media.get('examples', {}).values()]
                if 'example' in media:
                    values.append(media['example'])
                for value in values:
                    Draft202012Validator(schema, format_checker=FormatChecker()).validate(value)
                    if media['schema'].get('$ref') == '#/components/schemas/ModelResponse':
                        validate_response_example(value)
                    count += 1
            req_body = operation.get('requestBody')
            if req_body:
                for media in req_body.get('content', {}).values():
                    values = ([media['example']] if 'example' in media else []) + [
                        e['value'] for e in media.get('examples', {}).values()
                    ]
                    for value in values:
                        Draft202012Validator({'allOf': [media['schema']], 'components': doc['components']}).validate(value)
                        validate_qwen_request(path, value)
                        count += 1

    for response in doc['components'].get('responses', {}).values():
        media = response.get('content', {}).get('application/json')
        if not media:
            continue
        schema = {'allOf': [media['schema']], 'components': doc['components']}
        values = [e['value'] for e in media.get('examples', {}).values()]
        if 'example' in media:
            values.append(media['example'])
        for value in values:
            Draft202012Validator(schema, format_checker=FormatChecker()).validate(value)
            count += 1

    for name, schema in doc['components']['schemas'].items():
        for value in schema.get('examples', []):
            Draft202012Validator(
                {'$ref': '#/components/schemas/' + name, 'components': doc['components']},
                format_checker=FormatChecker(),
            ).validate(value)
            count += 1

    print(
        f'OpenAPI 3.1 schema valid; all {len(actual)} customer operations match code and edge; '
        f'descriptions, auth, headers, schema reachability and {count} examples checked.'
    )


if __name__ == '__main__':
    main()
