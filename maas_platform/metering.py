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


def tokens_from_response(envelope):
    value=envelope.get('usage') if isinstance(envelope,dict) else None
    if value is None:
        return {'status':'unavailable','input_tokens':None,'output_tokens':None,'source':None,'reason':'UPSTREAM_USAGE_ABSENT'}
    if isinstance(value,dict):
        a=value.get('prompt_tokens');b=value.get('completion_tokens');total=value.get('total_tokens')
        valid=all(_valid_token_count(n) for n in (a,b))
        if valid and ('total_tokens' not in value or (type(total) is int and total==a+b)):
            return {'status':'available','input_tokens':a,'output_tokens':b,'source':'upstream_reported','reason':None}
    return {'status':'unavailable','input_tokens':None,'output_tokens':None,'source':None,'reason':'UPSTREAM_USAGE_INVALID'}


def document_token_shadow(envelope, complete_windows):
    """Check usage in the same response after the document's windows have been validated."""
    usage = tokens_from_response(envelope)
    if usage['status'] != 'available':
        return {'status': 'unverified', 'reason': usage['reason']}

    totals = {key: usage[key] for key in ('input_tokens', 'output_tokens')}
    metadata = envelope.get('metadata')
    field = 'doc_split_batch_completion_tokens'
    if metadata is not None and not isinstance(metadata, dict):
        return {'status': 'unverified', 'reason': 'WINDOW_USAGE_INVALID'}
    if metadata is None or field not in metadata:
        if complete_windows == 1 and not (metadata and 'doc_split_batches' in metadata):
            return {'status': 'single_window', **totals}
        return {'status': 'unverified', 'reason': 'WINDOW_USAGE_ABSENT'}

    counts = metadata[field]
    if (type(counts) is not list or len(counts) != complete_windows
            or not all(_valid_token_count(count) for count in counts)
            or sum(counts) != totals['output_tokens']):
        return {'status': 'unverified', 'reason': 'WINDOW_USAGE_INVALID'}
    return {'status': 'verified', **totals, 'window_output_tokens': counts}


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
