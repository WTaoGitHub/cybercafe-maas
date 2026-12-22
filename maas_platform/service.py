import hashlib, json, time, uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from .artifacts import ArtifactStore, serialized_artifacts, lifecycle_lock
from .db import Database
from .documents import DOCUMENT_MEDIA_TYPES, MAX_DIRECT_DOCUMENT_BYTES, validate_document_input
from .errors import ServiceError
from .adapters import adapter_for, supports_async
from .artifact_gc import ArtifactGC
from .metering import decode_usage_cursor, encode_usage_cursor, usage_filter_fingerprint
from .model_ids import catalog_model_id
from .schemas import default_task_timeout
from . import diagnostics as diag
from .capacity_trace import Decisions, task_fields
from .capacity_admission import Admission, configuration, queue_counts, read_budget, unavailable
from .quarantine import save_scope, blocks, unresolved
from .task_submission import existing_submission

ACTIVE = ('QUEUED', 'RETRY_WAIT', 'RUNNING', 'CANCEL_REQUESTED')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class TaskService:
    def __init__(self, settings, auth):
        self.settings, self.auth = settings, auth
        self.db = Database(settings.database_url)
        self.store = ArtifactStore(settings)
        self.gc = ArtifactGC(self)

    def catalog(self):
        try:
            return self.settings.catalog()
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            raise ServiceError('MODEL_CATALOG_INVALID', 'Model catalog unavailable or ambiguous', 503) from None

    def model(self, name):
        value = self.catalog().get(name)
        if value is None:
            raise ServiceError('MODEL_NOT_FOUND', 'Model capability not registered', 404)
        return value

    def check_storage(self, c, project, size):
        # Called under the cross-process artifact lifecycle lock, including commit.
        row=c.execute("SELECT coalesce(sum(size),0) total, coalesce(sum(size) FILTER (WHERE project=%s),0) own FROM artifacts WHERE deleted_at IS NULL",(project,)).fetchone()
        if row['total']+size>self.settings.max_storage_bytes or row['own']+size>self.settings.max_project_storage_bytes:
            raise ServiceError('STORAGE_QUOTA','Artifact storage quota reached; clean expired files or raise quota',429,True)

    def authorize_pdf_upload(self, identity):
        catalog = self.catalog()
        allowed = [name for name, model in catalog.items()
                   if name in identity.models and model['driver'] == 'gpustack.document_ocr']
        if not allowed:
            raise ServiceError('MEDIA_TYPE', 'PDF upload requires an authorized document model', 415)
        self.auth.authorize(identity, allowed[0], catalog[allowed[0]])

    def upload(self, identity, data, media_type):
        from .documents import MAX_PDF_BYTES, validate_pdf
        limit = MAX_PDF_BYTES if media_type == 'application/pdf' else self.settings.max_input_bytes
        if not data or len(data) > limit:
            raise ServiceError('INPUT_SIZE', 'Empty or oversized input', 413)
        if media_type == 'application/pdf':
            self.authorize_pdf_upload(identity)
            validate_pdf(data)
        elif media_type not in ('image/png', 'image/jpeg', 'text/plain', 'application/json', 'application/octet-stream'):
            raise ServiceError('MEDIA_TYPE', 'Unsupported upload media type', 415)
        return self._register_input(identity, media_type, len(data), lambda: self.store.put(data))

    def publish_pdf_upload(self, identity, temp, file, digest):
        from .documents import validate_pdf
        file.flush()
        validate_pdf(temp)
        return self._register_input(identity, 'application/pdf', file.tell(),
                                    lambda: self.store.publish(temp, file, digest))

    @serialized_artifacts
    def _register_input(self, identity, media_type, size, publish):
        with self.db.transaction() as c:
            self.check_storage(c, identity.project, size)
            record = publish()
            c.execute("INSERT INTO artifacts(id,project,kind,media_type,size,sha256,expires_at) VALUES(%s,%s,'input',%s,%s,%s,now()+%s*interval '1 second')",
                      (record['id'], identity.project, media_type, record['size'], record['sha256'], self.settings.input_ttl_seconds))
        # Orphan GC handles unreferenced files after a transaction failure or uncertain commit.
        return record

    def submit(self, identity, body, idem):
        if not idem or len(idem) > 128:
            raise ServiceError('IDEMPOTENCY_REQUIRED', 'Supply Idempotency-Key (1..128 characters)')
        model = self.model(body.model); self.auth.authorize(identity, body.model, model)
        if not supports_async(model['driver']):
            raise ServiceError('ASYNC_UNSUPPORTED', 'Use a supported synchronous endpoint for this model', 422)
        if 'timeout_seconds' not in body.model_fields_set:
            body = body.model_copy(update={'timeout_seconds': default_task_timeout(model['driver'])})
        try:
            inp, params, art_id = adapter_for(model['driver']).validate(body.input, body.parameters)
        except ValidationError:
            raise ServiceError('INPUT_INVALID', 'Input or parameters do not match model schema', 422)
        inline = None
        if model['driver'] in ('gpustack.ocr', 'gpustack.ovisocr3', 'gpustack.document_ocr'):
            source = 'document' if model['driver'] == 'gpustack.document_ocr' else 'image'
            if source + '_url' in inp[source]:
                from .task_image_url import submit_url
                return submit_url(self, identity, body, idem, model, inp, params, source=source)
            if source + '_base64' in inp[source]:
                from .consumer_ocr import decode_base64, validate_image
                value = inp[source][source + '_base64']
                if source == 'document':
                    limit = min(self.settings.max_input_bytes, MAX_DIRECT_DOCUMENT_BYTES)
                    raw, declared = decode_base64(value, limit, DOCUMENT_MEDIA_TYPES)
                    media = validate_document_input(raw, params['dpi'], declared)
                else:
                    raw, declared = decode_base64(value, self.settings.max_input_bytes)
                    media = validate_image(raw, declared)
                inline = (raw, media)
        return self._accept(identity,body,idem,model,inp,params,art_id,inline)

    @staticmethod
    def submission_hashes(body, model):
        data = body.model_dump()
        # Replaying an old request with the field omitted must find the same task.
        previous = None
        if 'max_attempts' not in body.model_fields_set:
            previous = fingerprint({**data, 'max_attempts': 1 if model['driver'] == 'gpustack.document_ocr' else 3})
        return fingerprint(data), previous

    def _accept(self, identity, body, idem, model, inp, params, art_id, inline):
        request_hash, previous = self.submission_hashes(body, model)
        with lifecycle_lock(self.store) if inline is not None else nullcontext():
            with self.db.transaction() as c:
                revision = c.execute('SELECT capacity_policy_hash FROM maintenance WHERE id=1 FOR UPDATE').fetchone()['capacity_policy_hash']
                old = existing_submission(c, identity.project, body.model, idem, request_hash, previous)
                if old:
                    return self.public(old), False
                self.store.ensure_space()
                self.check_queue(c, identity.project, body.model, revision)
                if inline is not None:
                    raw, media = inline
                    self.check_storage(c, identity.project, len(raw))
                    record = self.store.put(raw)
                    c.execute("INSERT INTO artifacts(id,project,kind,media_type,size,sha256,expires_at) VALUES(%s,%s,'input',%s,%s,%s,now()+%s*interval '1 second')",
                              (record['id'], identity.project, media, record['size'], record['sha256'], self.settings.input_ttl_seconds))
                    art_id = record['id']
                    source = 'document' if model['driver'] == 'gpustack.document_ocr' else 'image'
                    inp = {**inp, source: {'artifact_id': art_id}}
                    # Never delete on an ambiguous commit; orphan GC reconciles unreferenced files.
                if art_id:
                    row = c.execute('SELECT * FROM artifacts WHERE id=%s AND project=%s AND kind=\'input\' AND deleted_at IS NULL AND expires_at>now() FOR UPDATE', (art_id, identity.project)).fetchone()
                    if not row:
                        raise ServiceError('INPUT_NOT_FOUND', 'Input artifact unavailable', 404)
                    if model['driver'] == 'gpustack.document_ocr':
                        if row['media_type'] == 'application/pdf':
                            from .documents import validate_pdf_dpi
                            validate_pdf_dpi(params['dpi'])
                        elif row['media_type'] not in ('image/png', 'image/jpeg'):
                            raise ServiceError('MEDIA_TYPE', 'Document task requires a PDF, PNG or JPEG artifact', 415)
                ident = 'task_' + uuid.uuid4().hex
                row = c.execute("""INSERT INTO tasks(id,project,credential_id,idempotency_key,request_hash,model,revision,model_fingerprint,input,parameters,input_artifact_id,state,max_attempts,deadline)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'QUEUED',%s,now()+%s*interval '1 second') RETURNING *""",
                    (ident, identity.project, identity.credential_id, idem, request_hash, body.model, model['revision'], fingerprint(model), Jsonb(inp), Jsonb(params), art_id, body.max_attempts, body.timeout_seconds)).fetchone()
                return self.public(row), True

    def check_queue(self, c, project, model, revision):
        if revision:
            policy, aliases, local_revision = configuration(self.settings)
            key = aliases.get(model)
            if local_revision != revision or key is None:
                raise unavailable()
            pool = policy.pools[key]
            counts = queue_counts(c, project, list(pool.routes))
            full = counts['pool'] >= pool.queue_limit
        else:
            counts = c.execute("SELECT count(*) total,count(*) FILTER(WHERE project=%s) own "
                               "FROM tasks WHERE state IN ('QUEUED','RETRY_WAIT')", (project,)).fetchone()
            full = False
        if full or counts['total'] >= self.settings.max_queued or counts['own'] >= self.settings.max_project_queued:
            raise ServiceError('QUEUE_FULL', 'Task queue capacity reached', 429, True)

    def usage(self, identity, ident, *, task=False):
        with self.db.transaction() as c:
            if task:
                found=c.execute('SELECT id FROM tasks WHERE id=%s AND project=%s',(ident,identity.project)).fetchone()
                if not found:raise ServiceError('NOT_FOUND','Task not found',404)
                row=c.execute("SELECT receipt FROM ocr_usage_records WHERE source_type='task' AND source_id=%s AND project=%s",(ident,identity.project)).fetchone()
            else:
                row=c.execute('SELECT receipt FROM ocr_usage_records WHERE id=%s AND project=%s',(ident,identity.project)).fetchone()
            if not row:raise ServiceError('USAGE_NOT_AVAILABLE','No final usage record is available',404)
            return row['receipt']

    def list_usages(
        self,
        identity,
        *,
        start_time=None,
        end_time=None,
        source_type=None,
        model=None,
        limit=100,
        cursor=None,
    ):
        if start_time is not None:
            if start_time.tzinfo is None:
                raise ServiceError('INPUT_INVALID', 'Timestamps must include a timezone offset', 422)
            start_time = start_time.astimezone(timezone.utc)
        if end_time is not None:
            if end_time.tzinfo is None:
                raise ServiceError('INPUT_INVALID', 'Timestamps must include a timezone offset', 422)
            end_time = end_time.astimezone(timezone.utc)
        if start_time is not None and end_time is not None and start_time >= end_time:
            raise ServiceError('INPUT_INVALID', 'end_time must be after start_time', 422)
        if source_type is not None and source_type not in ('task', 'sync'):
            raise ServiceError('INPUT_INVALID', 'Invalid source_type', 422)
        normalized_model = None
        if model is not None:
            if not isinstance(model, str) or not model.strip() or len(model) > 128:
                raise ServiceError('INPUT_INVALID', 'Invalid model filter', 422)
            catalog = self.catalog()
            normalized_model = catalog.historical.get(model, catalog_model_id(model))
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ServiceError('INPUT_INVALID', 'limit must be an integer between 1 and 500', 422)

        filter_fp = usage_filter_fingerprint(start_time, end_time, source_type, normalized_model)
        cursor_at = cursor_id = None
        if cursor is not None:
            cursor_at, cursor_id = decode_usage_cursor(cursor, filter_fp)

        conditions = ['project=%s']
        params = [identity.project]
        if start_time is not None:
            conditions.append('created_at>=%s')
            params.append(start_time)
        if end_time is not None:
            conditions.append('created_at<%s')
            params.append(end_time)
        if source_type is not None:
            conditions.append('source_type=%s')
            params.append(source_type)
        if normalized_model is not None:
            conditions.append("receipt->>'model'=%s")
            params.append(normalized_model)
        if cursor_at is not None:
            conditions.append('(created_at, id) > (%s, %s)')
            params.extend((cursor_at, cursor_id))
        params.append(limit + 1)

        sql = (
            'SELECT id, created_at, receipt FROM ocr_usage_records '
            f"WHERE {' AND '.join(conditions)} "
            'ORDER BY created_at ASC, id ASC LIMIT %s'
        )
        with self.db.transaction() as c:
            rows = c.execute(sql, tuple(params)).fetchall()

        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = encode_usage_cursor(page[-1]['created_at'], page[-1]['id'], filter_fp) if has_more else None
        return {
            'items': [row['receipt'] for row in page],
            'next_cursor': next_cursor,
            'has_more': has_more,
        }

    def get(self, identity, ident):
        with self.db.transaction() as c:
            row = c.execute("""SELECT t.*, u.receipt AS usage, b.state AS execution_state,
                i.expires_at AS input_expires_at, i.deleted_at AS input_deleted_at,
                r.expires_at AS result_expires_at, r.deleted_at AS result_deleted_at
                FROM tasks t LEFT JOIN ocr_usage_records u
                  ON u.project=t.project AND u.source_type='task' AND u.source_id=t.id
                  AND t.state='SUCCEEDED'
                LEFT JOIN task_attempts a ON a.task_id=t.id AND a.attempt=t.attempts
                LEFT JOIN backend_activity b ON b.token=a.token
                LEFT JOIN artifacts i ON i.id=t.input_artifact_id AND i.project=t.project AND i.kind='input'
                LEFT JOIN artifacts r ON r.id=t.result_artifact_id AND r.project=t.project AND r.kind='result'
                WHERE t.id=%s AND t.project=%s""",
                (ident, identity.project)).fetchone()
        if not row:
            raise ServiceError('NOT_FOUND', 'Task not found', 404)
        now = datetime.now(timezone.utc)
        return {
            **self.public(row),
            'usage': row['usage'],
            'execution_state': row['execution_state'],
            'input_artifact': self._artifact_summary(
                row['input_artifact_id'], row['input_expires_at'], row['input_deleted_at'], now),
            'result_artifact': self._artifact_summary(
                row['result_artifact_id'], row['result_expires_at'], row['result_deleted_at'], now),
        }

    @staticmethod
    def _artifact_summary(ident, expires_at, deleted_at, now):
        if ident is None:
            return None
        if expires_at is None:
            return {'id': None, 'expires_at': None, 'deleted_at': None, 'status': 'METADATA_UNAVAILABLE'}
        if deleted_at is not None:
            status = 'DELETED'
        elif expires_at <= now:
            status = 'EXPIRED'
        else:
            status = 'AVAILABLE'
        return {'id': ident, 'expires_at': expires_at, 'deleted_at': deleted_at, 'status': status}

    @staticmethod
    def public(row):
        return {k: row[k] for k in ('id','model','revision','state','attempts','result_artifact_id','error_code','deadline','created_at','updated_at')}

    def cancel(self, identity, ident, *, request_id=None):
        with self.db.transaction() as c:
            row = c.execute('SELECT * FROM tasks WHERE id=%s AND project=%s FOR UPDATE', (ident, identity.project)).fetchone()
            if not row: raise ServiceError('NOT_FOUND', 'Task not found', 404)
            if row['state'] in ('QUEUED','RETRY_WAIT'):
                state = 'CANCELLED'
            elif row['state'] == 'RUNNING': state = 'CANCEL_REQUESTED'
            else: state = row['state']
            updated = c.execute('UPDATE tasks SET state=%s,updated_at=now() WHERE id=%s RETURNING *', (state, ident)).fetchone()
            result = self.public(updated)
        if state != row['state']:
            diag.emit('task_settled', lambda: dict(
                task_id=updated['id'], task_state=state, commit='ack', receipt='not_written',
                **({'request_id': request_id} if request_id else {})))
        return result

    def artifact(self, identity, ident):
        with self.db.transaction() as c:
            row = c.execute('SELECT * FROM artifacts WHERE id=%s AND project=%s FOR SHARE', (ident, identity.project)).fetchone()
            if not row: raise ServiceError('NOT_FOUND', 'Artifact not found', 404)
            if row['deleted_at'] or row['expires_at'] <= datetime.now(timezone.utc):
                raise ServiceError('RESULT_EXPIRED', 'Artifact expired', 410)
            try: data = self.store.path(ident).read_bytes()
            except OSError: raise ServiceError('ARTIFACT_UNAVAILABLE', 'Artifact file unavailable', 503, True)
            if len(data) != row['size'] or hashlib.sha256(data).hexdigest() != row['sha256']:
                raise ServiceError('ARTIFACT_CORRUPT', 'Artifact integrity check failed', 503)
            return data, row['media_type']

    def read_task_input(self, task):
        # An active task pins its input even if the upload TTL has elapsed.
        with self.db.transaction() as c:
            row = c.execute("""SELECT a.* FROM artifacts a JOIN tasks t ON t.input_artifact_id=a.id
                WHERE t.id=%s AND t.token=%s AND t.project=a.project
                AND t.state IN ('RUNNING','CANCEL_REQUESTED') AND t.lease_until>now()
                AND a.deleted_at IS NULL FOR SHARE OF a""", (task['id'],task['token'])).fetchone()
            if not row: raise ServiceError('INPUT_NOT_FOUND','Pinned task input unavailable',404)
            try: data = self.store.path(row['id']).read_bytes()
            except OSError: raise ServiceError('ARTIFACT_UNAVAILABLE','Input unavailable',503,True)
            if len(data)!=row['size'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
                raise ServiceError('ARTIFACT_CORRUPT','Input integrity check failed',503)
            return data,row['media_type']

    def claim(self, *, legacy_slot=True, automatic_slot=True, decisions=None):
        with self.db.transaction() as c:
            maintenance = c.execute('SELECT * FROM maintenance WHERE id=1 FOR UPDATE').fetchone()
            revision = maintenance['capacity_policy_hash']
            if revision:
                self.expire_queued(c)
            if maintenance['paused']: return None
            self.expire_sync(c)
            if revision:
                admission = Admission(c, self.settings, revision, include_preparing=True)
                if not admission.budget or not (automatic_slot if admission.automatic else legacy_slot):
                    return None
                if any(r['dispatch_route'] is None for r in admission.unknown):
                    return None
                ready = "state IN ('QUEUED','RETRY_WAIT') AND next_run<=clock_timestamp() AND deadline>clock_timestamp()"
                pairs = c.execute(f'''SELECT DISTINCT ON (project, model) project, model, id
                    FROM tasks WHERE {ready} ORDER BY project, model, created_at, id''').fetchall()
                catalog = self.settings.catalog() if admission.unknown else {}
                eligible = []
                for r in pairs:
                    if not admission.allows(r['model'], r['project'], asynchronous=True):
                        if decisions is not None:
                            decisions.record(admission, 'async_claim', r['model'], r['project'], None,
                                             task_id=r['id'])
                    elif (admission.gpustack_routed or
                          admission.dispatch(r['model'], catalog.get(r['model'], {}).get('upstream_model', ''))[2] is None):
                        eligible.append((r['project'], r['model']))
                if not eligible:
                    return None
                projects, models = zip(*eligible)
                row = c.execute(f'''SELECT * FROM tasks WHERE {ready} AND (project,model) IN
                    (SELECT * FROM unnest(%s::text[],%s::text[]))
                    ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1''', (list(projects), list(models))).fetchone()
                if not admission.fresh(c):
                    return None
            else:
                if not legacy_slot:
                    return None
                unknown = unresolved(c)
                if any(row['dispatch_route'] is None for row in unknown):
                    return None
                catalog = self.settings.catalog() if unknown else {}
                self.expire_queued(c)
                running = c.execute('SELECT count(*) AS n FROM inference_slots').fetchone()['n']
                if running >= self.settings.max_running: return None
                blocked = {row['model'] for row in unknown}
                blocked.update(name for name, model in catalog.items()
                               if blocks(unknown, name, model.get('upstream_model'), None))
                row = c.execute("""SELECT * FROM tasks t WHERE state IN ('QUEUED','RETRY_WAIT') AND next_run<=now() AND deadline>now()
                    AND NOT (t.model=ANY(%s::text[]))
                    AND (SELECT count(*) FROM inference_slots s WHERE s.project=t.project) < %s
                    ORDER BY created_at FOR UPDATE OF t SKIP LOCKED LIMIT 1""", (list(blocked), self.settings.max_project_running,)).fetchone()
            if not row: return None
            # A broken release must not consume an attempt or take an execution slot.
            self.catalog()
            token = uuid.uuid4().hex
            row = c.execute("""UPDATE tasks SET state='RUNNING',attempts=attempts+1,token=%s,
                lease_until=least(deadline,clock_timestamp()+%s*interval '1 second'),updated_at=now()
                WHERE id=%s RETURNING *""", (token, self.settings.lease_seconds, row['id'])).fetchone()
            c.execute("INSERT INTO task_attempts(token,task_id,attempt,state) VALUES(%s,%s,%s,'RUNNING')", (token, row['id'], row['attempts']))
            if revision and decisions is not None:
                decisions.record(admission, 'async_claim', row['model'], row['project'], 'claimed', task_id=row['id'], token=token)
            return row

    def begin_backend(self, task, draining=None, *, validate_route=None):
        """Persist intent before sending bytes; an uncertain commit never permits a send."""
        with Decisions() as decisions, self.db.transaction() as c:
            maintenance = c.execute('SELECT * FROM maintenance WHERE id=1 FOR UPDATE').fetchone()
            if maintenance['paused']:
                raise ServiceError('MAINTENANCE_PAUSED', 'Inference dispatch is paused', 503)
            self.expire_sync(c)
            row = c.execute("""SELECT *, deadline>clock_timestamp() timely FROM tasks WHERE id=%s AND token=%s
                AND state IN ('RUNNING','CANCEL_REQUESTED') AND lease_until>clock_timestamp() FOR UPDATE""", (task['id'], task['token'])).fetchone()
            if not row:
                raise ServiceError('INTERRUPTED', 'Attempt is no longer eligible for dispatch')
            model = self.model(row['model'])
            if fingerprint(model) != row['model_fingerprint']:
                raise ServiceError('MODEL_REVISION_CHANGED', 'Registered model configuration changed')
            route = model.get('upstream_model') or ''
            pool_id = gpu = admission = None
            revision = maintenance['capacity_policy_hash']
            allowed = row['timely'] and row['state'] == 'RUNNING'
            reason = None
            if not revision and blocks(unresolved(c), row['model'], route, None):
                reason = 'BACKEND_QUARANTINED'
            if revision and allowed:
                try:
                    admission = Admission(c, self.settings, revision, include_preparing=False)
                    pool_id = admission.pool_ids.get(row['model'])
                    allowed = admission.allows(row['model'], row['project'], asynchronous=True) and admission.fresh(c)
                    route, gpu, reason = admission.dispatch(row['model'], route)
                except ServiceError as exc:
                    if exc.code != 'CAPACITY_UNAVAILABLE':
                        raise
                    allowed = False
            if draining is not None and draining():
                raise ServiceError('EXECUTOR_DRAINING', 'Executor is draining', 503)
            routed = bool(admission and admission.gpustack_routed)
            if model.get('runtime_recovery') and not (routed or gpu or admission and admission.pool(row['model']).get('processes')):
                reason = reason or 'CAPACITY_REDUCED'
            if allowed and reason is None:
                if validate_route is not None:
                    validate_route(route)
                scope = save_scope(c, admission.pool(row['model'])) if admission else None
                inserted = c.execute('''INSERT INTO backend_activity(token,task_id,state,dispatch_route,dispatch_pool_id,
                    execution_guard,dispatch_gpu_uuid,guard_scope,gpustack_routed)
                    SELECT token,id,'DISPATCHING',%s,%s,%s,%s,%s,%s FROM tasks WHERE id=%s
                    AND lease_until>clock_timestamp() AND deadline>clock_timestamp()''',
                    (route, pool_id, model.get('execution_guard', False), gpu, scope, routed, task['id'])).rowcount
                if inserted:
                    if admission:
                        decisions.record(admission, 'async_dispatch', row['model'], row['project'], 'authorized',
                                         task_id=row['id'], token=row['token'])
                    return route
            defer_reason = reason
            if not defer_reason:
                defer_reason = (admission.async_denial(row['model'], row['project'])
                                if (admission and admission.fresh(c)) else 'CAPACITY_REDUCED')
            deferred = (revision or reason) and self._defer(c, row, defer_reason)
            if not deferred:
                raise ServiceError('INTERRUPTED', 'Attempt is no longer eligible for dispatch')
            if admission:
                decisions.record(admission, 'async_dispatch', row['model'], row['project'], defer_reason,
                                 task_id=row['id'], token=row['token'])
        self._report_deferred(task, deferred, defer_reason)
        raise ServiceError('DISPATCH_DEFERRED', 'Unsent dispatch has been deferred', 503, True)

    @staticmethod
    def expire_queued(c):
        c.execute("UPDATE tasks SET state='FAILED',error_code='DEADLINE_EXCEEDED',updated_at=clock_timestamp() "
                  "WHERE state IN ('QUEUED','RETRY_WAIT') AND deadline<=clock_timestamp()")

    def complete_backend(self, task):
        # The owning request proved completion for this exact transport attempt.
        with self.db.transaction() as c:
            c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')
            completed = c.execute("""UPDATE backend_activity SET state='COMPLETED',updated_at=now(),
                      resolution_reason=CASE WHEN state='UNKNOWN' THEN 'Transport confirmed completion' ELSE resolution_reason END
                      WHERE token=%s AND task_id=%s AND NOT execution_guard AND state IN ('DISPATCHING','UNKNOWN')""", (task['token'], task['id']))
            if not completed.rowcount and c.execute("""SELECT 1 FROM backend_activity b, maintenance m
                    WHERE b.token=%s AND b.task_id=%s AND b.state='UNKNOWN' AND m.id=1
                    AND (b.gpustack_routed OR m.record_unknown_only)""", (task['token'], task['id'])).fetchone():
                raise ServiceError('UNKNOWN_BACKEND_ACTIVITY', 'Request already recorded as unknown', 503)

    def defer_dispatch(self, task, reason='MAINTENANCE_PAUSED'):
        """Return an unsent attempt to the queue without spending an execution retry."""
        if reason not in ('MAINTENANCE_PAUSED', 'EXECUTOR_DRAINING'):
            raise ValueError('Unsupported unsent deferral reason')
        with self.db.transaction() as c:
            c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')
            row = c.execute("SELECT * FROM tasks WHERE id=%s AND token=%s AND state IN ('RUNNING','CANCEL_REQUESTED') AND lease_until>now() FOR UPDATE", (task['id'],task['token'])).fetchone()
            deferred = row and self._defer(c, row, reason)
        if deferred:
            self._report_deferred(task, deferred, reason)
        return bool(deferred)

    @staticmethod
    def _report_deferred(task, state, reason):
        diag.emit('task_deferred', lambda: dict(task_fields(task), reason=reason,
                                                task_state=state, attempt_state='DEFERRED'))

    @staticmethod
    def _defer(c, row, reason):
        if c.execute('SELECT 1 FROM backend_activity WHERE token=%s', (row['token'],)).fetchone():
            return False
        expired = c.execute('SELECT %s<=clock_timestamp() expired', (row['deadline'],)).fetchone()['expired']
        state = 'CANCELLED' if row['state']=='CANCEL_REQUESTED' else ('FAILED' if expired else 'QUEUED')
        code = 'DEADLINE_EXCEEDED' if state=='FAILED' else None
        c.execute("UPDATE task_attempts SET state='DEFERRED',error_code=%s,ended_at=now() WHERE token=%s", (reason,row['token']))
        delay = 1 if reason in ('CAPACITY_REDUCED', 'BACKEND_QUARANTINED', 'SYNC_PRIORITY') else 0
        c.execute("UPDATE tasks SET state=%s,error_code=%s,token=NULL,lease_until=NULL,next_run=now()+%s*interval '1 second',updated_at=now() WHERE id=%s", (state,code,delay,row['id']))
        return state

    def activate_isolated_capacity(self, *, at_zero=False):
        """Switch only dynamic admission while proven GPU exclusions remain in force."""
        with self.db.transaction() as c:
            m = c.execute('SELECT * FROM maintenance WHERE id=1 FOR UPDATE').fetchone()
            if m['dispatch_limits']:
                raise ServiceError('DISPATCH_LIMITS_ACTIVE', 'Clear operator limits before switching capacity mode', 409)
            self.expire_sync(c)
            unknown = unresolved(c)
            active = c.execute("""SELECT 1 FROM tasks WHERE state IN ('RUNNING','CANCEL_REQUESTED')
                UNION ALL SELECT 1 FROM sync_activity WHERE state='DISPATCHING'
                UNION ALL SELECT 1 FROM backend_activity WHERE state='DISPATCHING' LIMIT 1""").fetchone()
            if (m['paused'] or not m['capacity_policy_hash'] or active or not unknown
                    or any(not r['isolated_gpu_uuid'] for r in unknown)):
                raise ServiceError('ISOLATION_REQUIRED','Require operating dynamic mode and only located UNKNOWNs',409)
            policy, _, revision = configuration(self.settings)
            a = Admission(c, self.settings, revision, include_preparing=True, unknown=unknown)
            if (not a.budget or not a.budget.get('isolated_gpus')
                    or not all(p.gateway_verified for p in policy.pools.values())):
                raise unavailable()
            total = a.budget['global']['total']
            reason = 'Activated fresh capacity with verified physical GPU exclusions'
            if at_zero:
                pools = a.budget['pools']
                if (total != 0 or set(pools) != set(policy.pools)
                        or any(not p.guard_backend_version or pools[k]['total'] != 0
                               or pools[k].get('processes') != {} for k, p in policy.pools.items())):
                    raise unavailable()
                reason = 'Activated zero capacity with verified GPU exclusions and mandatory guards on every pool'
            elif total <= 0:
                raise unavailable()
            if not a.fresh(c):
                raise unavailable()
            generation = c.execute("""UPDATE maintenance SET capacity_policy_hash=%s,record_unknown_only=false,generation=generation+1,
                updated_at=now() WHERE id=1 RETURNING generation""",(revision,)).fetchone()['generation']
            c.execute("""INSERT INTO maintenance_events(generation,action,reason) VALUES
                (%s,'capacity-isolated',%s)""",(generation,reason))
            return a.budget['global']

    def set_capacity_mode(self, enforce):
        with self.db.transaction() as c:
            row = c.execute('SELECT paused,capacity_policy_hash,dispatch_limits FROM maintenance WHERE id=1 FOR UPDATE').fetchone()
            if not row['paused'] or c.execute('''SELECT 1 FROM tasks
                WHERE state IN ('RUNNING','CANCEL_REQUESTED') UNION ALL SELECT 1 FROM sync_activity
                WHERE state='DISPATCHING' UNION ALL SELECT 1 FROM backend_activity WHERE state='DISPATCHING' LIMIT 1''').fetchone():
                raise ServiceError('MAINTENANCE_REQUIRED', 'Pause and drain inference before switching capacity mode', 409)
            revision = None
            ready_source = False
            if enforce:
                policy, _, revision = configuration(self.settings)
                ready_source = policy.uses_ready_replicas
                if ready_source:
                    self.settings.catalog()
                budget = read_budget(c, revision)
                if not budget or (budget.get('source') == 'gpustack_ready') != ready_source:
                    raise unavailable()
                if not ready_source and (not all(pool.gateway_verified for pool in policy.pools.values()) or not budget['global']['total']):
                    raise unavailable()
            if row['dispatch_limits'] and revision != row['capacity_policy_hash']:
                raise ServiceError('DISPATCH_LIMITS_ACTIVE', 'Clear operator limits before replacing the active capacity policy', 409)
            if not ready_source and self.has_unknown(c):
                raise ServiceError('MAINTENANCE_REQUIRED', 'Resolve outstanding attempts before enabling legacy admission', 409)
            mode = 'enforce' if enforce else 'static'
            result = c.execute('''UPDATE maintenance SET capacity_policy_hash=%s, record_unknown_only=%s,
                generation=generation+1,updated_at=now() WHERE id=1 RETURNING generation''', (revision,ready_source)).fetchone()
            c.execute("INSERT INTO maintenance_events(generation,action,reason) VALUES(%s,%s,%s)",
                      (result['generation'], 'capacity-'+mode, 'Capacity admission mode changed'))
            return mode

    def resolve_backend(self, token, reason):
        if len(reason.strip()) < 10:
            raise ValueError('Provide evidence of backend termination (at least 10 characters)')
        with self.db.transaction() as c:
            c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')
            return bool(c.execute("UPDATE backend_activity SET state='RESOLVED',resolution_reason=%s,updated_at=now() WHERE token=%s AND state='UNKNOWN' RETURNING token", (reason,token)).fetchone())

    def heartbeat(self, task):
        return bool(self.heartbeat_many((task,)))

    def heartbeat_many(self, tasks):
        if not tasks:
            return 0
        ids, tokens = zip(*[(task['id'], task['token']) for task in tasks])
        with self.db.transaction() as c:
            return c.execute('''UPDATE tasks t SET lease_until=least(t.deadline,clock_timestamp()+%s*interval '1 second')
                FROM unnest(%s::text[], %s::text[]) AS a(id, token)
                WHERE t.id=a.id AND t.token=a.token AND t.state IN ('RUNNING','CANCEL_REQUESTED')
                  AND t.lease_until>clock_timestamp() AND t.deadline>clock_timestamp()''',
                (self.settings.lease_seconds, list(ids), list(tokens))).rowcount

    def cancelled(self, task):
        with self.db.transaction() as c:
            row = c.execute('SELECT state,token,deadline,lease_until FROM tasks WHERE id=%s', (task['id'],)).fetchone()
            return (not row or row['token'] != task['token'] or row['state'] != 'RUNNING'
                    or row['deadline'] <= datetime.now(timezone.utc) or row['lease_until'] <= datetime.now(timezone.utc))

    @serialized_artifacts
    def finish(self, task, output=None, error=None, metering=None, *, publication_deadline=None, trace=None):
        if trace is not None:
            diag.isolate(trace.begin)
        written = False
        result = None
        preserve_result_file = False
        try:
            with self.db.transaction() as c:
                if output is not None:
                    data=canonical(output).encode()
                    if len(data)>self.settings.max_output_bytes:
                        error=ServiceError('OUTPUT_SIZE','Output too large')
                    else:
                        self.check_storage(c,task['project'],len(data))
                        result=self.store.put(data)
                # Serialize quarantine visibility with claim/begin_backend decisions.
                c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')
                row = c.execute('SELECT * FROM tasks WHERE id=%s FOR UPDATE', (task['id'],)).fetchone()
                if (not row or row['token'] != task['token'] or row['state'] not in ('RUNNING','CANCEL_REQUESTED')
                        or row['lease_until'] <= datetime.now(timezone.utc)):
                    return False
                activity = c.execute("SELECT state,gpustack_routed FROM backend_activity WHERE token=%s FOR UPDATE", (task['token'],)).fetchone()
                state, code, result_id = 'FAILED', error.code if error else None, None
                if activity and activity['state'] in ('DISPATCHING','UNKNOWN'):
                    state, code = self.end_uncertain_attempt(c, row, activity, bool(error and error.transient_before_grant), trace=trace)
                elif row['state'] == 'CANCEL_REQUESTED': state, code = 'CANCELLED', None
                elif row['deadline'] <= datetime.now(timezone.utc): code = 'DEADLINE_EXCEEDED'
                elif error:
                    if not activity and error.retryable:
                        used = c.execute("SELECT count(*) n FROM task_attempts WHERE task_id=%s AND state!='DEFERRED'", (row['id'],)).fetchone()['n']
                        if used < row['max_attempts']:
                            state = 'RETRY_WAIT'
                elif result:
                    state, result_id = 'SUCCEEDED', result['id']
                    c.execute("INSERT INTO artifacts(id,project,kind,media_type,size,sha256,expires_at) VALUES(%s,%s,'result','application/json',%s,%s,now()+%s*interval '1 second')", (result_id, row['project'], result['size'], result['sha256'], self.settings.result_ttl_seconds))
                    c.execute('INSERT INTO task_usage_events(task_id,project,quantity) VALUES(%s,%s,1)', (row['id'], row['project']))
                else: code = 'NO_RESULT'
                delay = 0
                if state == 'RETRY_WAIT' and code != 'UNKNOWN_BACKEND_ACTIVITY':
                    delay = min(2 ** min(row['attempts'], 5), 30)
                c.execute("UPDATE tasks SET state=%s,error_code=%s,result_artifact_id=%s,lease_until=NULL,token=NULL,next_run=now()+%s*interval '1 second',updated_at=now() WHERE id=%s", (state, code, result_id, delay, row['id']))
                if state=='SUCCEEDED' and metering is not None:
                    from .metering import persist
                    if metering['source_type']!='task' or metering['source_id']!=row['id']:
                        raise ValueError('Usage source mismatch')
                    persist(c,row['project'],metering)
                    written = True
                c.execute('UPDATE task_attempts SET state=%s,error_code=%s,ended_at=now() WHERE token=%s', (state, code, row['token']))
                if state == 'SUCCEEDED' and publication_deadline is not None and time.monotonic() >= publication_deadline:
                    raise ServiceError('RUNTIME_EXCEEDED', 'No execution time remains to publish the document')
                preserve_result_file = result_id is not None
            if trace is not None:
                diag.isolate(trace.confirmed, state, code, activity, written)
            return True
        finally:
            if result and not preserve_result_file: self.store.remove(result['id'])

    @staticmethod
    def close_uncertain(c, token, trace=None):
        row = c.execute("""UPDATE backend_activity SET state='UNKNOWN',updated_at=now()
            WHERE token=%s AND state='DISPATCHING' RETURNING state""", (token,)).fetchone()
        if row and trace is not None:
            trace.backend_state = row['state']
        return 'EXECUTION_NOT_STARTED' if row and row['state'] == 'RESOLVED' else 'UNKNOWN_BACKEND_ACTIVITY'

    def end_uncertain_attempt(self, c, row, activity, transient, trace=None):
        code = self.close_uncertain(c, row['token'], trace)
        native_unknown = activity['gpustack_routed'] and code == 'UNKNOWN_BACKEND_ACTIVITY'
        unstarted = (code == 'EXECUTION_NOT_STARTED' and transient
                     and row['model'] in self.settings.retry_unstarted_models)
        if not (native_unknown or unstarted):
            return 'FAILED', code
        if row['state'] == 'CANCEL_REQUESTED':
            return 'CANCELLED', None
        try:
            model = self.model(row['model'])
        except (OSError, ValueError, KeyError, ServiceError):
            return 'FAILED', code
        if fingerprint(model) != row['model_fingerprint']:
            return 'FAILED', 'MODEL_REVISION_CHANGED'
        budget = c.execute("""SELECT clock_timestamp() < %s AS timely, count(*) AS used
            FROM task_attempts WHERE task_id=%s AND state!='DEFERRED'""",
            (row['deadline'], row['id'])).fetchone()
        if not budget['timely']:
            return 'FAILED', 'DEADLINE_EXCEEDED'
        if budget['used'] >= row['max_attempts']:
            return 'FAILED', code
        return 'RETRY_WAIT', code

    def recover(self):
        # The previous token stays fenced while an eligible task returns to the queue.
        with self.db.transaction() as c:
            c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')
            self.expire_sync(c)
            self.expire_queued(c)
            # Existing leases issued before the deadline cap can outlive the task.
            rows = c.execute("""SELECT *, deadline<=clock_timestamp() AS overdue FROM tasks
                WHERE state IN ('RUNNING','CANCEL_REQUESTED')
                AND (lease_until<=clock_timestamp() OR deadline<=clock_timestamp())
                FOR UPDATE SKIP LOCKED""").fetchall()
            for row in rows:
                activity = c.execute("SELECT state,gpustack_routed FROM backend_activity WHERE token=%s FOR UPDATE", (row['token'],)).fetchone()
                if activity and activity['state'] in ('DISPATCHING','UNKNOWN'):
                    state, code = self.end_uncertain_attempt(c, row, activity, transient=True)
                elif activity and activity['state']=='COMPLETED': state, code = 'FAILED', 'RESULT_NOT_COMMITTED'
                elif activity: state, code = 'FAILED', 'BACKEND_RESULT_UNAVAILABLE'
                elif row['state'] == 'CANCEL_REQUESTED': state, code = 'CANCELLED', None
                elif row['overdue']: state, code = 'FAILED', 'DEADLINE_EXCEEDED'
                elif c.execute("SELECT count(*) n FROM task_attempts WHERE task_id=%s AND state!='DEFERRED'", (row['id'],)).fetchone()['n'] >= row['max_attempts']: state, code = 'FAILED', 'ATTEMPTS_EXHAUSTED'
                else: state, code = 'RETRY_WAIT', 'LEASE_EXPIRED'
                attempt_state = state if row['overdue'] else 'LEASE_EXPIRED'
                c.execute("UPDATE task_attempts SET state=%s,error_code=%s,ended_at=clock_timestamp() WHERE token=%s", (attempt_state, code, row['token']))
                c.execute('UPDATE tasks SET state=%s,error_code=%s,token=NULL,lease_until=NULL,next_run=now(),updated_at=clock_timestamp() WHERE id=%s', (state, code, row['id']))
            return len(rows)

    def cleanup(self, *, blocking=True):
        return self.gc.expired(blocking=blocking)

    def cleanup_orphans(self, *, blocking=True):
        return self.gc.orphans(blocking=blocking)

    def pause(self, paused, reason=''):
        with self.db.transaction() as c:
            row=c.execute('UPDATE maintenance SET paused=%s,reason=%s,generation=generation+1,updated_at=now() WHERE id=1 RETURNING generation', (paused, reason)).fetchone()
            c.execute('INSERT INTO maintenance_events(generation,action,reason) VALUES(%s,%s,%s)', (row['generation'],'pause' if paused else 'resume',reason))

    @staticmethod
    def expire_sync(c):
        c.execute("""UPDATE sync_activity SET state=CASE WHEN gpu_finished_at IS NULL THEN 'UNKNOWN' ELSE 'COMPLETED' END,
                     outcome='UNKNOWN',finished_at=clock_timestamp(),updated_at=clock_timestamp()
                     WHERE state='DISPATCHING' AND deadline<=clock_timestamp()""")
        c.execute("DELETE FROM sync_waiters WHERE lease_until<=clock_timestamp()")

    @staticmethod
    def has_unknown(c):
        return bool(c.execute("SELECT 1 FROM backend_activity WHERE state='UNKNOWN' UNION ALL SELECT 1 FROM sync_activity WHERE state='UNKNOWN' LIMIT 1").fetchone())

    def metrics(self):
        with self.db.transaction() as c:
            rows = c.execute('SELECT state,count(*) AS n FROM tasks GROUP BY state').fetchall()
            events = c.execute('SELECT count(*) AS n FROM task_usage_events').fetchone()['n']
            paused = c.execute('SELECT paused FROM maintenance WHERE id=1').fetchone()['paused']
            unknown = c.execute("SELECT count(*) n FROM backend_activity WHERE state='UNKNOWN'").fetchone()['n']
            sync_unknown = c.execute("SELECT count(*) n FROM sync_activity WHERE state='UNKNOWN' OR (state='DISPATCHING' AND deadline<=now() AND gpu_finished_at IS NULL)").fetchone()['n']
        return {'tasks': {r['state']:r['n'] for r in rows}, 'successful_tasks': events, 'dispatch_paused': paused, 'unknown_backend_activity': unknown, 'unknown_sync_activity':sync_unknown}
