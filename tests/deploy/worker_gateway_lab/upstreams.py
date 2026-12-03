"""Known test-only HTTP and TLS upstreams for the isolated gateway acceptance."""
import json
import os
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if {p.name for p in Path('/sys/class/net').iterdir()} != {'lo'} or not os.environ.get(
    'GPUSTACK_BOOTSTRAP_PASSWORD', ''
).startswith('LabOnly-'):
    raise SystemExit('Use a network-isolated container with a synthetic administrator')

root = '/run/e9-b5'


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = {'backend': self.server.server_port, 'path': self.path}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_POST(self):
        self.send_response(401 if self.server.server_port == 18830 else 202)
        self.end_headers()

    def log_message(self, *args):
        pass


for port in (18830, 18840, 18841, 18500):
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    if port in (18840, 18841):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(root + '/tls/tls.crt', root + '/tls/tls.key')
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
threading.Event().wait()
