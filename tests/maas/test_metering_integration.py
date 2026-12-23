import asyncio,base64,json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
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


@contextmanager
def edge_proxy(app, tmp_path, name):
    """Run via pytest with nginx on PATH and MAAS_TEST_DATABASE_URL set to a disposable database."""
    nginx = shutil.which('nginx')
    if nginx is None:
        pytest.skip('Requires an nginx binary on PATH')

    template = (Path(__file__).resolve().parents[2] / 'deploy/maas' / name).read_text()
    if name.endswith('.example'):
        template = 'events {} http {\n' + template + '\n}'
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

        server = uvicorn.Server(uvicorn.Config(app, access_log=False, lifespan='off', log_config=None))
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
                        yield proxy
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


def test_task_query_through_nginx(env, monkeypatch, tmp_path):
    usage = {'prompt_tokens': 11, 'completion_tokens': 22, 'total_tokens': 33}
    client, service, _ = configured(env, monkeypatch, usage)
    task_id = post(client).json()['id']
    assert Worker(service).run_once()

    with edge_proxy(client.app, tmp_path, 'edge.nginx.conf') as proxy:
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


@pytest.mark.parametrize('name', ['edge.nginx.conf', 'edge.nginx.conf.example'])
def test_usage_request_through_nginx(env, monkeypatch, tmp_path, name):
    client, service, _ = configured(env, monkeypatch, {'prompt_tokens': 3, 'completion_tokens': 4})
    prefix = '/maas/v1/usage-requests'
    ident = 'A..b-1_2'
    path = prefix + '/' + ident
    with edge_proxy(client.app, tmp_path, name) as proxy:
        def check(method, url, status, *, edge=False, **kwargs):
            reply = proxy.request(method, url, **kwargs)
            assert reply.status_code == status, url
            assert reply.headers.get_list('cache-control') == ['no-store'], url
            assert ('x-request-id' not in reply.headers) == edge, url
            return reply

        for method in ('HEAD', 'POST', 'OPTIONS'):
            check(method, path, 404, edge=True)
        for malformed in (prefix, prefix + '/', prefix + '/.' + ident, prefix + '/' + 'x' * 129,
                          prefix + '//x', path + '/', path + '/extra', prefix + '/%41',
                          prefix + '/%2e%2e/usages', prefix + '%2f..%2fusages', '/maas//v1/usage-requests/x'):
            check('GET', malformed, 404, edge=True)
        check('GET', path + '?model=test', 400, edge=True)
        check('GET', path + '?limit=1;cursor=x', 400, edge=True)
        assert 'cache-control' not in proxy.get(prefix + '-other').headers

        check('GET', path, 401, headers=headers('unregistered'))
        check('GET', path + '?limit=1&limit=2', 422)
        check('GET', path + '?cursor=x%2Fy&limit=2', 422)
        image = 'data:image/png;base64,' + base64.b64encode(png()).decode()
        body = {'model': 'ocr.default', 'messages': [{'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': image}}]}]}
        duplicate = proxy.post('/maas/v1/chat/completions', headers=[('X-Request-ID', ident)] * 2, json=body)
        assert duplicate.status_code == 200 and 'x-usage-id' in duplicate.headers
        check('GET', path, 404)
        response = proxy.post('/maas/v1/chat/completions', headers={'X-Request-ID': ident}, json=body)
        assert response.status_code == 200 and response.headers['x-request-id'] != ident
        item, = check('GET', path + '?limit=1', 200).json()['items']
        assert item['status'] == 'final' and item['usage']['id'] == response.headers['x-usage-id']
        for code in (403, 503):
            monkeypatch.setattr(service.auth.client, 'send', lambda request: httpx.Response(code))
            check('GET', path, code)
    access = tmp_path / 'logs' / 'access.log'
    assert not access.exists() or access.stat().st_size == 0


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
    for path in ['/maas/v1/tasks/'+task['id']+'/usage','/maas/v1/usages/'+meter['id']]:
        reply=client.get(path,headers=headers());assert reply.json()==meter and reply.headers['cache-control']=='no-store'
        assert client.get(path,headers=headers('b')).status_code==404
        assert client.get(path,headers=headers(),params={'usage_type':'images'}).status_code==422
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
    assert client.get('/maas/v1/usages/'+meter['id'],headers=headers()).json()==meter


@pytest.mark.parametrize('path',['/gpustack/v1/chat/completions','/maas/v1/chat/completions'])
@pytest.mark.parametrize('model',['PP-OCRv4','ocr.default'])
def test_sync_header_and_persistent_usage_with_body_compatibility(env,monkeypatch,path,model):
    client,s,_=configured(env,monkeypatch,{'prompt_tokens':3,'completion_tokens':4})
    image=base64.b64encode(png()).decode()
    body={'model':model,'messages':[{'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,'+image}}]}]}
    r=client.post(path,headers=headers(),json=body);assert r.status_code==200
    assert json.loads(r.json()['choices'][0]['message']['content'])['text']=='hello'
    meter=client.get('/maas/v1/usages/'+r.headers['X-Usage-ID'],headers=headers()).json()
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


def test_list_usages_time_range_filters_cursor_and_project_isolation(env, monkeypatch):
    client, s, settings = configured(env, monkeypatch, {'prompt_tokens': 5, 'completion_tokens': 7})
    cfg = json.loads(settings.catalog_file.read_text())
    cfg['ocr.other'] = {'driver': 'gpustack.ocr', 'upstream_model': 'other-ocr', 'revision': 'other-r1', 'max_runtime_s': 25}
    settings.catalog_file.write_text(json.dumps(cfg))
    bindings = json.loads(settings.bindings_file.read_text())
    for item in bindings['credentials']:
        for model_name in ('ocr.default', 'ocr.other'):
            if model_name not in item['models']:
                item['models'].append(model_name)
    settings.bindings_file.write_text(json.dumps(bindings))

    image = base64.b64encode(png()).decode()
    sync_body = {'model': 'PP-OCRv4', 'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + image}}]}]}
    s1 = client.post('/maas/v1/chat/completions', headers=headers(), json=sync_body)
    s2 = client.post('/maas/v1/chat/completions', headers=headers(), json=sync_body)
    sb = client.post('/maas/v1/chat/completions', headers=headers('b'), json=sync_body)
    assert s1.status_code == s2.status_code == sb.status_code == 200

    t1 = post(client, idem='list-t1').json()['id']
    t2 = post(client, idem='list-t2', model='ocr.other').json()['id']
    assert Worker(s).run_once() and Worker(s).run_once()

    id_s1, id_s2, id_sb = s1.headers['X-Usage-ID'], s2.headers['X-Usage-ID'], sb.headers['X-Usage-ID']
    id_t1, id_t2 = f'usage_task_{t1}', f'usage_task_{t2}'
    base = datetime(2026, 12, 8, 10, 0, 0, tzinfo=timezone.utc)
    tied_id_1, tied_id_2 = sorted([id_s2, id_t1])
    with s.db.transaction() as c:
        c.execute('UPDATE ocr_usage_records SET created_at=%s WHERE id=%s', (base, id_s1))
        c.execute('UPDATE ocr_usage_records SET created_at=%s WHERE id=%s', (base + timedelta(minutes=5), tied_id_1))
        c.execute('UPDATE ocr_usage_records SET created_at=%s WHERE id=%s', (base + timedelta(minutes=5), tied_id_2))
        c.execute('UPDATE ocr_usage_records SET created_at=%s WHERE id=%s', (base + timedelta(minutes=10), id_t2))
        c.execute('UPDATE ocr_usage_records SET created_at=%s WHERE id=%s', (base + timedelta(minutes=1), id_sb))

    # Full project-a listing ordered by (created_at ASC, id ASC), paginated with limit=2.
    pages, seen_ids, cursor = [], [], None
    while True:
        params = {'limit': 2} if cursor is None else {'limit': 2, 'cursor': cursor}
        resp = client.get('/maas/v1/usages', headers=headers(), params=params)
        assert resp.status_code == 200
        assert resp.headers['cache-control'] == 'no-store'
        body = resp.json()
        pages.append(body)
        seen_ids.extend(item['id'] for item in body['items'])
        if not body['has_more']:
            assert body['next_cursor'] is None
            break
        cursor = body['next_cursor']
    assert seen_ids == [id_s1, tied_id_1, tied_id_2, id_t2]
    assert id_sb not in seen_ids
    assert len(pages) == 2 and [len(p['items']) for p in pages] == [2, 2]

    # Project b sees only its own receipt.
    b_list = client.get('/maas/v1/usages', headers=headers('b')).json()
    assert [item['id'] for item in b_list['items']] == [id_sb] and b_list['has_more'] is False

    # Half-open [start_time, end_time) boundary: start inclusive, end exclusive.
    window = client.get(
        '/maas/v1/usages',
        headers=headers(),
        params={
            'start_time': base.isoformat(),
            'end_time': (base + timedelta(minutes=10)).isoformat(),
        },
    ).json()
    assert [item['id'] for item in window['items']] == [id_s1, tied_id_1, tied_id_2]

    # Filters: source_type and model (public name and canonical name).
    sync_only = client.get('/maas/v1/usages', headers=headers(), params={'source_type': 'sync'}).json()
    assert [item['id'] for item in sync_only['items']] == [id_s1, id_s2]
    pp_public = client.get('/maas/v1/usages', headers=headers(), params={'model': 'PP-OCRv4'}).json()
    pp_canonical = client.get('/maas/v1/usages', headers=headers(), params={'model': 'ocr.default'}).json()
    assert pp_public == pp_canonical
    assert [item['id'] for item in pp_public['items']] == [id_s1, tied_id_1, tied_id_2]
    other_model = client.get('/maas/v1/usages', headers=headers(), params={'model': 'ocr.other', 'source_type': 'task'}).json()
    assert [item['id'] for item in other_model['items']] == [id_t2]

    # Validation errors.
    first_page = client.get('/maas/v1/usages', headers=headers(), params={'limit': 1}).json()
    assert first_page['has_more'] is True and first_page['next_cursor']
    for bad_params in (
        {'start_time': '2026-12-08T10:00:00'},
        {'start_time': (base + timedelta(minutes=5)).isoformat(), 'end_time': base.isoformat()},
        {'start_time': base.isoformat(), 'end_time': base.isoformat()},
        {'source_type': 'batch'},
        {'model': '   '},
        {'limit': 0},
        {'limit': 501},
        {'cursor': 'invalid-cursor'},
        {'cursor': first_page['next_cursor'], 'source_type': 'sync'},
        {'unknown': '1'},
    ):
        err = client.get('/maas/v1/usages', headers=headers(), params=bad_params)
        assert err.status_code == 422 and err.json()['error']['code'] == 'INPUT_INVALID', bad_params
    dup = client.get('/maas/v1/usages?limit=1&limit=2', headers=headers())
    assert dup.status_code == 422 and dup.json()['error']['code'] == 'INPUT_INVALID'

    # Single receipt endpoints reject usage_type and old singular path is gone.
    for url in (f'/maas/v1/usages/{id_s1}?usage_type=images', f'/maas/v1/tasks/{t1}/usage?usage_type=images'):
        r = client.get(url, headers=headers())
        assert r.status_code == 422 and r.json()['error']['code'] == 'INPUT_INVALID'
    assert client.get(f'/maas/v1/usage/{id_s1}', headers=headers()).status_code == 404
