"""Bound JSON request bodies before framework parsing (including chunked requests)."""
import json, uuid


# The customer gateway caps JSON requests at 20m (deploy/maas/edge.nginx.conf).
EDGE_JSON_BYTES = 20 * 1024**2


def json_body_limits(max_input_bytes: int) -> dict[str, int]:
    return {'sync_limit': max_input_bytes * 2, 'task_limit': max(65536, max_input_bytes * 2)}


class JsonBodyLimit:
    def __init__(self, app, limit=65536, sync_limit=65536, task_limit=None):
        self.app, self.limit, self.sync_limit = app, limit, sync_limit
        self.task_limit = task_limit if task_limit is not None else limit

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('method') != 'POST' or scope.get('path') == '/maas/v1/artifacts':
            return await self.app(scope,receive,send)
        async def too_large():
            rid=scope.get('state',{}).get('request_id') or 'req_'+uuid.uuid4().hex
            from . import diagnostics
            diagnostics.emit('operation_failed', {'request_id': rid, 'stage': 'validation',
                                                  'code': 'REQUEST_SIZE', 'status': 413})
            data=json.dumps({'error':{'code':'REQUEST_SIZE','message':'JSON request exceeds configured limit','retryable':False,'request_id':rid}}).encode()
            await send({'type':'http.response.start','status':413,'headers':[(b'content-type',b'application/json'),(b'x-request-id',rid.encode())]})
            await send({'type':'http.response.body','body':data})
        body=bytearray()
        while True:
            event=await receive()
            if event['type']=='http.disconnect':return
            body.extend(event.get('body',b''))
            limit=self.sync_limit if scope.get('path') in ('/gpustack/v1/chat/completions','/maas/v1/chat/completions','/maas/v1/responses','/maas/v1/ocr') else self.task_limit if scope.get('path')=='/maas/v1/tasks' else self.limit
            if scope.get('path') in ('/maas/internal/worker-shutdown-events','/maas/internal/pp-ocr-execution'):
                limit = min(limit, 4096)
            if len(body)>limit:
                await too_large();return
            if not event.get('more_body',False):break
        sent=False
        async def replay():
            nonlocal sent
            if not sent:
                sent=True;return {'type':'http.request','body':bytes(body),'more_body':False}
            return await receive()
        await self.app(scope,replay,send)
