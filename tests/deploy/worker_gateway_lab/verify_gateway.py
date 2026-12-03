"""Exercise the isolated worker gateway with synthetic identities and TLS."""
import os,sys,json,ssl,asyncio,uuid,time,subprocess
from pathlib import Path
import httpx
from websockets.asyncio.client import connect
from gpustack.websocket_proxy.message import BaseClientInfo
from verify_p1 import SyntheticCollector
ROOT=Path('/run/e9-b5')
DIRECT='http://127.0.0.1:30080'
cert=ssl.create_default_context(cafile=str(ROOT/'tls/tls.crt'))
def peer(addr,source='127.0.0.1'):
 return httpx.Client(base_url=addr,transport=httpx.HTTPTransport(verify=cert,local_address=source),trust_env=False,timeout=6)
def require(r,s):
 assert r.status_code==s,(r.request.url.path,r.status_code,s)
 return r.json() if r.content and r.headers.get('content-type','').startswith('application/json') else None
def tcp_closed(client):
 try:r=client.get('/healthz')
 except httpx.TransportError:return True
 return False
def status():
 with peer('http://127.0.0.2:28080') as c:
  require(c.get('/version'),200)
  require(c.post('/internal/maas/worker-enrollment',json={}),404)
 with peer('http://127.0.0.2:28080','127.0.0.3') as c: require(c.get('/version'),403)
 for port in (18840,18841):
  with peer(f'https://127.0.0.2:{port}') as c:
   a=c.get('/healthz');require(a,200);assert a.json()['backend']==port
  with peer(f'https://127.0.0.2:{port}','127.0.0.3') as c: assert tcp_closed(c)
 for addr in ('127.0.0.1','127.0.0.2'):
  with peer(f'https://{addr}:28443') as c:
   def auth(role):return role,(ROOT/'auth'/f'{role}.password').read_text().strip()
   require(c.get('/v2/'),401)
   a=c.get('/v2/',auth=auth('reader'));require(a,200);assert a.json()['backend']==18500
   require(c.post('/v2/blob',auth=auth('reader')),401)
   require(c.post('/v2/blob',auth=auth('publisher')),202)
 with peer('https://127.0.0.2:28443','127.0.0.3') as c: assert tcp_closed(c)
 with peer('https://127.0.0.2:18444') as c:
  require(c.get('/version'),200)
  for uri in ('/internal/maas/worker-enrollment','/internal/maas/worker-handoff','/internal/maas/worker-retire','/maas/internal/pp-ocr-execution'):
   require(c.post(uri,json={}),404)
  require(c.post('/maas/internal/worker-shutdown-events',json={}),401)
  require(c.post('/maas/internal/worker-shutdown-events?x=1',json={}),400)
  require(c.get('/maas/internal/worker-shutdown-events'),403)
 with peer('https://127.0.0.2:18444','127.0.0.3') as c:require(c.get('/version'),403)
 return True
async def register():
 key=(ROOT/'enrollment.key').read_text().strip()
 def bearer(x):return {'Authorization':'Bearer '+x}
 gpu='GPU-'+str(uuid.uuid4())
 folder=ROOT/'fixture'
 folder.mkdir(exist_ok=True)
 payload=SyntheticCollector(folder,gpu).timed_collect().model_dump(mode='json')
 payload.update(name=gpu,external_id=gpu,labels={})
 with peer(DIRECT) as a, peer('https://127.0.0.2:18444') as f:
  require(a.post('/auth/login',data={'username':'admin','password':os.environ['GPUSTACK_BOOTSTRAP_PASSWORD']}),200)
  before=require(a.get('/v2/clusters'),200)['items']
  cluster=before[0]['id'] if before else require(a.post('/v2/clusters',json={'name':'batch5-lab','provider':'Docker'}),200)['id']
  rec=require(a.post('/internal/maas/worker-enrollment',headers=bearer(key),json={'cluster_id':cluster,'gpu_uuid':gpu}),200)
  route='/internal/maas/worker-handoff'
  first=require(a.post(route,headers=bearer(key),json={'worker_id':rec['worker_id'],'session_id':str(uuid.uuid4())}),200)
  def native(path,t,expected,body=None):
   return require(f.post(path,headers=bearer(t),json=body),expected)
  old=native('/v2/workers',first['registration_token'],200,payload)
  assert old['id']==rec['worker_id']
  native('/v2/workers',first['registration_token'],403,payload)
  native('/v2/worker-heartbeat',old['token'],204)
  subprocess.run(['runuser','-u','postgres','--','psql','-XAtqc',
      "UPDATE workers SET state='NOT_READY',heartbeat_time=(CURRENT_TIMESTAMP AT TIME ZONE 'UTC') - interval '1 hour' WHERE id="+str(old['id']),'-d','gpustack'],check=True)
  second=require(a.post(route,headers=bearer(key),json={'worker_id':rec['worker_id'],'session_id':str(uuid.uuid4()),'previous_session_id':first['session_id'],'fence_receipt':'b5-isolated-synthetic'}),200)
  new=native('/v2/workers',second['registration_token'],200,payload)
  assert new['id']==old['id'] and new['token']!=old['token']
  native('/v2/workers',second['registration_token'],403,payload)
  native('/v2/worker-heartbeat',old['token'],401)
  native('/v2/worker-heartbeat',new['token'],204)
  headers=BaseClientInfo(uuid.UUID(new['worker_uuid']),cidrs=['127.0.0.1/32']).to_headers()
  headers.update(bearer(new['token']))
  for i in range(2):
   async with connect('wss://127.0.0.2:18444/connect',ssl=cert,proxy=None,additional_headers=headers,open_timeout=6) as ws:
    await asyncio.wait_for(await ws.ping(),timeout=5)
 return True
if __name__=='__main__':
 assert {p.name for p in Path('/sys/class/net').iterdir()}=={'lo'} and os.environ.get('GPUSTACK_BOOTSTRAP_PASSWORD','').startswith('LabOnly-')
 print(json.dumps({'listener_policy':status()}),flush=True)
 print(json.dumps({'native_registration_handoff_ws_reconnect':asyncio.run(register())}),flush=True)
