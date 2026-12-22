"""E18 image checks. Run only in a disposable container as described in results/e18-phase4."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse
import httpx
from PIL import Image
import uvicorn

from maas_platform.config import Settings
from maas_platform.model_ids import build_catalog
from maas_platform.model_snapshot import build_snapshot
from benchmark_e18_baseline import configure, MODELS, HOST, API, MOCK, sync_ocr_body

ROOT = Path('/runs/gate')
CHAT = 'qwen3.5-9b-fp8'
CRED = 'test_agent_e18_1'
MARK = 'E18_PRIVATE_SENTINEL'
CLOCK = time.monotonic


def setup():
    ROOT.mkdir(mode=0o700)
    configure(ROOT)
    def edit(file, modify):
        path = ROOT / file
        obj = json.loads(path.read_text())
        modify(obj)
        path.write_text(json.dumps(obj))

    def add_model(models):
        models[MODELS[0]]['max_runtime_s'] = 110
        models[CHAT] = dict(driver='gpustack.chat', revision='e18',
                            upstream_model='route-chat', max_runtime_s=10)
    edit('catalog', add_model)
    edit('bindings', lambda d: d['credentials'][0]['models'].append(CHAT))
    edit('policy', lambda d: d['pools'].update({CHAT: dict(
        cluster_id=1, model_id=3, owner_principal_id=7, routes={CHAT: 3}, queue_limit=1)}))
    Image.new('RGB', (4, 3), 'white').save(ROOT / 'probe.png')


def environment(db='e18_gate_test'):
    assert db in ('e18_gate_test', 'e18_real_test')
    return dict(MAAS_DATABASE_URL=f'postgresql://e18@/{db}?host=/pg-socket&port=49723',
                MAAS_CATALOG_FILE=str(ROOT/'catalog'), MAAS_ARTIFACT_ROOT=str(ROOT/'artifacts'),
                MAAS_BINDINGS_FILE=str(ROOT/'bindings'), MAAS_PEPPER_FILE=str(ROOT/'pepper'),
                MAAS_GPUSTACK_URL=f'http://{HOST}:{MOCK}', MAAS_MAX_RUNNING='8',
                MAAS_EXECUTOR_SLOTS='8', MAAS_MAX_PROJECT_RUNNING='8',
                MAAS_CAPACITY_POLICY_FILE=str(ROOT/'policy'),
                MAAS_CAPACITY_GPUSTACK_KEY_FILE=str(ROOT/CRED))


def release():
    s = Settings.from_env()
    data = json.loads(s.catalog_file.read_text())
    catalog = build_catalog(data)
    evidence = {k: dict(context_window_tokens=8192, fixed_sha256='0'*64) for k in data}
    snapshot = build_snapshot(catalog, s, evidence)
    s.model_capabilities_file.write_text(json.dumps(snapshot))
    s.model_names_file.write_text(json.dumps(catalog.record()))


def gateway():
    app = FastAPI()

    @app.get('/v2/models')
    async def listing(request: Request):
        if 'watch' in request.query_params:
            return Response(status_code=503)
        rows = [dict(id=i, cluster_id=1, owner_principal_id=7, replicas=4, ready_replicas=4)
                for i in (1, 2, 3)]
        return {'items': rows, 'pagination': {'totalPage': 1, 'total': len(rows)}}

    @app.get('/v1/models')
    @app.get('/token-auth')
    async def auth():
        return {'data': []}

    @app.post('/v1/responses')
    @app.post('/v1/chat/completions')
    async def infer(request: Request):
        body = await request.json()
        if body['model'] != 'route-chat':
            if body['model'] == 'route-1' and (ROOT/'hold').exists():
                (ROOT/'inflight').touch()
                while (ROOT/'hold').exists():
                    await asyncio.sleep(.02)
            await asyncio.sleep(.05)
            line = dict(text='ok', score=.9, box=[[0, 0], [2, 0], [2, 2], [0, 2]])
            data = dict(text='ok', lines=[line], elapsed_ms=50, node='mock')
            return {'choices': [{'message': {'content': json.dumps(data)}}]}
        chat = dict(id='chatcmpl-e18', model='route-chat', created=1)
        usage = dict(prompt_tokens=9, completion_tokens=1, total_tokens=10)
        if not body.get('stream'):
            return dict(chat, object='chat.completion', usage=usage,
                        choices=[dict(index=0, message=dict(role='assistant', content='OK'),
                                      finish_reason='stop')])

        def frame(delta=None, **extra):
            choices = [] if delta is None else [dict(index=0, delta=delta,
                                                      finish_reason=None if delta else 'stop')]
            return 'data: ' + json.dumps(dict(chat, object='chat.completion.chunk',
                                               choices=choices, **extra)) + '\n\n'

        def event(kind, **extra):
            return f'event: {kind}\ndata: ' + json.dumps(dict(type=kind, **extra)) + '\n\n'

        async def stream():
            count, delay = json.loads((ROOT/'chunks').read_text())
            resp = request.url.path.endswith('/responses')
            result = dict(object='response', model='route-chat', id='resp_e18', status='in_progress',
                          output=[], usage=dict(input_tokens=9, output_tokens=1, total_tokens=10))
            if resp:
                yield event('response.created', response=result)
            for _ in range(count):
                yield event('response.output_text.delta', delta='X') if resp else frame({'content': 'X'})
                if delay:
                    await asyncio.sleep(delay)
            if resp:
                result.update(status='completed', output=[dict(type='message', role='assistant',
                              content=[dict(type='output_text', text='X'*count)])])
                yield event('response.completed', response=result)
            else:
                yield frame({}) + frame(usage=usage) + 'data: [DONE]\n\n'
        return StreamingResponse(stream(), media_type='text/event-stream')
    uvicorn.run(app, host=HOST, port=MOCK, access_log=False)


def client():
    return httpx.Client(base_url=f'http://{HOST}:{API}', timeout=15, trust_env=False,
                        headers={'Authorization': 'Bearer '+(ROOT/CRED).read_text().strip()})


def call_sync(c):
    body = sync_ocr_body(MODELS[1], (ROOT/'probe.png').read_bytes())
    r = c.post('/maas/v1/chat/completions', json=body)
    assert r.status_code == 200 and r.headers['X-Usage-ID']
    return r.headers['X-Request-ID']


def task(c, key):
    image = (ROOT/'probe.png').read_bytes()
    asset = c.post('/maas/v1/artifacts', headers={'Content-Type': 'image/png'},
                   content=image).raise_for_status().json()['id']
    args = dict(headers={'Idempotency-Key': key},
                json=dict(model=MODELS[0], timeout_seconds=180, max_attempts=1,
                          input={'image': {'artifact_id': asset}}))
    a = c.post('/maas/v1/tasks', **args)
    b = c.post('/maas/v1/tasks', **args)
    assert a.status_code == 202 and b.is_success and a.json()['id'] == b.json()['id']
    return a.json()['id']


def stream(c, resp, count=128, delay=.001, slow=False):
    (ROOT/'chunks').write_text(json.dumps([count, delay]))
    body = dict(input='ok') if resp else dict(messages=[dict(role='user', content='ok')])
    path = '/maas/v1/responses' if resp else '/maas/v1/chat/completions'
    ticks, end = [], False
    start = CLOCK()
    with c.stream('POST', path, json=dict(body, model=CHAT, stream=True)) as r:
        assert r.is_success, r.status_code
        for line in r.iter_lines():
            if not line.startswith('data:'):
                continue
            raw = line[5:].strip()
            if raw == '[DONE]':
                end = True
                continue
            data = json.loads(raw)
            if data.get('type') == 'response.completed':
                end = True
            if (data.get('type') == 'response.output_text.delta' or
                    any(x.get('delta', {}).get('content') for x in data.get('choices', []))):
                ticks.append(CLOCK())
                if slow:
                    time.sleep(.002)
    assert len(ticks) == count and end, (len(ticks), end)
    return [round(1000*t, 3) for t in (ticks[0]-start,
            max((b-a for a,b in zip(ticks,ticks[1:])), default=0), ticks[-1]-start, CLOCK()-start)]


if __name__ == '__main__':
    os.umask(0o077)
    os.environ.update(environment())
    {'setup': setup, 'release': release, 'gateway': gateway}[sys.argv[1]]()
