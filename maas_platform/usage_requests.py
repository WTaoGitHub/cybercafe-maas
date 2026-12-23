"""Project-scoped lookup of synchronous executions, including ones without a receipt."""
from datetime import datetime, timezone
from hashlib import sha256
import re

from .errors import ServiceError
from .metering import _valid_token_count
from .model_ids import external_model_id, external_record
from .responses_connector import TEXT_MODEL, VISION_MODELS


REQUEST_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')
TOKEN_ONLY_MODELS = (TEXT_MODEL, *VISION_MODELS)


def request_digest(project: str, request_id: str) -> bytes:
    digest = sha256()
    for part in ('maas-usage-request-v1', project, request_id):
        data = part.encode('utf-8')
        digest.update(len(data).to_bytes(4, 'big'))
        digest.update(data)
    return digest.digest()


def header_digest(project, headers):
    values = headers.getlist('x-request-id')
    if len(values) == 1:
        value = values[0].strip(' \t')
        if REQUEST_ID.fullmatch(value):
            return request_digest(project, value)
    return None


def _cursor(digest, row_id):
    # Bind the position to the project-specific lookup, never to an execution token.
    fingerprint = sha256(b'maas-usage-page-v1' + digest + row_id.to_bytes(8, 'big')).hexdigest()
    return f'{row_id}.{fingerprint}'


def _position(cursor, digest):
    if cursor is None:
        return 0
    match = re.fullmatch(r'([1-9][0-9]{0,18})\.[0-9a-f]{64}', cursor)
    if match:
        position = int(match[1])
        if position < 2**63 and cursor == _cursor(digest, position):
            return position
    raise ServiceError('INPUT_INVALID', 'Invalid usage request cursor', 422)


def _valid_receipt(row):
    value = row['receipt']
    if not (isinstance(value, dict) and value.get('id') == row['receipt_id']
            and value.get('source_type') == 'sync' and value.get('source_id') == row['source_id']
            and value.get('status') == 'final' and value.get('model') == row['model']
            and isinstance(value.get('revision'), str) and isinstance(value.get('recorded_at'), str)):
        return False
    try:
        if datetime.fromisoformat(value['recorded_at']).tzinfo is None:
            return False
    except ValueError:
        return False
    # Recognize contradictions with published receipt shapes even after a model
    # leaves the catalog. Never infer an exemption from the current deployment.
    if 'successful_pages' in value:
        return False
    if 'successful_images' in value:
        images = value['successful_images']
        if type(images) is not int or images != 1 or row['model'] in TOKEN_ONLY_MODELS:
            return False
    elif row['model'] == 'ocr.default':
        return False
    tokens = value.get('tokens')
    if not isinstance(tokens, dict) or not {'input_tokens', 'output_tokens', 'source', 'reason'} <= tokens.keys():
        return False
    if tokens.get('status') == 'unavailable':
        return (tokens['input_tokens'] is tokens['output_tokens'] is tokens['source'] is None
                and isinstance(tokens['reason'], str) and bool(tokens['reason']))
    return (tokens.get('status') == 'available' and tokens['source'] == 'upstream_reported'
            and tokens['reason'] is None and _valid_token_count(tokens['input_tokens'])
            and _valid_token_count(tokens['output_tokens']))


def _status(row):
    if row['model'] is None or row['is_probe']:
        return 'unknown'
    state, outcome = row['state'], row['outcome']
    exempt = row['usage_exempt_reason']
    if state == 'COMPLETED' and outcome == 'SUCCEEDED':
        if row['receipt_id'] is not None:
            return 'final' if exempt is None and _valid_receipt(row) else 'unknown'
        if exempt == 'LEGACY_OCR_PASSTHROUGH' and row['model'] not in TOKEN_ONLY_MODELS:
            return 'no_usage'
        return 'unknown'
    if row['receipt_id'] is not None or exempt is not None:
        return 'unknown'
    if state == 'DISPATCHING' and outcome is None and row['in_time']:
        return 'pending'
    if state == 'COMPLETED' and outcome == 'REJECTED':
        return 'no_usage'
    if state == 'RESOLVED' and row['never_started']:
        return 'no_usage'
    return 'unknown'


def _item(row):
    status = _status(row)
    return {'source_type': 'sync', 'model': external_model_id(row['model']),
            'created_at': row['created_at'].astimezone(timezone.utc).isoformat(),
            'status': status, 'usage': external_record(row['receipt']) if status == 'final' else None}


# A single statement fixes both the snapshot and the deadline cutoff for the page.
# Page the links first so missing or conflicting evidence cannot hide a call.
_PAGE = """
    WITH page AS (
        SELECT id, project, source_id, created_at FROM usage_request_links
        WHERE project=%s AND request_id_digest=%s AND id>%s ORDER BY id LIMIT %s
    )
    SELECT p.id, p.source_id, p.created_at, a.model, a.state, a.outcome, a.is_probe,
           a.usage_exempt_reason, a.deadline > statement_timestamp() AS in_time,
           (a.execution_guard AND a.guard_scope IS NOT NULL AND NOT a.guard_conflict
            AND a.gpu_uuid IS NULL AND a.gpu_instance IS NULL AND a.gpu_finished_at IS NULL
            AND a.unknown_since IS NULL) AS never_started,
           r.id AS receipt_id, r.receipt
    FROM page p
    LEFT JOIN sync_activity a ON a.token=p.source_id AND a.project=p.project
    LEFT JOIN ocr_usage_records r ON r.source_id=p.source_id AND r.source_type='sync' AND r.project=p.project
    ORDER BY p.id
"""


def lookup(db, project, request_id, limit, cursor):
    if not REQUEST_ID.fullmatch(request_id):
        raise ServiceError('INPUT_INVALID', 'Invalid usage request ID', 422)
    digest = request_digest(project, request_id)
    after = _position(cursor, digest)
    with db.transaction() as c:
        rows = c.execute(_PAGE, (project, digest, after, limit + 1)).fetchall()
    if not rows and cursor is None:
        raise ServiceError('NOT_FOUND', 'No matching usage request', 404)
    more = len(rows) > limit
    return {'items': [_item(row) for row in rows[:limit]], 'has_more': more,
            'next_cursor': _cursor(digest, rows[limit - 1]['id']) if more else None}
