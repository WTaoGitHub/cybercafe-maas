"""E18 deployment boundaries. Standalone children never bind a socket."""
import asyncio
import json
import logging
from pathlib import Path
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from maas_platform import api, diagnostics as d
from test_integration import env

ROOT = Path(__file__).resolve().parents[2]
SECRET = 'private-SENTINEL'


@pytest.mark.parametrize('case', ['import', 'factory', 'worker', 'observer', 'capacity', 'late'])
def test_deployment_protection(case):
    code = """
import builtins, logging, sys
from maas_platform import api_entry, diagnostics as d
case = sys.argv[1]
def fail(*args, **kwargs):
    logging.getLogger('uvicorn.error').error('private-SENTINEL')
    raise ValueError('private-SENTINEL')
if case == 'import':
    real = builtins.__import__
    def guarded(name, *args, **kw):
        if name == 'api':
            fail()
        return real(name, *args, **kw)
    builtins.__import__ = guarded
    api_entry.create_deployed_app()
elif case == 'factory':
    from maas_platform import api
    api.Settings.from_env = fail
    api_entry.create_deployed_app()
elif case == 'worker':
    from maas_platform import worker
    worker.Settings.from_env = fail
    worker.main()
elif case == 'observer':
    from maas_platform import observe
    sys.argv = ['observe', '--loop', '--output', 'unused']
    observe.Settings.from_env = fail
    observe.main()
elif case == 'capacity':
    from maas_platform import observe
    d.protect_process()
    observe.atomic = fail
    observe.capacity_loop(None, None, None, None, None)
else:
    import uvicorn
    uvicorn.Config('maas_platform.api_entry:create_deployed_app', factory=True, access_log=False)
    access = logging.getLogger('uvicorn.access')
    assert not access.hasHandlers()
    d.protect_process()
    assert not access.hasHandlers() and logging.getLogger('uvicorn.error').hasHandlers()
    access.warning('private-SENTINEL')
    assert d.start('api')
    logging.getLogger('httpx').warning('private-SENTINEL')
    try:
        raise ValueError('private-SENTINEL')
    except ValueError as exc:
        d.reported(exc)
        logging.getLogger('uvicorn.error').exception('private-SENTINEL')
    logging.getLogger('uvicorn.error').error('private-SENTINEL')
    logging.getLogger('maas.worker').warning('lease_heartbeat_unavailable executor=%s','private-SENTINEL')
    logging.getLogger('maas.observer').warning('alert_open code=%s severity=%s', 'DISK_LOW', 'critical')
    logging.getLogger('maas.observer').info('alert_resolved code=%s', 'DISK_LOW')
    d.stop()
    logging.getLogger('uvicorn.error').error('private-SENTINEL')
    logging.getLogger('maas.observer').warning('private-SENTINEL')
"""
    child = subprocess.Popen([sys.executable, '-B', '-c', code, case], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    print(case, child.pid, flush=True)
    try:
        out, err = child.communicate(timeout=12)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert child.returncode == (0 if case in ('late', 'capacity') else 1)
    assert not out and SECRET.encode() not in err and b'Traceback' not in err
    if case == 'late':
        assert [json.loads(line)['event'] for line in err.splitlines()] == [
            'operation_failed', 'operation_failed', 'lease_heartbeat_unavailable', 'alert_open', 'alert_resolved']
    else:
        assert not err


def test_embedded_lifecycle_untouched(env):
    _, _, settings, auth, _ = env
    handlers = list(logging.root.handlers)
    before = set(threading.enumerate())
    with TestClient(api.create_app(settings, auth)) as client:
        assert client.get('/healthz').status_code == 200
        assert not [t for t in set(threading.enumerate()) - before if t.name == 'maas-diagnostics']
    assert handlers == logging.root.handlers and d._writer is None


@pytest.mark.parametrize('stage', ['startup', 'cleanup'])
def test_failed_lifespan_stops_after_cleanup(env, monkeypatch, stage):
    _, _, settings, auth, _ = env
    app = api.create_app(settings, auth, deployed=True)
    rows = []
    monkeypatch.setattr(d, '_writer', None)
    monkeypatch.setattr(d, '_write', lambda data: rows.append(json.loads(data)))
    def migrate():
        assert d._writer.thread.is_alive()
        if stage == 'startup':
            raise ValueError(SECRET)
    async def cleanup(db, stop):
        await stop.wait()
        assert d._writer.thread.is_alive()
        raise ValueError(SECRET)
    monkeypatch.setattr(app.state.service.db, 'migrate', migrate)
    monkeypatch.setattr(api, 'shutdown_cleanup', cleanup)
    async def run():
        async with app.router.lifespan_context(app):
            assert stage == 'cleanup'
    with pytest.raises(ValueError, match=SECRET):
        asyncio.run(run())
    assert not d._writer.thread.is_alive()
    assert [row['code'] for row in rows] == [stage] and SECRET not in str(rows)


def test_deployment_command_and_incremental_build():
    deploy = ROOT / 'deploy/maas/control-plane'
    compose = (deploy / 'stacks/maas-core/compose.yaml').read_text()
    assert "'maas_platform.api_entry:create_deployed_app', --factory, --no-access-log," in compose
    for name in ('Dockerfile', 'compose.yaml'):
        entry = (deploy.parent / name).read_text()
        assert 'maas_platform.api_entry:create_deployed_app' in entry and '--no-access-log' in entry
    dockerfile = (deploy / 'config/maas-core/Dockerfile').read_text()
    assert 'maas_platform/migrations/030_usage_request_links.sql' in dockerfile
    for name in ('api_entry', 'api', 'diagnostics', 'worker', 'observe', 'capacity_trace', 'adapters',
                 'limits', 'capacity_admission', 'capacity_observe', 'inference_trace', 'ocr_connector',
                 'service', 'sync_ingress', 'chat_stream', 'responses_stream', 'usage_requests'):
        assert f'maas_platform/{name}.py' in dockerfile
