"""Bounded diagnostics for the SchemaNode subset accepted by responses_connector."""
import json
from itertools import islice

MAX_CHARS = 65536
MAX_ERRORS = 16
MAX_WORK = 16384
ERROR_KINDS = {'type', 'required', 'additionalProperties', 'enum', 'minItems', 'maxItems',
               'minLength', 'maxLength', 'minimum', 'maximum'}
_TYPES = {str: 'string', bool: 'boolean', int: 'integer', float: 'number', type(None): 'null',
          dict: 'object', list: 'array'}


class _Limit(Exception):
    pass


def _errors(value, rule, spend):
    """Visit instance nodes once. No references, regexes or schema composition."""
    spend(1)
    kind = _TYPES[type(value)]
    expected = rule['type']
    numeric = kind in ('integer', 'number')
    if not (kind == expected or (expected == 'number' and numeric)
            or (expected == 'integer' and kind == 'number' and value.is_integer())):
        yield 'type'
    if 'enum' in rule:
        spend(len(rule['enum']))
        # JSON booleans are not numbers, even though True == 1 in Python.
        if not any((type(x) is bool) == (type(value) is bool) and x == value for x in rule['enum']):
            yield 'enum'
    if kind == 'object':
        props = rule.get('properties', {})
        required = rule.get('required', ())
        spend(len(value) + len(required))
        for key in required:
            if key not in value:
                yield 'required'
        extra = False
        for key, item in value.items():
            if key in props:
                yield from _errors(item, props[key], spend)
            else:
                extra = True
        if extra and rule.get('additionalProperties') is False:
            yield 'additionalProperties'
    elif kind == 'array':
        if len(value) < rule.get('minItems', 0):
            yield 'minItems'
        if 'maxItems' in rule and len(value) > rule['maxItems']:
            yield 'maxItems'
        prefix = rule.get('prefixItems', ())
        for item, child in zip(value, prefix):
            yield from _errors(item, child, spend)
        if 'items' in rule:
            for i in range(len(prefix), len(value)):
                yield from _errors(value[i], rule['items'], spend)
    elif kind == 'string':
        if len(value) < rule.get('minLength', 0):
            yield 'minLength'
        if 'maxLength' in rule and len(value) > rule['maxLength']:
            yield 'maxLength'
    elif numeric:
        if 'minimum' in rule and value < rule['minimum']:
            yield 'minimum'
        if 'maximum' in rule and value > rule['maximum']:
            yield 'maximum'


def _reject_constant(_):
    raise json.JSONDecodeError("non-JSON constant", "", 0)


def inspect_text(parts, schema):
    """Only called after protocol validation and settlement. Never retain text or error details."""
    remaining = MAX_WORK

    def spend(cost):
        nonlocal remaining
        remaining -= cost
        if remaining < 0:
            raise _Limit

    size = 0
    chunks = []
    for part in parts:
        if not isinstance(part, str):
            return {'structure_skip': 'no_text'}
        size += len(part)
        if size > MAX_CHARS or len(chunks) >= 512:
            return {'structure_skip': 'limit'}
        chunks.append(part)
    if not chunks:
        return {'structure_skip': 'no_text'}
    try:
        value = json.loads(''.join(chunks), parse_constant=_reject_constant)
    except json.JSONDecodeError:
        return {'json_valid': False}
    except (RecursionError, ValueError):
        # Python may refuse very deeply nested JSON or an unusually long integer.
        return {'structure_skip': 'limit'}
    result = {'json_valid': True}
    if schema is not None:
        try:
            errors = list(islice(_errors(value, schema, spend), MAX_ERRORS))
        except _Limit:
            return dict(result, structure_skip='limit')
        result.update(schema_valid=not errors, schema_error_count=len(errors))
        if errors:
            result['schema_error_kind'] = errors[0]
    return result
