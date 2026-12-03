"""Submit one prepared JSON document to the authorized GPUStack model gateway.

Run on Unix: GPUSTACK_BASE_URL and GPUSTACK_API_KEY must be present in the
environment. Pass request.json and a new private output directory. Monitor
state.json while running. response.bin contains the completed HTTP body;
response.part, if present, contains only a partial response. No retries.
"""

import argparse
import hashlib
import http.client
import json
import math
import os
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


def utc():
    return datetime.now(timezone.utc).isoformat()


def submit(request, directory, base_url, token, timeout):
    url = urlsplit(base_url)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.query or url.fragment or not token or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError('Invalid gateway settings')
    endpoint = url.path.rstrip('/') + '/v1/chat/completions'
    connect = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
    conn = connect(url.hostname, url.port, timeout=timeout)
    chunk_size = 1024 * 1024
    with request.open('rb') as source:
        size = os.fstat(source.fileno()).st_size
        if not size:
            raise ValueError('Empty request')
        # An existing directory records a prior attempt, including an interrupted one.
        directory.mkdir(mode=0o700)
        state = {'pid': os.getpid(), 'phase': 'connecting', 'request_bytes': size,
                 'body_bytes_sent': 0, 'response_bytes': 0, 'client_posts': 0,
                 'timeout_seconds': timeout, 'start_utc': utc()}
        started = time.monotonic()

        def save(phase):
            state['phase'] = phase
            state['elapsed_seconds'] = round(time.monotonic() - started, 3)
            pending = directory / 'state.pending'
            pending.write_text(json.dumps(state, indent=2) + '\n', encoding='utf-8')
            pending.replace(directory / 'state.json')

        def expire(*_):
            raise TimeoutError('Probe deadline reached')

        save('connecting')
        old_handler = signal.signal(signal.SIGALRM, expire)
        signal.setitimer(signal.ITIMER_REAL, timeout)
        try:
            conn.connect()
            conn.auto_open = False
            conn.putrequest('POST', endpoint, skip_accept_encoding=True)
            conn.putheader('Authorization', 'Bearer ' + token)
            conn.putheader('Content-Type', 'application/json')
            conn.putheader('Accept-Encoding', 'identity')
            conn.putheader('Content-Length', str(size))
            conn.putheader('Connection', 'close')
            state['client_posts'] = 1
            save('sending')
            conn.endheaders()
            digest = hashlib.sha256()
            try:
                while chunk := source.read(chunk_size):
                    conn.send(chunk)
                    state['body_bytes_sent'] += len(chunk)
                    digest.update(chunk)
                    if state['body_bytes_sent'] % (16 * chunk_size) == 0:
                        save('sending')
            except (BrokenPipeError, ConnectionResetError):
                # A proxy can answer 413 and close before the final upload chunk.
                state['body_send_interrupted'] = True
            state['send_elapsed_seconds'] = round(time.monotonic() - started, 3)
            if state['body_bytes_sent'] == size:
                state['request_sha256'] = digest.hexdigest()
            save('awaiting_headers')
            with conn.getresponse() as response:
                state['http_status'] = response.status
                state['response_content_type'] = response.getheader('Content-Type')
                state['response_server'] = response.getheader('Server')
                state['headers_elapsed_seconds'] = round(time.monotonic() - started, 3)
                digest = hashlib.sha256()
                partial = directory / 'response.part'
                save('receiving')
                with partial.open('xb') as out:
                    while chunk := response.read(chunk_size):
                        out.write(chunk)
                        digest.update(chunk)
                        state['response_bytes'] += len(chunk)
                if response.length not in (None, 0):
                    raise http.client.IncompleteRead(b'')
                partial.replace(directory / 'response.bin')
                state['response_sha256'] = digest.hexdigest()
            state['end_utc'] = utc()
            save('finished')
            return 0 if 200 <= state['http_status'] < 300 else 2
        except (OSError, http.client.HTTPException) as exc:
            state.update(error_type=type(exc).__name__, failed_phase=state['phase'], end_utc=utc())
            save('interrupted')
            return 3
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old_handler)
            conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('request', type=Path)
    parser.add_argument('new_output_directory', type=Path)
    parser.add_argument('--timeout-seconds', type=float, default=10800)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        code = submit(args.request, args.new_output_directory, os.environ['GPUSTACK_BASE_URL'],
                      os.environ['GPUSTACK_API_KEY'], args.timeout_seconds)
    except (KeyError, ValueError, OSError):
        parser.exit(1, 'Check the gateway environment, request file and new output directory.\n')
    raise SystemExit(code)
