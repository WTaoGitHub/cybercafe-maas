"""CPU-only disposable backend for gateway tracing; no real model/token usage."""
import argparse, collections, json, socket, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
p=argparse.ArgumentParser();p.add_argument('--port',type=int,required=True);p.add_argument('--model',default='probe')
p.add_argument('--identify',action='store_true',help='Include the serving instance in synthetic completions')
p.add_argument('--ocr',action='store_true',help='Return a synthetic OCR result for MaaS contract tests')
a=p.parse_args()
content=f'{socket.gethostname()}:{a.port}' if a.identify else 'P0 synthetic fixture'
if a.ocr:
 content=json.dumps(dict(text='synthetic OCR',lines=[],elapsed_ms=0,node=content))
counts=collections.Counter();lock=threading.Lock()
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def send(self,status,value,content_type='application/json'):
  data=value if isinstance(value,bytes) else json.dumps(value).encode()
  self.send_response(status);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_GET(self):
  if self.path=='/health':return self.send(200,{'ok':True,'version':'p0-fixture-r1'})
  if self.path=='/probe/stats':
   with lock:data=dict(counts)
   return self.send(200,{'instance':socket.gethostname(),'counts':data})
  return self.send(404,{'error':'not_found'})
 def read_body(self):
  encoding=self.headers.get('Transfer-Encoding','').lower()
  if not encoding:
   n=int(self.headers.get('Content-Length','0'))
   if n<0:raise ValueError()
   if n>1048576:raise OverflowError()
   return self.rfile.read(n)
  if encoding!='chunked' or 'Content-Length' in self.headers:raise ValueError()
  data=bytearray()
  while True:
   line=self.rfile.readline(128)
   if not line.endswith(b'\r\n'):raise ValueError()
   size=line[:-2].split(b';',1)[0]
   if not size or any(c not in b'0123456789abcdefABCDEF' for c in size):raise ValueError()
   n=int(size,16)
   if len(data)+n>1048576:raise OverflowError()
   data.extend(self.rfile.read(n))
   if self.rfile.read(2)!=b'\r\n':raise ValueError()
   if not n:return data
 def do_POST(self):
  try:body=json.loads(self.read_body() or b'{}')
  except OverflowError:return self.send(413,{'error':'too_large'})
  except (ValueError,RecursionError):return self.send(400,{'error':'bad_json'})
  if not isinstance(body,dict):return self.send(400,{'error':'invalid_body'})
  delay=body.get('probe_delay_ms',0) if a.identify else 0
  if type(delay) is not int or not 0<=delay<=30000:return self.send(400,{'error':'invalid_delay'})
  case=self.headers.get('x-maas-probe-case') or body.get('probe_case','unmarked')
  if not isinstance(case,str) or len(case)>100:return self.send(400,{'error':'invalid_case'})
  with lock:counts[case]+=1;count=counts[case]
  if delay:time.sleep(delay/1000)
  if body.get('probe_fail')=='always_503':return self.send(503,{'error':{'message':'Injected P0 failure','type':'server_error','code':'probe_503'}})
  if self.path=='/native/echo':return self.send(200,{'native':True,'path':self.path,'payload':body,'instance':socket.gethostname(),'invocation':count})
  if self.path!='/v1/chat/completions':return self.send(404,{'error':'not_found'})
  value={'id':'p0-fixture','object':'chat.completion','created':int(time.time()),'model':body.get('model',a.model),'choices':[{'index':0,'message':{'role':'assistant','content':content},'finish_reason':'stop'}]}
  if not body.get('probe_no_usage'):
   units=int(a.identify)
   value['usage']={'prompt_tokens':units,'completion_tokens':units,'total_tokens':2*units}
  if body.get('stream'):
   event={'id':'p0-fixture','object':'chat.completion.chunk','created':int(time.time()),'model':value['model'],'choices':[{'index':0,'delta':{'role':'assistant','content':content},'finish_reason':'stop'}]}
   if 'usage' in value:event['usage']=value['usage']
   wire=('data: '+json.dumps(event)+'\n\ndata: [DONE]\n\n').encode()
   return self.send(200,wire,'text/event-stream')
  return self.send(200,value)
ThreadingHTTPServer(('0.0.0.0',a.port),Handler).serve_forever()
