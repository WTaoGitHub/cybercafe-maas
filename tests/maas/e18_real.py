"""Small GPUStack smoke, isolated socket and synthetic project. No management writes."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from urllib.parse import urlparse

import httpx
import psycopg
from PIL import Image

from maas_platform.auth import AuthConnector
from maas_platform.config import Settings, private_text
from maas_platform.maintenance import Maintenance
from maas_platform.model_ids import build_catalog, digest
from maas_platform.model_snapshot import platform_signature
from maas_platform.observability import snapshot
from maas_platform.recovery import probe_registered_models
from maas_platform.service import TaskService
from e18_gate import commands, wait
from e18_isolated import API, CHAT, HOST, MARK, environment

HERE = Path('/runs/real')
SOURCE = Path('/source')
OCR = 'ocr.default'
PROJECT = 'test_agent_e18_real'


def prepare():
    # Never use the deployment database, artifacts, project, pepper or published model files for writes.
    assert Path('/.dockerenv').is_file() and Path('/pg-socket/.s.PGSQL.49723').is_socket()
    os.umask(0o077)
    HERE.mkdir(mode=0o700)
    uri = os.environ['MAAS_GPUSTACK_URL']
    assert urlparse(uri).hostname == HOST
    os.environ.update(environment('e18_real_test'))
    os.environ.update(MAAS_GPUSTACK_URL=uri, MAAS_CAPACITY_GPUSTACK_KEY_FILE='/source/observe',
                      MAAS_ARTIFACT_ROOT=str(HERE/'artifacts'), MAAS_BINDINGS_FILE=str(HERE/'bindings'),
                      MAAS_CATALOG_FILE=str(HERE/'catalog'), MAAS_PEPPER_FILE=str(HERE/'pepper'),
                      MAAS_CAPACITY_POLICY_FILE=str(HERE/'policy'))
    def read(name):
        return json.loads((SOURCE/name).read_text())

    def write(name, data):
        (HERE/name).write_text(json.dumps(data))

    (HERE/'pepper').write_text(secrets.token_hex(24))
    keys = [CHAT, OCR]
    data = {k:read('catalog')[k] for k in keys}
    write('catalog', data)
    policy = read('policy')
    policy['pools'] = {k:policy['pools'][k] for k in keys}
    write('policy', policy)
    write('bindings', dict(credentials=[dict(id=PROJECT, project=PROJECT,
                                              models=keys, secret_file='/source/infer')]))
    cfg = Settings.from_env()
    catalog = build_catalog(data)
    # Preserve the operator's actual model evidence for these two unchanged protocols.
    models = read('capabilities')['models']
    snap = dict(version=1, platform=platform_signature(cfg), catalog_sha256=catalog.digest,
                models={key:models[key] for key in keys})
    catalog.capabilities_sha256 = digest(snap)
    write('model-capabilities.json', snap)
    write('model-names.json', catalog.record())
    Image.new('RGB', (64, 32), 'white').save(HERE/'probe.png')
    return cfg, catalog


def run():
    cfg, catalog = prepare()
    key = private_text('/source/infer')
    report = {}
    with ExitStack() as stack:
        db = stack.enter_context(psycopg.connect(cfg.database_url, autocommit=True))
        def scalar(sql):
            return db.execute(sql).fetchone()[0]
        assert scalar("SELECT count(*) FROM pg_tables WHERE schemaname='public'") == 0
        service = TaskService(cfg, AuthConnector(cfg))
        stack.callback(service.auth.client.close)
        service.db.migrate()
        service.pause(True, PROJECT)
        control = Maintenance(service)
        c = stack.enter_context(httpx.Client(base_url=f'http://{HOST}:{API}',
            headers={'Authorization':'Bearer '+key}, timeout=75, trust_env=False))
        def stop(p):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=15)
            assert p.returncode in (0, -15)

        for role in ('observer', 'api', 'executor'):
            args = commands(True)[role]
            if role == 'observer':
                args[-1] = str(HERE/'monitor')
            log = stack.enter_context((HERE/(role+'.log')).open('wb'))
            p = subprocess.Popen(args if role=='api' else [sys.executable, '-m', *args],
                                 stdout=log, stderr=log)
            stack.callback(stop, p)
            print(role, p.pid, flush=True)
            if role == 'observer':
                wait(lambda: scalar('SELECT count(*) FROM capacity_snapshot WHERE expires_at>now()'))
                pools = scalar('SELECT budget FROM capacity_snapshot')['pools']
                assert pools[CHAT]['total'] and pools[OCR]['explicitly_stopped']
                service.set_capacity_mode(True)
            if role == 'api':
                wait(lambda: p.poll() is None and c.get('/healthz?private='+MARK).is_success)
        path = '/maas/v1/chat/completions'
        body = dict(model=catalog.public[CHAT], max_tokens=16, temperature=0,
                    messages=[dict(role='user', content='Reply only OK.')])
        ids = []
        for streaming in (False, True):
            r = c.post(path, json=dict(body, stream=streaming))
            assert r.status_code == 503, r.status_code
            ids.append(r.headers['X-Request-ID'])
        report['paused_rejections'] = len(ids)
        probes = []
        assert control.status()['reason'] == PROJECT
        control.resume(lambda: probes.extend(probe_registered_models(service, PROJECT, HERE/'probe.png')))
        assert len(probes) == 1 and scalar('SELECT count(*) FROM ocr_usage_records') == 0
        report['unmetered_probes'] = len(probes)
        with c.stream('POST', path, json=dict(body, stream=True)) as r:
            assert r.status_code==200, r.status_code
            ids.append(r.headers['X-Request-ID'])
            frames = [line[5:].strip() for line in r.iter_lines() if line.startswith('data:')]
            assert frames[-1]=='[DONE]'
            assert any(choice.get('delta',{}).get('content') for line in frames[:-1]
                       for choice in json.loads(line)['choices'])
            report['stream_terminal'] = True
        r = c.post(path, json=dict(body, stream=False))
        assert r.status_code == 200 and r.json()['choices'][0]['message']['content']
        ids.append(r.headers['X-Request-ID'])
        assert c.get('/maas/v1/usages/'+r.headers['X-Usage-ID']).is_success
        report['nonstream'] = True
        # The existing OCR pool has no replicas. Only test submission/reuse, then cancel our queued job.
        assert scalar('SELECT budget FROM capacity_snapshot')['pools'][OCR]['explicitly_stopped']
        a = c.post('/maas/v1/artifacts', headers={'Content-Type':'image/png'},
                   content=(HERE/'probe.png').read_bytes()).raise_for_status().json()['id']
        args = dict(headers={'Idempotency-Key':PROJECT}, json={
            'model':catalog.public[OCR], 'input':{'image':{'artifact_id':a}}, 'max_attempts':1})
        first, again = [c.post('/maas/v1/tasks', **args) for _ in range(2)]
        assert first.status_code==202 and again.is_success
        ident = first.json()['id']
        assert ident == again.json()['id'] and scalar('SELECT count(*) FROM tasks') == 1
        result = c.post('/maas/v1/tasks/'+ident+'/cancel')
        assert result.json()['status']=='CANCELLED' and scalar('SELECT count(*) FROM task_attempts') == 0
        report['async_status'] = [first.status_code, again.status_code, 'CANCELLED']
        metrics = snapshot(service)
        report['monitor'] = int(sum(x['quantity'] for x in metrics['sync_usage']))
        report['receipts'] = scalar('SELECT count(*) FROM ocr_usage_records')
        assert report['monitor'] == report['receipts'] == 2
        assert not metrics['unknown_sync_activity'] and not metrics['unknown_backend_activity']
        assert scalar("SELECT count(*) FROM sync_activity WHERE outcome='SUCCEEDED'") == 3
        service.pause(True, PROJECT)
        assert control.status()['managed_requests_drained']
    rows = []
    for path in HERE.glob('*.log'):
        raw = path.read_bytes()
        assert key.encode() not in raw and MARK.encode() not in raw and b'Traceback' not in raw
        rows.extend(json.loads(line) for line in raw.splitlines())
    assert not any(x['event']=='log_dropped' for x in rows)
    assert len(set(ids))==4 and all(any(x.get('request_id')==i for x in rows) for i in ids)
    assert sorted(x['created'] for x in rows if x['event']=='task_submitted' and x['task_id']==ident)==[False,True]
    report['correlated'] = len(ids)
    assert sum(x.get('receipt')=='written' for x in rows)==2
    print(json.dumps(report))
    (HERE/'report.json').write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    run()
