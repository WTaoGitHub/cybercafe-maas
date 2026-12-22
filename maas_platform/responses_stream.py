"""Responses streams terminate with a typed event, independently of [DONE]."""
import asyncio
import json
import re

import httpx
from anyio import CancelScope
from starlette.concurrency import run_in_threadpool

from .chat_stream import SyncStreamResponse, sse_data, sse_event
from .errors import ServiceError
from .metering import receipt, tokens_from_response
from .responses_connector import response_metering_success, response_output


def encode_event(frame):
    return b'event: ' + frame['type'].encode('ascii') + b'\n' + sse_event(frame)


class ResponsesStreamResponse(SyncStreamResponse):
    async def events(self):
        records = sse_data(self.upstream, self.max_bytes)
        error = 'UNKNOWN_BACKEND_ACTIVITY'
        detail = {}
        response_id = None
        try:
            while True:
                data = await self.deadline.read(records)
                if data is None or data == b'[DONE]':
                    break
                frame = json.loads(data)
                kind = frame.get('type')
                if not isinstance(kind, str) or not re.fullmatch(r'response\.[a-z0-9_.]+', kind):
                    break
                obj = frame.get('response')
                if obj is not None:
                    if not isinstance(obj, dict) or not isinstance(obj.get('id'), str) or not obj['id']:
                        break
                    if response_id is not None and obj['id'] != response_id:
                        break
                    response_id = obj['id']
                    obj['model'] = self.external_name
                if kind in ('response.completed', 'response.incomplete', 'response.failed'):
                    response_output(obj, self.name, kind.split('.')[1])
                    success = response_metering_success(obj)
                    usage = None
                    if success:
                        usage = receipt('sync', self.token, self.name, self.revision,
                                        tokens_from_response(obj, responses=True), tokens_only=True)
                    # response_output restored the logical ID for the terminal checks.
                    obj['model'] = self.external_name
                    encoded = encode_event(frame)
                    if self.trace is not None:
                        self.trace.fields['terminal'] = True
                    with CancelScope(shield=True):
                        fenced = await run_in_threadpool(self.finish, self.token, True, success, usage)
                        self.settled = True
                    if fenced:
                        raise ServiceError('EXECUTION_NOT_STARTED', 'Request closed before dispatch', 503)
                    yield encoded
                    return
                if kind == 'response.output_text.delta':
                    self.deadline.progress(frame.get('delta'), asyncio.get_running_loop().time())
                yield encode_event(frame)
        except ServiceError as exc:
            error = exc.code
        except (TimeoutError, httpx.TimeoutException):
            detail = self.timeout_detail()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, RecursionError):
            pass
        finally:
            await records.aclose()
        if self.trace is not None:
            self.trace.stream_error(error)
        yield encode_event({'type': 'error', 'code': error, 'param': None,
                            'message': 'Response ended without confirmation', 'request_id': self.request_id, **detail})
