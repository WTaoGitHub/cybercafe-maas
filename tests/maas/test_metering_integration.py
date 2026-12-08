import asyncio,base64,json
import os
from pathlib import Path
import shutil
import socket
import subprocess
from threading import Thread
import time

import httpx,pytest
import uvicorn
from maas_platform.worker import Worker
from test_integration import env,headers
from test_inline_tasks_integration import setup,post
from test_consumer_ocr import png


def configured(env,monkeypatch,usage=None,status=200):
    factory=httpx.AsyncClient;client,s,settings=setup(env,monkeypatch)
    value={'text':'hello','lines':[{'text':'hello','score':.9,'box':[[0,0],[1,0],[1,1],[0,1]]}],'elapsed_ms':1,'node':'test'}
    envelope={'choices':[{'message':{'content':json.dumps(value)}}]}
    if usage is not None:envelope['usage']=usage
    def response(req):return httpx.Response(status,json=envelope)
    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient',lambda **kw:factory(transport=httpx.MockTransport(response),**kw))
    client.app.state.sync_ingress.client_factory=lambda **kw:factory(transport=httpx.MockTransport(response),**kw)
    return client,s,settings


def ledger(s):
    with s.db.transaction() as c:return c.execute('SELECT count(*) n FROM ocr_usage_records').fetchone()['n']


def test_task_query_can_skip_reading_result(env, monkeypatch):
    client, service, _ = configured(env, monkeypatch)
    ident = post(client).json()['id']
    assert Worker(service).run_once()
    path = '/maas/v1/tasks/' + ident
    default = client.get(path, headers=headers()).json()
    assert default['status'] == 'SUCCEEDED' and default['result']['text'] == 'hello'
    assert client.get(path, headers=headers(), params={'include_result': 'true'}).json() == default

    def unexpected_read(*args):
        pytest.fail('State-only polling tried to read the result file')

    monkeypatch.setattr(service, 'artifact', unexpected_read)
    reply = client.get(path, headers=headers(), params={'include_result': 'false'})
    assert reply.status_code == 200 and reply.headers['cache-control'] == 'no-store'
    assert reply.json() == {**default, 'result': None}
    invalid = client.get(path, headers=headers(), params={'include_result': 'invalid'})
    assert invalid.status_code == 422 and invalid.json()['error']['code'] == 'INPUT_INVALID'


def test_task_query_through_nginx(env, monkeypatch, tmp_path):
    """Run via pytest with nginx on PATH and MAAS_TEST_DATABASE_URL set to a disposable database."""
    nginx = shutil.which('nginx')
    if nginx is None:
        pytest.skip('Requires an nginx binary on PATH')

    usage = {'prompt_tokens': 11, 'completion_tokens': 22, 'total_tokens': 33}
    client, service, _ = configured(env, monkeypatch, usage)
    task_id = post(client).json()['id']
    assert Worker(service).run_once()

    template = (Path(__file__).resolve().parents[2] / 'deploy/maas/edge.nginx.conf').read_text()
    config = tmp_path / 'nginx.conf'
    (tmp_path / 'logs').mkdir()
    with socket.socket() as api_socket, socket.socket() as edge_socket:
        api_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        edge_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        api_socket.bind(('127.0.0.1', int(os.environ.get('MAAS_TEST_API_PORT', '0'))))
        edge_socket.bind(('127.0.0.1', int(os.environ.get('MAAS_TEST_NGINX_PORT', '0'))))
        api_port = api_socket.getsockname()[1]
        edge_port = edge_socket.getsockname()[1]
        config.write_text(template.replace('/tmp/', str(tmp_path) + '/')
                          .replace('127.0.0.1:18831', f'127.0.0.1:{edge_port}')
                          .replace('listen [::1]:18831;', '')
                          .replace('127.0.0.1:18830', f'127.0.0.1:{api_port}'))
        command = [nginx, '-p', str(tmp_path), '-c', str(config)]
        subprocess.run([*command, '-t'], check=True, timeout=5)

        server = uvicorn.Server(uvicorn.Config(client.app, lifespan='off', log_level='warning'))
        thread = Thread(target=server.run, kwargs={'sockets': [api_socket]})
        thread.start()
        edge_socket.close()
        try:
            with subprocess.Popen([*command, '-g', 'daemon off; master_process off;']) as edge:
                try:
                    print(f'MaaS PID {os.getpid()} on {api_port}, Nginx PID {edge.pid} on {edge_port}')
                    deadline = time.monotonic() + 5
                    while edge.poll() is None and time.monotonic() < deadline:
                        if server.started:
                            try:
                                with socket.create_connection(('127.0.0.1', edge_port), timeout=.1):
                                    break
                            except OSError:
                                pass
                        time.sleep(.02)
                    else:
                        pytest.fail('Nginx or its MaaS upstream did not start')

                    with httpx.Client(base_url=f'http://127.0.0.1:{edge_port}', headers=headers(), trust_env=False) as proxy:
                        path = '/maas/v1/tasks/' + task_id
                        full_receipt = proxy.get(f'{path}/usage').json()
                        images = {'successful_images': 1}
                        tokens = {'input_tokens': 11, 'output_tokens': 22}
                        for query, result_included, expected_usage in (
                            ('', True, full_receipt),
                            ('include_result=true', True, full_receipt),
                            ('include_result=false', False, full_receipt),
                            ('usage_type=images', True, images),
                            ('usage_type=tokens', True, tokens),
                            ('include_result=false&usage_type=tokens', False, tokens),
                            ('usage_type=tokens&include_result=false', False, tokens),
                            ('include_result=true&usage_type=tokens', True, tokens),
                            ('usage_type=tokens&include_result=true', True, tokens),
                        ):
                            response = proxy.get(f'{path}?{query}')
                            assert response.status_code == 200, query
                            assert response.headers['cache-control'] == 'no-store'
                            body = response.json()
                            assert body['status'] == 'SUCCEEDED' and body['error'] is None
                            assert body['usage'] == expected_usage
                            assert (body['result'] is not None) == result_included
                            if result_included:
                                assert body['result']['text'] == 'hello'
                        invalid = proxy.get(path + '?include_result=invalid')
                        assert invalid.status_code == 422 and invalid.json()['error']['code'] == 'INPUT_INVALID'
                        for query in ('include_result=false&unknown=value', 'include_result=false&include_result=true'):
                            assert proxy.get(f'{path}?{query}').status_code == 400
                        assert proxy.get(path + '/usage?include_result=false').status_code == 400
                finally:
                    edge.terminate()
                    try:
                        edge.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        edge.kill()
                        edge.wait(timeout=5)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


@pytest.mark.parametrize('usage,available',[(None,False),({'prompt_tokens':11,'completion_tokens':22,'total_tokens':33},True),({'prompt_tokens':0,'completion_tokens':0},True),({'prompt_tokens':1,'completion_tokens':-1},False)])
def test_async_images_tokens_and_queries_survive_file_expiry(env,monkeypatch,usage,available):
    client,s,_=configured(env,monkeypatch,usage);task=post(client).json();assert Worker(s).run_once()
    row=client.get('/maas/v1/tasks/'+task['id'],headers=headers()).json();assert row['status']=='SUCCEEDED'
    result=client.get('/maas/v1/artifacts/'+row['result_artifact_id'],headers=headers()).json()
    assert 'usage' not in result
    meter=result['metering'];assert meter['successful_images']==1 and meter['tokens']['status']==('available' if available else 'unavailable')
    assert row['usage']==meter
    assert client.get('/maas/v1/tasks/'+task['id'],headers=headers(),params={'usage_type':'images'}).json()['usage']=={'successful_images':1}
    assert row['result']==result['outputs'] and row['error'] is None
    assert row['result_artifact']['id'] == row['result_artifact_id']
    assert row['result_artifact']['status'] == 'AVAILABLE'
    assert 'state' not in row and 'error_code' not in row
    assert meter['tokens']['input_tokens']==(usage['prompt_tokens'] if available else None)
    for path in ['/maas/v1/tasks/'+task['id']+'/usage','/maas/v1/usage/'+meter['id']]:
        reply=client.get(path,headers=headers());assert reply.json()==meter and reply.headers['cache-control']=='no-store'
        assert client.get(path,headers=headers('b')).status_code==404
    assert post(client).status_code==200 and ledger(s)==1 and not Worker(s).run_once()
    with s.db.transaction() as c:c.execute("UPDATE artifacts SET expires_at=now()-interval '1 second'")
    metadata = client.get('/maas/v1/tasks/'+task['id'], headers=headers(), params={'include_result': 'false'}).json()
    assert metadata['status'] == 'SUCCEEDED' and metadata['result'] is None and metadata['error'] is None
    assert metadata['result_artifact']['status'] == 'EXPIRED' and metadata['result_artifact']['deleted_at'] is None
    s.cleanup()
    expired=client.get('/maas/v1/tasks/'+task['id'],headers=headers()).json()
    assert expired['usage']==meter and expired['status']=='SUCCEEDED'
    assert expired['result'] is None and expired['error']['code']=='RESULT_EXPIRED'
    assert expired['result_artifact']['status'] == 'DELETED' and expired['result_artifact']['deleted_at'] is not None
    assert client.get('/maas/v1/artifacts/'+row['result_artifact_id'],headers=headers()).status_code==410
    assert client.get('/maas/v1/usage/'+meter['id'],headers=headers()).json()==meter


@pytest.mark.parametrize('path',['/gpustack/v1/chat/completions','/maas/v1/chat/completions'])
@pytest.mark.parametrize('model',['PP-OCRv4','ocr.default'])
def test_sync_header_and_persistent_usage_with_body_compatibility(env,monkeypatch,path,model):
    client,s,_=configured(env,monkeypatch,{'prompt_tokens':3,'completion_tokens':4})
    image=base64.b64encode(png()).decode()
    body={'model':model,'messages':[{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,'+image}}]}]}
    r=client.post(path,headers=headers(),json=body);assert r.status_code==200
    assert json.loads(r.json()['choices'][0]['message']['content'])['text']=='hello'
    meter=client.get('/maas/v1/usage/'+r.headers['X-Usage-ID'],headers=headers()).json()
    assert meter['model']=='ocr.default'
    assert meter['successful_images']==1 and meter['tokens']['input_tokens']==3 and meter['tokens']['output_tokens']==4 and meter['revision']=='ocr-r1'
    assert ledger(s)==1
    with s.db.transaction() as c:assert c.execute('SELECT count(*) n FROM sync_usage_events').fetchone()['n']==1


@pytest.mark.parametrize('kind',['pending','cancel','failed','unknown','legacy'])
def test_no_final_usage_for_ineligible_or_historical_task(env,monkeypatch,kind):
    client,s,_=configured(env,monkeypatch,status=503 if kind=='unknown' else 403 if kind=='failed' else 200)
    task=post(client).json()
    if kind=='cancel':s.cancel(s.auth.authenticate('gpustack_registered_a'),task['id'])
    elif kind!='pending':
        assert Worker(s).run_once()
        if kind=='legacy':
            with s.db.transaction() as c:c.execute('DELETE FROM ocr_usage_records')
    assert client.get('/maas/v1/tasks/'+task['id'],headers=headers()).json()['usage'] is None
    r=client.get('/maas/v1/tasks/'+task['id']+'/usage',headers=headers());assert r.status_code==404 and r.json()['error']['code']=='USAGE_NOT_AVAILABLE' and ledger(s)==0


def test_probe_is_excluded(env,monkeypatch):
    client,s,_=configured(env,monkeypatch);s.pause(True)
    who=s.auth.authenticate('gpustack_registered_a');body={'model':'ocr.default','messages':[{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(png()).decode()}}]}]}
    r=asyncio.run(client.app.state.sync_ingress.infer(who,body,probe=True))
    assert r.status_code==200 and 'X-Usage-ID' not in r.headers and ledger(s)==0


def test_ledger_failure_rolls_back_success_and_metering(env,monkeypatch):
    client,s,_=configured(env,monkeypatch);task=post(client).json()
    def fail(*args):raise RuntimeError('ledger unavailable')
    monkeypatch.setattr('maas_platform.metering.persist',fail)
    assert Worker(s).run_once()
    assert ledger(s)==0
    with s.db.transaction() as c:
        assert c.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n']==0
        assert c.execute('SELECT state FROM tasks WHERE id=%s',(task['id'],)).fetchone()['state']=='RUNNING'


def test_new_ledger_does_not_backfill_old_successes(env,monkeypatch):
    client,s,_=configured(env,monkeypatch);task=post(client).json();assert Worker(s).run_once()
    with s.db.transaction() as c:c.execute('DELETE FROM ocr_usage_records')
    s.db.migrate()
    assert ledger(s)==0
    with s.db.transaction() as c:
        assert c.execute('SELECT count(*) n FROM task_usage_events').fetchone()['n']==1
        assert c.execute('SELECT state FROM tasks WHERE id=%s',(task['id'],)).fetchone()['state']=='SUCCEEDED'
    assert client.get('/maas/v1/tasks/'+task['id']+'/usage',headers=headers()).status_code==404
