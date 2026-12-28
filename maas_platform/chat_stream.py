"""Bounded server-sent events from GPUStack text Chat Completions."""

import asyncio
import json

from anyio import CancelScope
import httpx
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse

from .errors import ServiceError
from .metering import _unavailable_tokens, receipt, tokens_from_response
from .model_ids import external_model_id


DONE = b'data: [DONE]\n\n'


def check_finish(result, successful):
    """A late or duplicate completion cannot authorize a new success response."""
    if result == 'fenced':
        raise ServiceError('EXECUTION_NOT_STARTED', 'Request closed before any GPU obtained execution rights', 503)
    if successful and result != 'committed':
        raise ServiceError('UNKNOWN_BACKEND_ACTIVITY', 'Inference settlement was not confirmed', 503)


def sse_event(value):
    return b'data: ' + json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode() + b'\n\n'


async def sse_data(response, byte_limit):
    """Read SSE records across arbitrary HTTP chunks without buffering the stream."""
    pending = bytearray()
    fields = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > byte_limit:
            raise ServiceError('OUTPUT_SIZE', 'Inference output exceeds limit', 502)
        pending.extend(chunk)
        start = 0
        while (end := pending.find(b'\n', start)) >= 0:
            line = bytes(pending[start:end]).removesuffix(b'\r')
            start = end + 1
            if line.startswith(b'data:'):
                fields.append(line[5:].removeprefix(b' '))
            elif not line and fields:
                yield b'\n'.join(fields)
                fields.clear()
        del pending[:start]


class StreamDeadline:
    """One clock from opening the upstream request through its terminal event."""

    def __init__(self, started, runtime, stages):
        self.total = started + runtime
        self.idle = stages['idle_timeout_s'] if stages else None
        self.stage = started + stages['first_output_timeout_s'] if stages else self.total
        self.has_output = False

    @property
    def cutoff(self):
        return min(self.total, self.stage)

    @property
    def phase(self):
        if self.total <= self.stage:
            return 'total'
        return 'idle' if self.has_output else 'first_output'

    def progress(self, delta, now):
        if self.idle is not None and isinstance(delta, str) and delta:
            self.has_output = True
            self.stage = now + self.idle

    async def read(self, records):
        # A buffered SSE event may be returned without yielding to the event loop.
        cutoff = self.cutoff
        async with asyncio.timeout_at(cutoff):
            data = await anext(records, None)
        if asyncio.get_running_loop().time() >= cutoff:
            raise TimeoutError
        return data


class SyncStreamResponse(StreamingResponse):
    def __init__(self, upstream, stack, finish, token, name, revision, *, deadline,
                 max_bytes, include_usage, request_id, trace=None):
        self.trace = trace
        self.upstream, self.stack, self.finish = upstream, stack, finish
        self.token, self.name, self.revision = token, name, revision
        self.external_name = external_model_id(name)
        self.deadline, self.max_bytes = deadline, max_bytes
        self.include_usage, self.request_id = include_usage, request_id
        self.settled = False
        self.release_slot = None
        super().__init__(self.events(), media_type='text/event-stream',
                         headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})

    def timeout_detail(self):
        phase = self.deadline.phase
        if self.trace is not None:
            self.trace.fields['timeout_phase'] = phase
        return {'timeout_phase': phase}

    async def settle(self, successful, metering):
        if self.trace is not None:
            self.trace.fields['terminal'] = True
        with CancelScope(shield=True):
            try:
                result = await run_in_threadpool(self.finish, self.token, True, successful, metering)
            except ServiceError:
                raise
            except Exception:
                # HTTP headers have already been sent. Keep cleanup and the SSE error path.
                raise ServiceError('UNKNOWN_BACKEND_ACTIVITY', 'Inference settlement was not confirmed', 503) from None
            self.settled = True
        check_finish(result, successful)

    async def stream_response(self, send):
        async def send_before_deadline(message):
            async with asyncio.timeout_at(self.deadline.total + 1):
                await send(message)

        await super().stream_response(send_before_deadline)

    async def __call__(self, scope, receive, send):
        try:
            try:
                await super().__call__(scope, receive, send)
            except (ClientDisconnect, TimeoutError):
                pass
            finally:
                with CancelScope(shield=True):
                    try:
                        try:
                            await self.body_iterator.aclose()
                        finally:
                            await self.stack.aclose()
                    finally:
                        try:
                            if not self.settled:
                                await run_in_threadpool(self.finish, self.token, False)
                        finally:
                            if self.release_slot is not None:
                                self.release_slot()
        except BaseException as exc:
            if self.trace is not None:
                self.trace.publish(exc)
            raise
        if self.trace is not None:
            self.trace.publish()


class ChatStreamResponse(SyncStreamResponse):
    async def events(self):
        terminal_choice = False
        # The client gets the last independent report. The receipt needs a unique, timely one.
        usage_chunk = None
        receipt_tokens = None
        usage_invalid = False
        response_id = None
        error = 'UNKNOWN_BACKEND_ACTIVITY'
        detail = {}
        records = sse_data(self.upstream, self.max_bytes)
        try:
            while True:
                data = await self.deadline.read(records)
                if data is None:
                    break
                if data == b'[DONE]':
                    if not terminal_choice:
                        break
                    if usage_invalid:
                        receipt_tokens = _unavailable_tokens('UPSTREAM_USAGE_INVALID')
                    metering = receipt('sync', self.token, self.name, self.revision,
                                       receipt_tokens, tokens_only=True)
                    await self.settle(True, metering)
                    if self.include_usage and usage_chunk is not None:
                        yield sse_event(usage_chunk)
                    yield DONE
                    return
                frame = json.loads(data)
                if not isinstance(frame, dict) or frame.get('object') != 'chat.completion.chunk':
                    break
                ident = frame.get('id')
                if isinstance(ident, str) and ident:
                    if response_id is None:
                        response_id = ident
                    elif response_id != ident:
                        usage_invalid = True
                frame['model'] = self.external_name
                choices = frame.get('choices')
                if choices == []:
                    if 'usage' in frame:
                        usage_chunk = frame
                        if not terminal_choice or receipt_tokens is not None:
                            usage_invalid = True
                        if receipt_tokens is None:
                            receipt_tokens = tokens_from_response(frame)
                    continue
                choice, = choices
                if (terminal_choice or not isinstance(choice.get('delta'), dict)
                        or choice.get('finish_reason') not in (None, 'stop', 'length')):
                    break
                self.deadline.progress(choice['delta'].get('content'), asyncio.get_running_loop().time())
                terminal_choice = choice.get('finish_reason') is not None
                if self.trace is not None:
                    self.trace.delta(choice['delta'].get('content'))
                    if terminal_choice:
                        self.trace.finish_text(choice['finish_reason'])
                yield sse_event(frame)
        except ServiceError as exc:
            error = exc.code
        except (TimeoutError, httpx.TimeoutException):
            detail = self.timeout_detail()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass
        finally:
            await records.aclose()
        if self.trace is not None:
            self.trace.stream_error(error)
        yield sse_event({'error': {'code': error, 'message': 'The completion stream ended without confirmation',
                                   'retryable': False, 'request_id': self.request_id, **detail}})
