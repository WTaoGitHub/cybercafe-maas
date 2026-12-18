"""Bounded server-sent events from GPUStack text Chat Completions."""

import asyncio
import json
import logging

from anyio import CancelScope
import httpx
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse

from .errors import ServiceError
from .metering import receipt, tokens_from_response
from .model_ids import external_model_id


LOG = logging.getLogger(__name__)
DONE = b'data: [DONE]\n\n'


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


class SyncStreamResponse(StreamingResponse):
    def __init__(self, upstream, stack, finish, token, name, revision, *, deadline,
                 max_bytes, include_usage, request_id):
        self.upstream, self.stack, self.finish = upstream, stack, finish
        self.token, self.name, self.revision = token, name, revision
        self.external_name = external_model_id(name)
        self.deadline, self.max_bytes = deadline, max_bytes
        self.include_usage, self.request_id = include_usage, request_id
        self.settled = False
        self.release_slot = None
        super().__init__(self.events(), media_type='text/event-stream',
                         headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})

    async def stream_response(self, send):
        async def send_before_deadline(message):
            async with asyncio.timeout_at(self.deadline + 1):
                await send(message)

        await super().stream_response(send_before_deadline)

    async def __call__(self, scope, receive, send):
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


class ChatStreamResponse(SyncStreamResponse):
    async def events(self):
        terminal_choice = False
        usage_chunk = None
        error = 'UNKNOWN_BACKEND_ACTIVITY'
        records = sse_data(self.upstream, self.max_bytes)
        try:
            while True:
                async with asyncio.timeout_at(self.deadline):
                    data = await anext(records, None)
                if data is None:
                    break
                if data == b'[DONE]':
                    if not terminal_choice:
                        break
                    metering = receipt('sync', self.token, self.name, self.revision,
                                       tokens_from_response(usage_chunk), tokens_only=True)
                    with CancelScope(shield=True):
                        fenced = await run_in_threadpool(self.finish, self.token, True, True, metering)
                        self.settled = True
                    if fenced:
                        raise ServiceError('EXECUTION_NOT_STARTED', 'Request ended before dispatch', 503)
                    if self.include_usage and usage_chunk is not None:
                        yield sse_event(usage_chunk)
                    yield DONE
                    return
                frame = json.loads(data)
                if not isinstance(frame, dict) or frame.get('object') != 'chat.completion.chunk':
                    break
                frame['model'] = self.external_name
                choices = frame.get('choices')
                if choices == []:
                    if 'usage' in frame:
                        usage_chunk = frame
                    continue
                choice, = choices
                if (terminal_choice or not isinstance(choice.get('delta'), dict)
                        or choice.get('finish_reason') not in (None, 'stop', 'length')):
                    break
                terminal_choice = choice.get('finish_reason') is not None
                yield sse_event(frame)
        except ServiceError as exc:
            error = exc.code
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, AttributeError):
            pass
        finally:
            await records.aclose()
        yield sse_event({'error': {'code': error, 'message': 'The completion stream ended without confirmation',
                                   'retryable': False, 'request_id': self.request_id}})
