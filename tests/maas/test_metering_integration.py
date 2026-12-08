import asyncio,base64,json
import httpx,pytest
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


@pytest.mark.parametrize('usage,available',[(None,False),({'prompt_tokens':11,'completion_tokens':22,'total_tokens':33},True),({'prompt_tokens':0,'completion_tokens':0},True),({'prompt_tokens':1,'completion_tokens':-1},False)])
def test_async_images_tokens_and_queries_survive_file_expiry(env,monkeypatch,usage,available):
    client,s,_=configured(env,monkeypatch,usage);task=post(client).json();assert Worker(s).run_once()
    row=client.get('/maas/v1/tasks/'+task['id'],headers=headers()).json();assert row['status']=='SUCCEEDED'
    result=client.get('/maas/v1/artifacts/'+row['result_artifact_id'],headers=headers()).json()
    assert 'usage' not in result
    meter=result['metering'];assert meter['successful_images']==1 and meter['tokens']['status']==('available' if available else 'unavailable')
    assert row['usage']=={'successful_images':1}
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
    assert expired['usage']=={'successful_images':1} and expired['status']=='SUCCEEDED'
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
