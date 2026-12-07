"""Final successful OCR facts; pricing and token estimation are out of scope."""
from datetime import datetime, timezone
from typing import Literal
from .errors import ServiceError
from psycopg.types.json import Jsonb


UsageType = Literal['images', 'pages', 'tokens']


def select_usage(value, usage_type: UsageType | None):
    if usage_type is None:
        return value
    if usage_type in ('images', 'pages'):
        key = 'successful_' + usage_type
        if key not in value:
            raise ServiceError('USAGE_TYPE_UNSUPPORTED', f'{usage_type} usage is unavailable for this model', 422)
        return {key: value[key]}
    tokens = value['tokens']
    if tokens['status'] != 'available':
        raise ServiceError(
            'USAGE_TYPE_UNSUPPORTED',
            f"Token usage is unavailable for {value['model']} ({tokens['reason']})",
            422,
        )
    return {key: tokens[key] for key in ('input_tokens', 'output_tokens')}


def _valid_token_count(value):
    return type(value) is int and 0 <= value <= 2**63 - 1


def _unavailable_tokens(reason):
    return {'status': 'unavailable', 'input_tokens': None, 'output_tokens': None,
            'source': None, 'reason': reason}


def _reported_tokens(input_tokens, output_tokens):
    return {'status': 'available', 'input_tokens': input_tokens, 'output_tokens': output_tokens,
            'source': 'upstream_reported', 'reason': None}


def tokens_from_response(envelope):
    value=envelope.get('usage') if isinstance(envelope,dict) else None
    if value is None:
        return _unavailable_tokens('UPSTREAM_USAGE_ABSENT')
    if isinstance(value,dict):
        a=value.get('prompt_tokens');b=value.get('completion_tokens');total=value.get('total_tokens')
        valid=all(_valid_token_count(n) for n in (a,b))
        if valid and ('total_tokens' not in value or (type(total) is int and total==a+b)):
            return _reported_tokens(a, b)
    return _unavailable_tokens('UPSTREAM_USAGE_INVALID')


def document_tokens_from_response(envelope):
    """Read the engine-verified pair for one successfully completed document."""
    usage = envelope.get('usage') if isinstance(envelope, dict) else None
    if usage is None:
        return _unavailable_tokens('UPSTREAM_USAGE_ABSENT')
    if isinstance(usage, dict):
        if 'document_tokens' not in usage:
            return _unavailable_tokens('UPSTREAM_USAGE_ABSENT')
        counts = usage['document_tokens']
        if isinstance(counts, dict):
            input_tokens = counts.get('input_tokens')
            output_tokens = counts.get('output_tokens')
            if _valid_token_count(input_tokens) and _valid_token_count(output_tokens):
                return _reported_tokens(input_tokens, output_tokens)
    return _unavailable_tokens('UPSTREAM_USAGE_INVALID')


def receipt(source_type, source_id, model, revision, tokens=None, *, pages=None):
    if pages is not None and (type(pages) is not int or not 1 <= pages <= 10):
        raise ValueError('Page receipt requires 1..10 completed pages')
    return {'id':'usage_'+source_type+'_'+source_id,'status':'final','source_type':source_type,
            'source_id':source_id,'model':model,'revision':revision,
            **({'successful_images':1} if pages is None else {'successful_pages':pages}),
            'tokens':tokens or tokens_from_response(None),
            'recorded_at':datetime.now(timezone.utc).isoformat()}


def persist(conn, project, value):
    conn.execute('INSERT INTO ocr_usage_records(id,project,source_type,source_id,receipt) VALUES(%s,%s,%s,%s,%s)',
                 (value['id'],project,value['source_type'],value['source_id'],Jsonb(value)))


def single_image_ocr(body, envelope):
    """Only the supported single-image Chat shape can yield new image facts.

    Legacy Chat passthrough may return 200 for other upstream JSON; preserve its
    body/status but do not turn an unverified result into a billable image.
    """
    import json
    try:
        images=[part for message in body['messages'] if isinstance(message.get('content'),list)
                for part in message['content'] if part.get('type')=='image_url']
        if len(images)!=1 or not images[0]['image_url']['url'].startswith(('data:image/png;base64,','data:image/jpeg;base64,')):return False
        result=json.loads(envelope['choices'][0]['message']['content'])
        return isinstance(result['lines'],list) and all(isinstance(line,dict) and isinstance(line.get('text'),str) for line in result['lines'])
    except (KeyError,TypeError,ValueError,IndexError,AttributeError):return False
