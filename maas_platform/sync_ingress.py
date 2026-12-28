"""Bounded chat ingress with durable maintenance admission.

Only this ingress is covered. Native GPUStack/Playground/worker ports must be
closed to customers at the network edge before claiming global maintenance.
"""
import asyncio,json,time,uuid
from contextlib import AsyncExitStack
from functools import partial
from threading import BoundedSemaphore
from anyio import CancelScope
import httpx
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from .adapters import sync_protocol, sync_runtime
from .capacity_admission import Admission, follows_ready_capacity, unavailable
from .capacity_trace import Decisions, record_transport
from .chat_connector import chat_input, chat_output, vision_chat_input
from .chat_stream import ChatStreamResponse, StreamDeadline, SyncStreamResponse, check_finish
from .responses_connector import TEXT_MODEL, VISION_CHAT_MODELS, response_metering_success, response_output, responses_input
from .responses_stream import ResponsesStreamResponse
from .controller_capacity import local_slots
from .errors import ServiceError
from .model_ids import external_model_id, external_record
from .pp_ocr_execution import ATTEMPT_HEADER, check_success_headers, finished
from .quarantine import save_scope, blocks, unresolved


SYNC_WAITER_LEASE_SECONDS = 2.0
SYNC_WAITER_POLL_SECONDS = 0.05
MAX_CONTEXT_ERROR_BYTES = 4096
TERMINAL_HTTP_STATUSES = (200, 400, 401, 403, 404, 413, 415, 422)


def _rejection(status, name, raw):
    # Match Basalt's two error envelopes without exposing upstream configuration or user content.
    if name in VISION_CHAT_MODELS and status == 400 and len(raw) <= MAX_CONTEXT_ERROR_BYTES:
        try:
            error = json.loads(raw)['error']
        except (ValueError, TypeError, KeyError, RecursionError):
            error = None
        if isinstance(error, dict) and (error.get('code') == 'context_length_exceeded' or
                str(error.get('message', '')).startswith('request exceeds the context window:')):
            return ServiceError('UPSTREAM_REJECTED',
                                'Context window exceeded. Shorten the input or lower the output token limit.', 400)
    return ServiceError('UPSTREAM_REJECTED', 'Inference rejected by upstream', status)


async def _stream_rejection(response, name):
    raw = bytearray()
    if (name in VISION_CHAT_MODELS and response.status_code == 400
            and response.headers.get('content-encoding', 'identity') == 'identity'):
        try:
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > MAX_CONTEXT_ERROR_BYTES:
                    return _rejection(response.status_code, name, b'')
                raw.extend(chunk)
        except httpx.HTTPError:
            # A confirmed rejection stays terminal even if its optional explanation is lost.
            raw.clear()
    return _rejection(response.status_code, name, raw)


def _transport_timeout(settings, runtime):
    return httpx.Timeout(runtime, connect=min(getattr(settings, 'sync_connect_timeout_seconds', 5), runtime))


def _connection_failure(exc):
    # A connection or pool acquisition failed before any inference request was sent.
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


def _transport_error(exc, phase):
    timed_out = isinstance(exc, (TimeoutError, httpx.TimeoutException))
    if _connection_failure(exc):
        return ServiceError('UPSTREAM_CONNECT_FAILED', 'Could not connect to GPUStack', 503, True,
                            timeout_phase='connect' if timed_out else None)
    return ServiceError('UNKNOWN_BACKEND_ACTIVITY', 'GPUStack did not confirm the inference outcome', 503,
                        timeout_phase=phase if timed_out else None)


class SyncIngress:
    def __init__(self,service,client_factory=None):
        self.service=service
        self.client_factory=client_factory or httpx.AsyncClient
        self.wait_lease_seconds = SYNC_WAITER_LEASE_SECONDS
        self.wait_poll_seconds = SYNC_WAITER_POLL_SECONDS
        settings = service.settings
        slots = getattr(settings, 'max_running', 1)
        self.request_slots = None
        if getattr(settings, 'capacity_policy_file', None) and follows_ready_capacity(settings):
            maximum, self.request_capacity_basis = local_slots(
                4 * settings.max_input_bytes + 2 * settings.max_output_bytes, slots)
            self.request_slots = BoundedSemaphore(maximum)
        self.input_slots = BoundedSemaphore(slots)

    def begin(self,who,name,runtime,probe=False,expected_model=None):
        token, _ = self.begin_dispatch(who, name, runtime, probe, expected_model)
        return token

    def begin_dispatch(self, who, name, runtime, probe=False, expected_model=None, request_id=None, *,
                       validate_route=None, request_id_digest=None):
        _, token, route = self._try_begin_dispatch(
            who, name, runtime, probe, expected_model, request_id, validate_route=validate_route,
            request_id_digest=request_id_digest)
        return token, route

    def _try_begin_dispatch(self, who, name, runtime, probe=False, expected_model=None, request_id=None, *,
                            validate_route=None, waiter_id=None, register_waiter=False, request_id_digest=None):
        with Decisions() as decisions, self.service.db.transaction() as c:
            maintenance=c.execute('SELECT * FROM maintenance WHERE id=1 FOR UPDATE').fetchone()
            self.service.expire_sync(c)
            if (maintenance['paused'] and not probe) or (probe and not maintenance['paused']):
                raise ServiceError('MAINTENANCE_PAUSED','Inference admission is paused or probe window is closed',503)
            model = self.service.model(name)
            if expected_model is not None and model != expected_model:
                raise ServiceError('MODEL_REVISION_CHANGED', 'Registered model configuration changed', 409)
            route = model.get('upstream_model') or ''
            revision = maintenance['capacity_policy_hash']
            admission = Admission(c, self.service.settings, revision, include_preparing=False) if revision else None
            pool_id = admission.pool_ids.get(name) if admission else None
            gpu = None
            if admission:
                route, gpu, reason = admission.dispatch(name, route)
            else:
                reason = 'BACKEND_QUARANTINED' if blocks(unresolved(c), name, route, None) else None
            if reason != 'BACKEND_QUARANTINED':
                sync_priority = False
                pool_key = None
                if admission:
                    if not admission.pool(name).get('total') or not admission.fresh(c):
                        decisions.record(admission, 'sync', name, who.project, 'CAPACITY_UNAVAILABLE', request_id=request_id)
                        raise unavailable()
                    pool_key = admission.aliases.get(name)
                    sync_priority = bool(admission.gpustack_routed and admission.pool(name).get('sync_priority'))
                    my_turn = True
                    if sync_priority:
                        head = c.execute('''SELECT id FROM sync_waiters WHERE pool=%s AND lease_until>clock_timestamp()
                                            ORDER BY seq LIMIT 1''', (pool_key,)).fetchone()
                        my_turn = head is None or (waiter_id is not None and head['id'] == waiter_id)
                    allowed = my_turn and reason is None and admission.allows(name, who.project, asynchronous=False)
                else:
                    slots=c.execute("SELECT count(*) total,count(*) FILTER (WHERE project=%s) own FROM inference_slots",(who.project,)).fetchone()
                    allowed = slots['total'] < self.service.settings.max_running and slots['own'] < self.service.settings.max_project_running
                if not allowed:
                    if register_waiter and not probe and sync_priority and reason is None and waiter_id is not None:
                        c.execute("""INSERT INTO sync_waiters(id, pool, model, project, request_id, lease_until)
                            VALUES(%s,%s,%s,%s,%s,clock_timestamp()+%s*interval '1 second')
                            ON CONFLICT (id) DO UPDATE SET lease_until=EXCLUDED.lease_until""",
                            (waiter_id, pool_key, name, who.project, request_id, self.wait_lease_seconds))
                        return 'waiting', None, None
                    if waiter_id is not None:
                        c.execute('DELETE FROM sync_waiters WHERE id=%s', (waiter_id,))
                    if admission:
                        decisions.record(admission, 'sync', name, who.project, 'SYNC_CAPACITY', request_id=request_id)
                    raise ServiceError('SYNC_CAPACITY','Synchronous admission capacity reached',429,True)
                if validate_route is not None:
                    validate_route(route)
                if waiter_id is not None:
                    c.execute('DELETE FROM sync_waiters WHERE id=%s', (waiter_id,))
                scope = save_scope(c, admission.pool(name)) if admission else None
                routed = bool(admission and admission.gpustack_routed)
                if model.get('runtime_recovery') and not (routed or gpu or scope):
                    raise unavailable()
                token=uuid.uuid4().hex
                c.execute("""INSERT INTO sync_activity(token,project,model,state,deadline,is_probe,dispatch_route,dispatch_pool_id,
                    execution_guard,dispatch_gpu_uuid,guard_scope,gpustack_routed)
                    VALUES(%s,%s,%s,'DISPATCHING',clock_timestamp()+%s*interval '1 second',%s,%s,%s,%s,%s,%s,%s)""",
                    (token,who.project,name,runtime,probe,route,pool_id,model.get('execution_guard',False),gpu,scope,routed))
                if not probe and request_id_digest is not None:
                    c.execute("""INSERT INTO usage_request_links(project,request_id_digest,source_id)
                                 VALUES(%s,%s,%s)""", (who.project, request_id_digest, token))
                if admission:
                    decisions.record(admission, 'sync', name, who.project, 'authorized', request_id=request_id, token=token)
                return 'admitted', token, route
        raise ServiceError('BACKEND_QUARANTINED','Unresolved backend activity blocks this inference scope',503)

    def _release_waiter(self, waiter_id):
        with self.service.db.transaction() as c:
            c.execute('DELETE FROM sync_waiters WHERE id=%s', (waiter_id,))

    async def _admit(self, who, name, runtime, probe, expected_model, request_id, *, request_id_digest=None):
        wait_budget = 0.0 if probe else getattr(self.service.settings, 'sync_slot_wait_seconds', 3.0)
        if wait_budget <= 0:
            return await run_in_threadpool(self.begin_dispatch, who, name, runtime, probe, expected_model, request_id,
                                           request_id_digest=request_id_digest)
        waiter_id = uuid.uuid4()
        deadline = time.monotonic() + wait_budget
        waiter_used = False
        admitted = False
        try:
            while True:
                can_wait = time.monotonic() < deadline
                if can_wait:
                    waiter_used = True
                state, token, route = await run_in_threadpool(
                    self._try_begin_dispatch, who, name, runtime, probe, expected_model, request_id,
                    waiter_id=waiter_id, register_waiter=can_wait, request_id_digest=request_id_digest)
                if state == 'admitted':
                    admitted = True
                    return token, route
                sleep_for = min(self.wait_poll_seconds, max(0.0, deadline - time.monotonic()))
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)
        except asyncio.CancelledError:
            if waiter_used and not admitted:
                waiter_used = False
                try:
                    self._release_waiter(waiter_id)
                except Exception:
                    pass
            raise
        finally:
            if waiter_used and not admitted:
                try:
                    await run_in_threadpool(self._release_waiter, waiter_id)
                except Exception:
                    pass

    def finish(self, token, confirmed, successful=False, metering=None, *, usage_exempt_reason=None, trace=None):
        written = False
        success = confirmed and successful
        try:
            with self.service.db.transaction() as c:
                c.execute('SELECT id FROM maintenance WHERE id=1 FOR UPDATE')
                row=c.execute("""UPDATE sync_activity SET state=CASE WHEN gpu_finished_at IS NOT NULL THEN 'COMPLETED' ELSE %s END,
                    outcome=%s,finished_at=now(),updated_at=now(),
                    usage_exempt_reason=CASE WHEN NOT is_probe THEN %s END,
                    resolution_reason=CASE WHEN state='UNKNOWN' AND %s THEN 'Transport confirmed completion' ELSE resolution_reason END
                    WHERE token=%s AND state IN ('DISPATCHING','UNKNOWN') RETURNING *""",
                    ('COMPLETED' if confirmed else 'UNKNOWN', 'SUCCEEDED' if success else ('REJECTED' if confirmed else 'UNKNOWN'),
                     usage_exempt_reason if success else None, confirmed, token)).fetchone()
                if not row and confirmed and c.execute(
                        "SELECT 1 FROM sync_activity WHERE token=%s AND state='UNKNOWN'", (token,)).fetchone():
                    raise ServiceError('UNKNOWN_BACKEND_ACTIVITY','Request already recorded as unknown',503)
                if row and success and not row['is_probe']:
                    if (metering is None) == (usage_exempt_reason is None):
                        raise ValueError('Successful sync activity requires either a receipt or an exemption')
                    if usage_exempt_reason is not None and usage_exempt_reason != 'LEGACY_OCR_PASSTHROUGH':
                        raise ValueError('Invalid sync usage exemption')
                    if metering is not None and (metering['source_type'] != 'sync' or metering['source_id'] != token
                                                 or metering['model'] != row['model'] or metering['status'] != 'final'):
                        raise ValueError('Receipt does not match sync activity')
                    c.execute('INSERT INTO sync_usage_events(token,project,model) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',(token,row['project'],row['model']))
                    if metering is not None:
                        from .metering import persist
                        persist(c,row['project'],metering)
                        written = True
        except Exception:
            if trace is not None:
                trace.unconfirmed()
            raise
        if trace is not None:
            trace.settled(row, written)
        if not row:
            return 'not_updated'
        return 'fenced' if row['state'] == 'RESOLVED' else 'committed'

    async def infer(self, who, body, probe=False, prepare_input=None, map_output=None, request_id=None, *,
                    allow_generation_chat=True, responses=False, trace=None, request_id_digest=None):
        slots = self.request_slots
        if slots is not None and not slots.acquire(blocking=False):
            raise ServiceError('SYNC_CONTROLLER_CAPACITY',
                               f'Synchronous controller capacity is full ({self.request_capacity_basis})',429,True)
        response = None
        try:
            try:
                response = await self._infer(who, body, probe, prepare_input, map_output, request_id,
                                             allow_generation_chat, responses, trace, request_id_digest=request_id_digest)
            finally:
                if slots is not None and not isinstance(response, SyncStreamResponse):
                    slots.release()
        except BaseException as exc:
            if trace is not None:
                trace.publish(exc)
            raise
        if isinstance(response, SyncStreamResponse):
            if slots is not None:
                response.release_slot = slots.release
        elif trace is not None:
            trace.publish()
        return response

    async def _infer(self, who, body, probe, prepare_input, map_output, request_id, allow_generation_chat,
                     responses, trace, *, request_id_digest=None):
        if not isinstance(body,dict) or not isinstance(body.get('model'),str) or type(body.get('stream',False)) is not bool:
            raise ServiceError('SYNC_INPUT', 'Use a registered logical model and a boolean stream value', 422)
        name = body['model']
        model = await run_in_threadpool(self.service.model, name)
        protocol = sync_protocol(name, model['driver'])
        generation_chat = protocol.streaming_chat
        if responses:
            if not protocol.responses:
                raise ServiceError('SYNC_UNSUPPORTED', 'Model does not support Responses', 422)
            if probe and body.get('stream'):
                raise ServiceError('SYNC_INPUT', 'Recovery requires a non-streaming response', 422)
        elif not protocol.chat or (generation_chat and not allow_generation_chat):
            raise ServiceError('SYNC_UNSUPPORTED', 'Model does not support Chat Completions', 422)
        elif body.get('stream') and (not generation_chat or probe):
            raise ServiceError('SYNC_INPUT', 'Streaming is unsupported for this request', 422)
        await run_in_threadpool(self.service.auth.authorize, who, name, model)
        original = body
        if trace is not None and (responses or generation_chat):
            trace.incoming(body, responses)
        if responses:
            body = await run_in_threadpool(responses_input, body, self.service.settings.max_input_bytes)
        elif protocol.chat == 'vision':
            body = await run_in_threadpool(vision_chat_input, body, self.service.settings.max_input_bytes)
        elif protocol.chat == 'text':
            if 'min_tokens' in body and name != TEXT_MODEL:
                raise ServiceError('SYNC_INPUT', f'min_tokens is supported only for {external_model_id(TEXT_MODEL)} text chat', 422)
            body = chat_input(body)
        endpoint = self.service.settings.gpustack_url + ('/v1/responses' if responses else '/v1/chat/completions')
        key = await run_in_threadpool(self.service.auth.key_for, who)
        runtime=sync_runtime(model)
        if prepare_input and getattr(self.service.settings, 'capacity_policy_file', None):
            input_slots = self.input_slots if self.request_slots is None else None
            if input_slots is not None and not input_slots.acquire(blocking=False):
                raise ServiceError('SYNC_CAPACITY','Synchronous input preparation is full',429,True)
            try:
                body = await self.prepare(prepare_input)
                token, route = await self._admit(who, name, runtime, probe, model, request_id,
                                                 request_id_digest=request_id_digest)
            finally:
                if input_slots is not None:
                    input_slots.release()
            prepare_input = None
        else:
            token, route = await self._admit(who, name, runtime + (10 if prepare_input else 0),
                                              probe, model, request_id, request_id_digest=request_id_digest)
        if trace is not None:
            trace.admitted(token, name, body.get('stream', False), probe)
        if body.get('stream'):
            return await self._open_stream(body, route, token, key, model, runtime, request_id, endpoint, responses, trace, original)
        confirmed=True;successful=False;metering=None
        usage_exempt_reason = None
        guarded=model.get('execution_guard',False)
        headers={'Authorization':'Bearer '+key,'Accept-Encoding':'identity'}
        if guarded:
            headers[ATTEMPT_HEADER]='sync.'+token
        try:
            if prepare_input:
                body=await self.prepare(prepare_input)
            payload = {**body, 'model': route}
            if trace is not None and (responses or generation_chat):
                trace.outgoing(original, payload)
            confirmed=False
            async with asyncio.timeout(runtime):
                async with self.client_factory(trust_env=False,follow_redirects=False,timeout=_transport_timeout(self.service.settings, runtime)) as client:
                    if getattr(self.service.settings, 'capacity_policy_file', None):
                        record_transport('sync', token)
                    async with client.stream('POST',endpoint,
                        headers=headers,json=payload) as response:
                        if trace is not None:
                            trace.fields['upstream_status'] = response.status_code
                        gpu_ended = False
                        if guarded and 200 <= response.status_code < 300:
                            gpu_ended = await run_in_threadpool(check_success_headers, self.service.db, 'sync', token)
                        if response.headers.get('content-encoding','identity')!='identity':
                            raise ServiceError('OUTPUT_ENCODING','Compressed responses are unsupported',502)
                        raw=bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(raw)+len(chunk)>self.service.settings.max_output_bytes:
                                raise ServiceError('OUTPUT_SIZE','Inference output exceeds limit',502)
                            raw.extend(chunk)
                        terminal_status=response.status_code in TERMINAL_HTTP_STATUSES
                        if guarded and not gpu_ended:
                            gpu_ended = await run_in_threadpool(finished,self.service.db,'sync',token)
                        confirmed=terminal_status and (not guarded or gpu_ended)
                        if not confirmed:
                            if gpu_ended:
                                raise ServiceError('BACKEND_RESULT_UNAVAILABLE','GPU finished but its response was unavailable',502)
                            raise ServiceError('UNKNOWN_BACKEND_ACTIVITY','Upstream completion is unconfirmed',503)
                        if trace is not None and (not responses or response.status_code != 200):
                            trace.fields['terminal'] = True
                        if response.status_code!=200:
                            raise _rejection(response.status_code, name, raw)
                        if responses:
                            confirmed = False  # HTTP 200 alone does not establish a terminal status.
                        try:
                            envelope = json.loads(raw)
                        except (ValueError, RecursionError):
                            raise ServiceError('OUTPUT_INVALID','Upstream returned invalid JSON',502) from None
                        if responses:
                            envelope = response_output(envelope, name)
                            confirmed = True
                            if trace is not None:
                                trace.fields['terminal'] = True
                            # Keep the logical name on the envelope used for metering.
                            raw = json.dumps(external_record(envelope), ensure_ascii=False, allow_nan=False).encode()
                        else:
                            if generation_chat:
                                envelope = chat_output(envelope)
                                if envelope.get('model') != external_model_id(name):
                                    envelope['model'] = external_model_id(name)
                                    raw = json.dumps(envelope, ensure_ascii=False).encode()
                        if trace is not None and (responses or generation_chat):
                            trace.final(envelope, responses)
                        output=map_output(bytes(raw)) if map_output else bytes(raw)
                        if len(output)>self.service.settings.max_output_bytes:
                            raise ServiceError('OUTPUT_SIZE','Converted inference output exceeds limit',502)
                        from .metering import receipt,tokens_from_response,single_image_ocr
                        successful = not responses or response_metering_success(envelope, probe=probe)
                        if successful and not probe:
                            if protocol.chat == 'ocr' and not single_image_ocr(body, envelope):
                                usage_exempt_reason = 'LEGACY_OCR_PASSTHROUGH'
                            else:
                                metering=receipt('sync',token,name,model['revision'],
                                                 tokens_from_response(envelope, responses=responses),
                                                 tokens_only=responses or generation_chat)
                        response_headers={'Cache-Control':'no-store'}
                        if metering:response_headers['X-Usage-ID']=metering['id']
                        reply = Response(output,media_type='application/json',headers=response_headers)
        except (httpx.HTTPError,TimeoutError) as exc:
            if _connection_failure(exc):
                confirmed = True
            if guarded and await run_in_threadpool(finished,self.service.db,'sync',token):
                raise ServiceError('BACKEND_RESULT_UNAVAILABLE','GPU finished but its response was unavailable',502) from None
            raise _transport_error(exc, 'total') from None
        finally:
            # A crashed process may not reach this write. Its expired DISPATCHING
            # record becomes UNKNOWN on the next admission/status inspection.
            with CancelScope(shield=True):
                result = await run_in_threadpool(self.finish, token, confirmed, successful, metering=metering,
                                                 usage_exempt_reason=usage_exempt_reason, trace=trace)
            check_finish(result, successful and not probe)
        if trace is not None and (responses or generation_chat):
            trace.structure(original, envelope, responses)
        return reply

    async def _open_stream(self, body, route, token, key, model, runtime, request_id, endpoint, responses, trace, original):
        settings = self.service.settings
        deadline = StreamDeadline(asyncio.get_running_loop().time(), runtime, model.get('streaming'))
        include_usage = body.get('stream_options', {}).get('include_usage', False)
        payload = {**body, 'model': route}
        if not responses:
            payload['stream_options'] = {'include_usage': True}
        if trace is not None:
            trace.outgoing(original, payload)
        stack = AsyncExitStack()
        confirmed = True
        try:
            async with asyncio.timeout_at(deadline.cutoff):
                client = await stack.enter_async_context(self.client_factory(
                    trust_env=False, follow_redirects=False, timeout=_transport_timeout(settings, runtime)))
                if getattr(settings, 'capacity_policy_file', None):
                    record_transport('sync', token)
                confirmed = False
                upstream = await stack.enter_async_context(client.stream(
                    'POST', endpoint,
                    headers={'Authorization': 'Bearer ' + key, 'Accept-Encoding': 'identity'},
                    json=payload))
                if trace is not None:
                    trace.fields['upstream_status'] = upstream.status_code
                if upstream.status_code != 200:
                    confirmed = upstream.status_code in TERMINAL_HTTP_STATUSES
                    if confirmed:
                        raise await _stream_rejection(upstream, body['model'])
                    raise ServiceError('UNKNOWN_BACKEND_ACTIVITY', 'Upstream completion is unconfirmed', 503)
                if (upstream.headers.get('content-encoding', 'identity') != 'identity'
                        or upstream.headers.get('content-type', '').split(';', 1)[0] != 'text/event-stream'):
                    raise ServiceError('OUTPUT_INVALID', 'GPUStack did not return uncompressed SSE', 502)
            stream_class = ResponsesStreamResponse if responses else ChatStreamResponse
            finish = partial(self.finish, trace=trace) if trace is not None else self.finish
            return stream_class(upstream, stack, finish, token, body['model'], model['revision'],
                                      deadline=deadline, max_bytes=settings.max_output_bytes,
                                      include_usage=include_usage, request_id=request_id, trace=trace)
        except BaseException as exc:
            with CancelScope(shield=True):
                try:
                    await stack.aclose()
                finally:
                    await run_in_threadpool(self.finish, token, confirmed or _connection_failure(exc), trace=trace)
            if isinstance(exc, (httpx.HTTPError, TimeoutError)):
                raise _transport_error(exc, deadline.phase) from None
            raise

    @staticmethod
    async def prepare(prepare_input):
        try:
            async with asyncio.timeout(10):
                return await prepare_input()
        except TimeoutError:
            raise ServiceError('IMAGE_FETCH_TIMEOUT','Input preparation exceeded its budget before inference',408) from None
