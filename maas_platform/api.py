import asyncio, json, uuid
from datetime import datetime
from hashlib import sha256
from contextlib import asynccontextmanager
from typing import Literal
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from starlette.requests import ClientDisconnect
from . import diagnostics, usage_requests
from .capacity_trace import start_diagnostics
from .inference_trace import SyncTrace, failure
from .limits import JsonBodyLimit, json_body_limits
from .auth import AuthConnector
from .config import Settings
from .documents import MAX_PDF_BYTES
from .errors import ServiceError
from .schemas import TASK_DETAIL_PATH, ModelList, TaskCreate, TaskDetail, TaskResponse, TaskView
from .service import TaskService
from .sync_ingress import SyncIngress
from .consumer_ocr import AsyncConsumerOCRRequest, supports_shortcut
from .metering import UsageType, select_usage
from .model_ids import external_record, input_model_id
from .model_detail import ModelDetail
from .model_snapshot import load_snapshot
from .model_discovery import list_visible_models, retrieve_model
from .gpu_time_web import router as gpu_time_router
from .gpu_daily import router as gpu_daily_router
from .replica_control_web import router as replica_control_router
from .dispatch_limits import router as dispatch_limits_router
from .shutdown_events import router as shutdown_router, periodic_cleanup as shutdown_cleanup
from .pp_ocr_execution import router as pp_ocr_execution_router


def usage_request_path(request):
    path = request.scope['path']
    return path == '/maas/v1/usage-requests' or path.startswith('/maas/v1/usage-requests/')


def check_query_params(request, allowed):
    seen = set()
    for key, _ in request.query_params.multi_items():
        if key not in allowed or key in seen:
            raise ServiceError('INPUT_INVALID', 'Unsupported or duplicate query parameter', 422)
        seen.add(key)


def inference_model_id(name):
    owner = input_model_id(name)
    if owner is None:
        raise ServiceError('MODEL_NOT_FOUND', 'Model capability not registered', 404)
    return owner


def task_response(row):
    task = external_record(row)
    status = task.pop('state')
    code = task.pop('error_code')
    error = None
    if code or status == 'FAILED':
        code = code or 'TASK_FAILED'
        message = {
            'ATTEMPTS_EXHAUSTED': 'The task has no remaining attempts.',
            'EXECUTION_NOT_STARTED': 'Request closed before GPU execution started.',
            'UNKNOWN_BACKEND_ACTIVITY': 'The outcome of the backend execution could not be confirmed.',
            'BACKEND_RESULT_UNAVAILABLE': 'GPU execution ended, but its response could not be delivered.',
            'DEADLINE_EXCEEDED': 'The task exceeded its deadline.',
            'LEASE_EXPIRED': 'The previous attempt lost its execution lease.',
            'MEDIA_TYPE': 'The input file type is unsupported by the selected model.',
            'MODEL_REVISION_CHANGED': 'The registered model configuration changed before execution.',
            'NO_RESULT': 'The task ended without producing a result.',
            'OUTPUT_ENCODING': 'The inference backend sent an unsupported response encoding.',
            'OUTPUT_INVALID': 'The backend output did not match the expected result format.',
            'OUTPUT_SIZE': 'The result exceeds the configured output size limit.',
            'RESULT_NOT_COMMITTED': 'Execution completed but the result could not be committed.',
            'RUNTIME_EXCEEDED': 'The attempt exceeded its runtime limit.',
            'STORAGE_QUOTA': 'The project or service file quota was exceeded.',
            'UPSTREAM_REJECTED': 'The inference backend rejected the request.',
            'DOCUMENT_PIXELS': 'PDF exceeds the render pixel budget. Use fewer pages or 150 DPI.',
            'DOCUMENT_RENDER_SIZE': 'Rendered document exceeds the byte budget. Use fewer pages or 150 DPI.',
        }.get(code, 'Task execution reported an error.')
        error = {'code': code, 'message': message}
    return {**task, 'status': status, 'error': error}


def create_app(settings=None, auth=None, *, deployed=False):
    settings = settings or Settings.from_env()
    service = TaskService(settings, auth or AuthConnector(settings))
    @asynccontextmanager
    async def lifespan(app):
        phase = 'startup'
        if deployed:
            start_diagnostics('api', settings, catalog)
        try:
            service.db.migrate()
            stop = asyncio.Event()
            cleanup = asyncio.create_task(shutdown_cleanup(service.db, stop))
            try:
                phase = 'cleanup'
                yield
            finally:
                stop.set()
                await cleanup
        except Exception:
            if deployed:
                diagnostics.emit('operation_failed', {'stage': 'internal', 'code': phase})
            raise
        finally:
            if deployed:
                diagnostics.stop()
    app = FastAPI(title='MaaS persistent tasks', version='0.1.0', lifespan=lifespan)
    app.include_router(gpu_time_router(service.db))
    app.include_router(gpu_daily_router(service.db))
    app.include_router(replica_control_router(), include_in_schema=False)
    app.include_router(dispatch_limits_router(service), include_in_schema=False)
    app.include_router(shutdown_router(service.db, settings.shutdown_event_key_file))
    catalog = settings.catalog()
    # Settings.from_env always requires a release. An embedded app without one
    # can exercise the other APIs, but must never synthesize model details.
    snapshot = None
    if settings.model_names_file or settings.model_capabilities_file:
        path = settings.model_capabilities_file or settings.catalog_file.with_name('model-capabilities.json')
        snapshot = load_snapshot(path, catalog, settings)
    if not settings.uses_gpustack_ready():
        app.include_router(pp_ocr_execution_router(service.db, settings))
    app.state.service = service
    app.state.sync_ingress=SyncIngress(service)
    app.add_middleware(JsonBodyLimit, **json_body_limits(settings.max_input_bytes))

    @app.middleware('http')
    async def request_id(request, call_next):
        request.state.request_id = 'req_'+uuid.uuid4().hex
        response = await call_next(request)
        response.headers['X-Request-ID'] = request.state.request_id
        if usage_request_path(request) or request.scope.get('endpoint') in (get_task, list_models, get_model):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def report_failure(request, exc, status):
        if not diagnostics.enabled():
            return
        trace = getattr(request.state, 'sync_trace', None)
        if trace is not None and trace.results:
            return
        def fields():
            facts = failure(exc, getattr(request.state, 'failure_stage', None))
            facts.update(request_id=request.state.request_id, status=status)
            if trace is not None:
                facts.update({k: v for k, v in trace.fields.items() if k in diagnostics.INPUT_FIELDS})
            if hasattr(request.state, 'submitted_id'):
                facts['task_id'] = request.state.submitted_id
            return facts
        diagnostics.emit('operation_failed', fields)

    def sync_trace(request):
        if diagnostics.enabled():
            request.state.sync_trace = SyncTrace(request.state.request_id)
            return request.state.sync_trace

    @app.exception_handler(ServiceError)
    async def service_error(request, exc):
        report_failure(request, exc, exc.status)
        detail = dict(code=exc.code, message=exc.message, retryable=exc.retryable, request_id=request.state.request_id)
        if exc.timeout_phase:
            detail['timeout_phase'] = exc.timeout_phase
        if request.url.path == '/maas/v1/responses':
            kind = {401: 'authentication_error', 403: 'permission_error', 429: 'rate_limit_error'}.get(
                exc.status, 'invalid_request_error' if exc.status < 500 else 'server_error')
            detail.update(type=kind, param=getattr(exc, 'param', None))
        return JSONResponse({'error': detail}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        diagnostics.emit('operation_failed', lambda: dict(request_id=request.state.request_id,
                                                        stage='validation', code='INPUT_INVALID', status=422))
        return JSONResponse({'error': {'code':'INPUT_INVALID','message':'Request does not match schema','retryable':False,'request_id':request.state.request_id}},status_code=422)

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        diagnostics.reported(exc)
        report_failure(request, exc, 503)
        # A failure here can follow successful inference. The separate daily report
        # API shares the customer prefix but retains its own retry policy.
        path = getattr(request.scope.get('route'), 'path', request.scope['path'])
        customer_api = path == '/gpustack/v1/chat/completions' or (
            path.startswith('/maas/v1/') and not path.startswith('/maas/v1/gpu-daily-reports/')
        )
        return JSONResponse({'error': {'code': 'SERVICE_UNAVAILABLE', 'message': 'Service temporarily unavailable',
                                       'retryable': not customer_api, 'request_id': request.state.request_id}},
                            status_code=503, headers={'Cache-Control': 'no-store',
                                                      'X-Request-ID': request.state.request_id}
                            if usage_request_path(request) else None)

    async def bearer_key(authorization: str = Header(default='')):
        return authorization[7:] if authorization.startswith('Bearer ') else ''

    def identity(key=Depends(bearer_key)):
        return service.auth.authenticate(key)

    @app.get('/healthz')
    def health():
        with service.db.transaction() as c: c.execute('SELECT 1')
        return {'ok':True,'version':'0.1.0','stage':'P3-controlled-ingress-pilot'}

    @app.post('/maas/v1/chat/completions')
    @app.post('/gpustack/v1/chat/completions')
    async def synchronous(request:Request,who=Depends(identity)):
        try:body=await request.json()
        except (ValueError, RecursionError):raise ServiceError('SYNC_INPUT','Request must be JSON',422) from None
        if isinstance(body, dict) and isinstance(body.get('model'), str):
            body['model'] = inference_model_id(body['model'])
        return await app.state.sync_ingress.infer(
            who, body, request_id=request.state.request_id,
            request_id_digest=usage_requests.header_digest(who.project, request.headers),
            trace=sync_trace(request), allow_generation_chat=request.url.path == '/maas/v1/chat/completions')

    @app.post('/maas/v1/responses')
    async def responses(request: Request, who=Depends(identity)):
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            raise ServiceError('SYNC_INPUT', 'Invalid JSON request', 422) from None
        if isinstance(body, dict) and isinstance(body.get('model'), str):
            body['model'] = inference_model_id(body['model'])
        return await app.state.sync_ingress.infer(
            who, body, request_id=request.state.request_id, responses=True, trace=sync_trace(request),
            request_id_digest=usage_requests.header_digest(who.project, request.headers))

    @app.post('/maas/v1/artifacts', status_code=201)
    async def upload(request: Request, who=Depends(identity)):
        media = request.headers.get('content-type', 'application/octet-stream').split(';')[0]
        if media == 'application/pdf':
            await run_in_threadpool(service.authorize_pdf_upload, who)
            size, digest = 0, sha256()
            with service.store.stage() as (temp, file):
                try:
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        size += len(chunk)
                        if size > MAX_PDF_BYTES:
                            raise ServiceError('INPUT_SIZE', f'PDF exceeds the {MAX_PDF_BYTES:,}-byte upload limit', 413)
                        service.store.ensure_space(len(chunk))
                        file.write(chunk)
                        digest.update(chunk)
                except ClientDisconnect:
                    raise ServiceError('UPLOAD_INTERRUPTED', 'PDF upload interrupted', 400) from None
                if not size:
                    raise ServiceError('INPUT_SIZE', 'Empty PDF input', 413)
                return await run_in_threadpool(service.publish_pdf_upload, who, temp, file, digest.hexdigest())
        data=bytearray()
        async for chunk in request.stream():
            if len(data)+len(chunk)>settings.max_input_bytes:
                raise ServiceError('INPUT_SIZE','Input exceeds upload limit',413)
            data.extend(chunk)
        return await run_in_threadpool(service.upload, who, bytes(data), media)

    @app.get('/maas/v1/artifacts/{ident}')
    def download(ident: str, who=Depends(identity)):
        data,media=service.artifact(who,ident)
        return Response(data,media_type=media,headers={'Cache-Control':'no-store','Content-Disposition':'attachment'})

    def submit_task(request, body, who, idempotency_key, *, legacy_response=False):
        body = body.model_copy(update={'model': inference_model_id(body.model)})
        row,created=service.submit(who,body,idempotency_key)
        if diagnostics.enabled():
            def mapping():
                request.state.failure_stage = 'response'
                request.state.submitted_id = row['id']
                return dict(request_id=request.state.request_id, task_id=row['id'], created=created,
                            task_state=row['state'])
            diagnostics.emit('task_submitted', mapping)
        payload = external_record(row) if legacy_response else task_response(row)
        return JSONResponse(jsonable_encoder(payload),status_code=202 if created else 200,headers={'Location':'/maas/v1/tasks/'+row['id']})

    @app.post('/maas/v1/tasks', status_code=202, response_model=TaskResponse, responses={200: {'model': TaskResponse}})
    def submit(body:TaskCreate, request:Request, who=Depends(identity), idempotency_key:str=Header(default='')):
        return submit_task(request, body, who, idempotency_key)

    @app.post('/maas/v1/ocr', status_code=202, response_model=TaskView)
    def submit_ocr(body:AsyncConsumerOCRRequest, request:Request, who=Depends(identity), idempotency_key:str|None=Header(default=None)):
        catalog_name = inference_model_id(body.model)
        model = service.model(catalog_name)
        service.auth.authorize(who, catalog_name, model)
        if not supports_shortcut(model['driver']):
            raise ServiceError('INPUT_INVALID', 'This shortcut endpoint only supports the standard OCR connector; use /maas/v1/tasks', 422)
        image = {'image_url': body.image_url} if body.image_url is not None else {'image_base64': body.image_base64}
        parameters = {} if body.return_boxes else {'return_boxes': False}
        attempts = body.model_dump(include={'max_attempts'}, exclude_unset=True)
        task = TaskCreate(model=body.model, input={'image': image}, parameters=parameters, **attempts)
        key = idempotency_key
        if key is None:
            key = (request.headers.get('X-Request-ID') or '').strip() or body.request_id
            if key is None:
                key = 'ocr-' + uuid.uuid4().hex
            elif len(key) > 128:
                key = 'ocr-sha256-' + sha256(key.encode()).hexdigest()
        return submit_task(request, task, who, key, legacy_response=True)

    @app.get(TASK_DETAIL_PATH, response_model=TaskDetail)
    def get_task(ident: str, usage_type: UsageType | None = None, include_result: bool = True, who=Depends(identity)):
        row = service.get(who, ident)
        task = task_response(row)
        # Use the original receipt even if the model has left the catalog.
        usage = task['usage']
        if usage is not None:
            is_ocr = 'successful_images' in usage or 'successful_pages' in usage
            task['usage'] = external_record(select_usage(usage, usage_type))
        else:
            # Historical tasks predate OCR receipts.
            is_ocr = row['model'].startswith(('ocr.', 'document.'))
        error = task['error']
        result = None
        if include_result and is_ocr and task['status'] == 'SUCCEEDED' and task['result_artifact_id']:
            try:
                data, _ = service.artifact(who, task['result_artifact_id'])
                result = json.loads(data)['outputs']
            except ServiceError as exc:
                error = {'code': exc.code, 'message': exc.message}
            except (ValueError, KeyError, TypeError):
                error = {'code': 'ARTIFACT_CORRUPT', 'message': 'The OCR result file is invalid.'}
        return {**task, 'error': error, 'result': result}

    @app.post('/maas/v1/tasks/{ident}/cancel', response_model=TaskResponse)
    def cancel(ident: str, request: Request, who=Depends(identity)):
        return task_response(service.cancel(who, ident, request_id=request.state.request_id))

    @app.get('/maas/v1/usage-requests/{request_id}')
    def get_usage_request(
        request_id: str, request: Request,
        limit: int = Query(default=100, ge=1, le=500),
        cursor: str | None = Query(default=None, min_length=1, max_length=512),
        who=Depends(identity),
    ):
        check_query_params(request, {'limit', 'cursor'})
        return usage_requests.lookup(service.db, who.project, request_id, limit, cursor)

    ALLOWED_USAGE_LIST_PARAMS = frozenset({'start_time', 'end_time', 'source_type', 'model', 'limit', 'cursor'})

    @app.get('/maas/v1/usages')
    def list_usages(
        request: Request,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        source_type: Literal['task', 'sync'] | None = None,
        model: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        cursor: str | None = None,
        who=Depends(identity),
    ):
        check_query_params(request, ALLOWED_USAGE_LIST_PARAMS)
        page = service.list_usages(who, start_time=start_time, end_time=end_time,
                                   source_type=source_type, model=model, limit=limit, cursor=cursor)
        page['items'] = [external_record(row) for row in page['items']]
        return JSONResponse(page, headers={'Cache-Control': 'no-store'})

    @app.get('/maas/v1/usages/{ident}')
    def usage(ident: str, request: Request, who=Depends(identity)):
        if request.query_params:
            raise ServiceError('INPUT_INVALID', 'Query parameters are not supported on this endpoint', 422)
        return JSONResponse(external_record(service.usage(who, ident)), headers={'Cache-Control': 'no-store'})

    @app.get('/maas/v1/tasks/{ident}/usage')
    def task_usage(ident: str, request: Request, who=Depends(identity)):
        if request.query_params:
            raise ServiceError('INPUT_INVALID', 'Query parameters are not supported on this endpoint', 422)
        return JSONResponse(external_record(service.usage(who, ident, task=True)), headers={'Cache-Control': 'no-store'})

    @app.get('/maas/v1/models', response_model=ModelList)
    def list_models(key=Depends(bearer_key)):
        return list_visible_models(service, key)

    @app.get('/maas/v1/models/{model_id}', operation_id='getModel', response_model=ModelDetail,
             response_model_exclude_none=True)
    def get_model(model_id: str, request: Request, key=Depends(bearer_key)):
        extra = bool(request.scope['query_string'] or 'transfer-encoding' in request.headers
                     or request.headers.get('content-length', '0') != '0')
        return retrieve_model(service, key, model_id, snapshot, extra_input=extra)

    return app
