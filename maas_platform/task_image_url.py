"""Bounded pre-admission input fetch; no network waits under global/file locks."""
import asyncio
import hashlib
from contextlib import contextmanager
import psycopg
from .documents import DOCUMENT_MEDIA_TYPES, MAX_DOCUMENT_IMAGE_BYTES, MAX_PDF_BYTES, PDF_HEADER, validate_document_input
from .errors import ServiceError
from .image_fetch import PublicImageFetcher, image_url
from .consumer_ocr import validate_image
from .task_submission import existing_submission

MAX_GLOBAL_DOWNLOADS = 4
MAX_PROJECT_DOWNLOADS = 4
DOWNLOAD_SECONDS = 10


def lock_key(*parts):
    # Namespaced and length-delimited; never persist or log raw/signed URLs.
    value=''.join(str(len(p))+':'+p for p in ('maas-task-image-url-v1',*parts))
    return int.from_bytes(hashlib.sha256(value.encode()).digest()[:8], 'big', signed=True)


@contextmanager
def download_slot(database_url, project, idem):
    # Dedicated session: automatic release on exit/disconnect, no transaction
    # spanning the network wait, no new state table or long-lived lock owner.
    with psycopg.connect(database_url, autocommit=True, connect_timeout=5,
                         options='-c statement_timeout=2000 -c lock_timeout=1000') as conn:
        def take(key):return conn.execute('SELECT pg_try_advisory_lock(%s)',(key,)).fetchone()[0]
        if not take(lock_key('idem',project,idem)):
            raise ServiceError('IDEMPOTENCY_IN_PROGRESS','Same-key image preparation is in progress; retry the same request later',409,True)
        for scope,count in ((('project',project),MAX_PROJECT_DOWNLOADS),(('global',),MAX_GLOBAL_DOWNLOADS)):
            if not any(take(lock_key(*scope,str(i))) for i in range(count)):
                raise ServiceError('IMAGE_FETCH_CAPACITY','Image download capacity reached',429,True)
        yield


async def fetch_image(url, limit, **options):
    try:
        async with asyncio.timeout(DOWNLOAD_SECONDS):
            return await PublicImageFetcher().fetch(url, limit, **options)
    except TimeoutError:
        raise ServiceError('IMAGE_FETCH_TIMEOUT','Image preparation exceeded download budget',408) from None


def submit_url(service, identity, body, idem, model, inp, params, *, source='image'):
    from .service import fingerprint
    url = inp[source][source + '_url']
    image_url(url)
    digest,previous=service.submission_hashes(body,model)
    def preflight():
        with service.db.transaction() as conn:
            old=existing_submission(conn,identity.project,body.model,idem,digest,previous)
            if old:
                return service.public(old),False
            revision=conn.execute('SELECT capacity_policy_hash FROM maintenance WHERE id=1').fetchone()['capacity_policy_hash']
            service.check_queue(conn, identity.project, body.model, revision)
            # An early lower-bound check only; final byte-accurate check remains atomic.
            service.check_storage(conn,identity.project,0)
        service.store.ensure_space()
    old=preflight()
    if old:return old
    with download_slot(service.db.url,identity.project,idem):
        old=preflight()
        if old:return old
        limit = service.settings.max_input_bytes
        options = {}
        if source == 'document':
            limit = min(limit, MAX_DOCUMENT_IMAGE_BYTES)
            options['accept'] = ','.join(DOCUMENT_MEDIA_TYPES)
            options['pdf_limit'] = MAX_PDF_BYTES
        raw = asyncio.run(fetch_image(url, limit, **options))
        if source == 'document' and raw.startswith(PDF_HEADER):
            limit = MAX_PDF_BYTES
        else:
            limit = min(limit, service.settings.max_input_bytes)
        if not raw or len(raw) > limit:
            raise ServiceError('INPUT_SIZE', 'Empty or oversized input file', 413)
        media = validate_document_input(raw, params['dpi']) if source == 'document' else validate_image(raw)
        fresh=service.auth.for_task(identity.credential_id,identity.project)
        current=service.model(body.model);service.auth.authorize(fresh,body.model,current)
        if fingerprint(current)!=fingerprint(model):
            raise ServiceError('MODEL_REVISION_CHANGED','Model changed during input preparation',409)
        return service._accept(fresh,body,idem,model,inp,params,None,(raw,media))
