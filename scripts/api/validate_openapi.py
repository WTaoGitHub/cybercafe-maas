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
doc = json.loads((ROOT / 'docs/api/openapi.json').read_text())
validate_spec(doc)

if '--write-yaml' in sys.argv:
    (ROOT / 'docs/api/openapi.yaml').write_text(
        yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=110)
    )
assert yaml.safe_load((ROOT / 'docs/api/openapi.yaml').read_text()) == doc


def resolve(obj):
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


# 1. Verify documented routes match implemented routes and edge nginx allowlist.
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
                and isinstance(d.args[0], ast.Constant)
            ):
                path = d.args[0].value
                if path != '/healthz':
                    actual.add((path, d.func.attr))

documented = {
    (p, m)
    for p, v in doc['paths'].items()
    for m, op in v.items()
    if m in ('get', 'post')
}
assert documented == actual, (documented - actual, actual - documented)

edge = (ROOT / 'deploy/maas/edge.nginx.conf').read_text()
rules = re.findall(r'^\s*(\S+) 1;', edge, re.M)
for path, method in actual:
    url = path.replace('{ident}', 'task_example').replace('{name}', 'ocr.default')
    assert any((re.search(rule[1:], url) if rule.startswith('~') else rule == url) for rule in rules), url
    op = doc['paths'][path][method]
    assert op['description'] and op['summary'] and op['responses']
    if method == 'post' and not path.endswith('/cancel'):
        assert op['requestBody']['required']
assert doc['security'] == [{'BearerAuth': []}]
assert '/v1/models' not in doc['paths'] and '/healthz' not in doc['paths']

# 2. Regression assertions for contract hygiene and schema validity.
def walk_tree(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk_tree(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_tree(v)


for node in walk_tree(doc):
    assert node.get('x-implementation-status') != 'draft', f'Draft item leaked into contract: {node}'
    for bad_key in ('ge', 'le', 'gt', 'lt'):
        assert bad_key not in node, f'Non-standard JSON Schema keyword {bad_key!r} found in {node}'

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
                queue.append(resolve({'$ref': ref_str}))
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
            resp = resolve(raw_resp)
            headers = {k: resolve(v) for k, v in resp.get('headers', {}).items()}
            assert 'X-Request-ID' in headers, f'Missing X-Request-ID on {method.upper()} {path} {code}'

for sync_path in ('/maas/v1/chat/completions', '/gpustack/v1/chat/completions'):
    sync_op = doc['paths'][sync_path]['post']
    ok_headers = resolve(sync_op['responses']['200']).get('headers', {})
    assert 'Cache-Control' in ok_headers, f'Missing Cache-Control on {sync_path} 200'
    bad_req = resolve(sync_op['responses']['400'])
    assert 'Idempotency-Key' not in bad_req['description'], f'Unexpected Idempotency-Key mention on {sync_path} 400'

# 3. Validate all examples (inline responses, components.responses, requestBodies, schemas).
count = 0
for path_item in doc['paths'].values():
    for method, operation in path_item.items():
        if method not in ('get', 'post'):
            continue
        for raw_response in operation['responses'].values():
            response = resolve(raw_response)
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
        req_body = operation.get('requestBody')
        if req_body:
            for media in req_body.get('content', {}).values():
                values = ([media['example']] if 'example' in media else []) + [
                    e['value'] for e in media.get('examples', {}).values()
                ]
                for value in values:
                    Draft202012Validator({'allOf': [media['schema']], 'components': doc['components']}).validate(value)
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
