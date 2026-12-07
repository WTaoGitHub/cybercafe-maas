"""Serve synthetic upstream usage for a disposable GPUStack/Higress model route.

Run with Python 3.9+ using only the standard library:
    python -B tests/maas/fixtures/mock_logical_prompt_usage.py --port 29441

Use a disposable GPUStack/Higress instance and register this listener as a
local OpenAI-compatible backend. When using a private Docker bridge, pass
--host 0.0.0.0 inside the mock container without publishing a host port.
Send non-streaming Chat Completions through the GPUStack logical model route.
Use logical-present or legacy-missing as the first message's text.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json


class Handler(BaseHTTPRequestHandler):
    def reply(self, data, status=200):
        encoded = json.dumps(data, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        if self.path in ('/health', '/healthz'):
            self.reply({'status': 'ok'})
        elif self.path == '/v1/models':
            self.reply({'object': 'list', 'data': [{'id': 'mock-unlimited-ocr-2', 'object': 'model'}]})
        else:
            self.reply({'error': 'unhandled'}, 404)

    def do_POST(self):
        if self.path != '/v1/chat/completions':
            self.reply({'error': 'unhandled'}, 404)
            return
        if self.headers.get('Transfer-Encoding', '').lower() == 'chunked':
            body = bytearray()
            while size := int(self.rfile.readline().split(b';', 1)[0].strip(), 16):
                if len(body) + size > 65536:
                    self.reply({'error': 'synthetic request larger than 64 KiB'}, 413)
                    return
                body.extend(self.rfile.read(size))
                assert self.rfile.read(2) == b'\r\n'
            assert self.rfile.readline() == b'\r\n'
        else:
            body = self.rfile.read(int(self.headers['Content-Length']))
        request = json.loads(body)
        case = request['messages'][0]['content']
        if case not in ('logical-present', 'legacy-missing'):
            self.reply({'error': 'unknown synthetic case'}, 422)
            return
        usage = {'prompt_tokens': 8765, 'completion_tokens': 23, 'total_tokens': 8788}
        if case == 'logical-present':
            usage['logical_prompt_tokens'] = 2731
        self.reply({
            'id': 'chatcmpl-uocr-logical-' + case, 'object': 'chat.completion', 'created': 1700000000,
            'model': request['model'],
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': case}, 'finish_reason': 'stop'}],
            'usage': usage,
        })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=29441)
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
