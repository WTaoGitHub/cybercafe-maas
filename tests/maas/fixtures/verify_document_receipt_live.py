"""Verify real GPUStack document receipts on a disposable loopback MaaS and database.

Prepare scale-01-150.pdf, scale-04-150.pdf and scale-10-150.pdf with
make_document_token_probe.py. Use a private, authorized GPUStack logical route
reachable over a loopback forward and supply its key in a private file. Use an
empty loopback PostgreSQL database ending in _test. Run unified and legacy modes
against their respective pinned routes. No request is automatically replayed.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from maas_platform import document_ocr
from maas_platform.api import create_app
from maas_platform.config import Settings, private_text
from maas_platform.worker import Worker

MODEL = 'document.unlimited-ocr-2'
CASES = {'unified': [('single-page', 1), ('four-pages', 4), ('ten-pages', 10), ('truncated', 1)],
         'legacy': [('legacy-four-pages', 4)]}
PAGE_MARKER = re.compile(r'\bRECORD\s+ALPHA\b', re.I)


def digest(value):
    return sha256(value).hexdigest()


def private_json(path, value):
    with path.open('x', encoding='utf-8') as file:
        json.dump(value, file, ensure_ascii=False)


def settings_for(args):
    database = urlsplit(os.environ['MAAS_TEST_DATABASE_URL'])
    gateway = urlsplit(os.environ['GPUSTACK_BASE_URL'])
    if (database.scheme not in {'postgresql', 'postgres'} or database.hostname != '127.0.0.1'
            or not database.port or not re.fullmatch(r'/[a-z0-9_]+_test', database.path)
            or database.query or database.fragment):
        raise ValueError('A disposable loopback PostgreSQL database is required')
    if (gateway.scheme != 'http' or gateway.hostname != '127.0.0.1' or not gateway.port
            or gateway.path not in {'', '/'} or any((gateway.username, gateway.password, gateway.query, gateway.fragment))):
        raise ValueError('An authorized GPUStack loopback forward is required')
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', args.image_digest):
        raise ValueError('An immutable OCI image digest is required')
    if args.mode == 'legacy' and args.image_digest != document_ocr.RUNTIME_DIGEST:
        raise ValueError('Legacy route must pin the approved native digest')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,51}', args.project):
        raise ValueError('Use a new task-specific project prefix')
    if not 1 <= args.port <= 65_535:
        raise ValueError('Specify a free loopback API port between 1 and 65535')

    args.output.mkdir(mode=0o700)
    catalog = json.loads((ROOT / 'deploy/maas/catalog.document.example.json').read_text())
    catalog[MODEL].update(upstream_model=args.route, runtime_image_digest=args.image_digest,
                          revision=f'{args.project}-{args.mode}')
    private_json(args.output / 'catalog.json', catalog)
    private_json(args.output / 'bindings.json', {'credentials': [
        {'id': args.project + '-' + args.mode, 'project': args.project, 'models': [MODEL],
         'secret_file': str(args.key_file.resolve())},
    ]})
    (args.output / 'pepper').write_text(secrets.token_hex(32))
    return Settings(os.environ['MAAS_TEST_DATABASE_URL'], args.output / 'artifacts',
                    os.environ['GPUSTACK_BASE_URL'].rstrip('/'), args.output / 'bindings.json',
                    args.output / 'catalog.json', args.output / 'pepper', max_running=1, min_free_bytes=0)


@contextmanager
def local_api(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, access_log=False))
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', port))
        listener.listen()
        thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]})
        thread.start()
        try:
            until = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < until:
                time.sleep(.05)
            if not server.started:
                raise RuntimeError('Isolated MaaS API did not start')
            print(json.dumps({'local_api_pid': os.getpid(), 'local_api_port': port}), flush=True)
            yield f'http://127.0.0.1:{port}'
        finally:
            server.should_exit = True
            thread.join()


def checked_json(response, status):
    assert response.status_code == status, f'expected HTTP {status}, got {response.status_code}'
    return response.json()


def require_empty_database(service):
    with service.db.transaction() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        result = connection.execute('''SELECT current_database() AS name, EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
              AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')) AS occupied''').fetchone()
    expected = urlsplit(service.settings.database_url).path[1:]
    if result['name'] != expected or result['occupied']:
        raise ValueError('The test requires a newly created empty database for this phase')


def run_observed(worker, task_id, args, pages, observation, truncated):
    prepare = document_ocr.DocumentOCRAdapter._prepare
    infer = document_ocr.DocumentOCRAdapter._infer

    def prepare_request(adapter, context):
        data, details = prepare(adapter, context)
        assert context.task['id'] == task_id
        if truncated:
            request = json.loads(data)
            request['max_tokens'] = 1
            data = json.dumps(request).encode()
        return data, details

    async def infer_once(adapter, context, key, body, remaining, client=None):
        if client is None:  # The connector opens its normal HTTP client before the actual send.
            return await infer(adapter, context, key, body, remaining)
        assert context.task['id'] == task_id and not observation
        request = json.loads(body)
        assert request['model'] == args.route and request['stream'] is False
        assert request['max_tokens'] == (1 if truncated else 20_000 * pages)
        observation.update(request_sha256=digest(body), max_tokens=request['max_tokens'], client_posts=1)
        raw = await infer(adapter, context, key, body, remaining, client)
        response = json.loads(raw)
        choice, = response['choices']
        usage = response.get('usage') or {}
        content = choice['message'].get('content')
        observation.update(response_sha256=digest(raw), upstream_http_status=200,
                           output_sha256=digest(content.encode()) if isinstance(content, str) else None,
                           finish_reason=choice['finish_reason'],
                           windows=(response.get('metadata') or {}).get('doc_split_batches', 1),
                           unified_usage_present='document_tokens' in usage,
                           document_tokens=usage.get('document_tokens'),
                           ordinary_usage={key: usage.get(key) for key in
                                           ('prompt_tokens', 'completion_tokens', 'total_tokens')})
        return raw

    adapter = document_ocr.DocumentOCRAdapter
    with patch.object(adapter, '_prepare', prepare_request), patch.object(adapter, '_infer', infer_once):
        assert worker.run_once()


def ledger(service, task_id):
    with service.db.transaction() as connection:
        return connection.execute('''SELECT
            (SELECT count(*) FROM task_attempts WHERE task_id = %(id)s) AS attempts,
            (SELECT count(*) FROM backend_activity WHERE task_id = %(id)s) AS dispatches,
            (SELECT count(*) FROM task_usage_events WHERE task_id = %(id)s) AS success_events,
            (SELECT count(*) FROM ocr_usage_records WHERE source_id = %(id)s) AS receipts,
            (SELECT receipt FROM ocr_usage_records WHERE source_id = %(id)s) AS stored_receipt''',
            {'id': task_id}).fetchone()


def run_case(client, service, args, row):
    name, pages = row['case'], row['pages']
    pdf = (args.inputs / f'scale-{pages:02}-150.pdf').read_bytes()
    row['pdf_sha256'] = digest(pdf)
    uploaded = checked_json(client.post('/maas/v1/artifacts', content=pdf,
                                       headers={'Content-Type': 'application/pdf'}), 201)
    payload = {'model': MODEL, 'input': {'document': {'artifact_id': uploaded['id']}},
               'parameters': {'dpi': 150}, 'max_attempts': 1}
    idem = {'Idempotency-Key': f'{args.project}-{name}'}
    submitted = client.post('/maas/v1/tasks', json=payload, headers=idem)
    task_id = checked_json(submitted, 202)['id']
    row['task_sha256'] = digest(task_id.encode())
    task_path = submitted.headers['Location']
    truncated = name == 'truncated'
    upstream = row['upstream']
    run_observed(Worker(service), task_id, args, pages, upstream, truncated)
    task = checked_json(client.get(task_path), 200)
    row['task_status'] = task['status']
    row['task_error'] = (task.get('error') or {}).get('code')
    row['execution_state'] = task['execution_state']
    counts = ledger(service, task_id)
    stored_receipt = counts.pop('stored_receipt')
    row['ledger'] = counts
    assert task['attempts'] == counts['attempts'] == counts['dispatches'] == upstream['client_posts'] == 1
    assert task['execution_state'] == 'COMPLETED'
    if truncated:
        assert upstream['finish_reason'] == 'length' and not upstream['unified_usage_present']
        assert task['status'] == 'FAILED' and row['task_error'] == 'OUTPUT_INVALID'
        assert task['result'] is task['usage'] is task['result_artifact_id'] is stored_receipt is None
        assert counts['receipts'] == counts['success_events'] == 0
        error = checked_json(client.get(task_path + '/usage'), 404)
        assert error['error']['code'] == 'USAGE_NOT_AVAILABLE'
        return

    assert upstream['finish_reason'] == 'stop' and task['status'] == 'SUCCEEDED'
    assert checked_json(client.get(task_path, params={'usage_type': 'pages'}), 200)['usage'] == {'successful_pages': pages}
    assert task['result']['page_count'] == pages
    assert task['result']['window_count'] == upstream['windows'] == (pages + 2) // 3
    assert task['result']['provenance']['runtime_image_digest'] == args.image_digest
    assert digest(task['result']['raw_output'].encode()) == upstream['output_sha256']
    assert [page['number'] for page in task['result']['pages']] == list(range(1, pages + 1))
    assert all(PAGE_MARKER.search(page['markdown']) for page in task['result']['pages'])
    assert counts['receipts'] == counts['success_events'] == 1
    artifact = checked_json(client.get('/maas/v1/artifacts/' + task['result_artifact_id']), 200)
    receipt = checked_json(client.get(task_path + '/usage'), 200)
    receipt_path = '/maas/v1/usages/' + receipt['id']
    assert receipt['source_id'] == task_id and receipt['successful_pages'] == pages
    assert artifact['outputs'] == task['result']
    assert task['usage'] == receipt == stored_receipt == artifact['metering'] == checked_json(client.get(receipt_path), 200)
    assert receipt == checked_json(client.get(task_path + '/usage'), 200)
    assert checked_json(client.post('/maas/v1/tasks', json=payload, headers=idem), 200)['id'] == task_id
    row['receipt_tokens'] = receipt['tokens']
    params = {'usage_type': 'tokens'}
    if args.mode == 'legacy':
        assert not upstream['unified_usage_present']
        assert receipt['tokens'] == {'input_tokens': None, 'output_tokens': None, 'status': 'unavailable',
                                     'source': None, 'reason': 'UPSTREAM_USAGE_ABSENT'}
        assert checked_json(client.get(task_path, params=params), 422)['error']['code'] == 'USAGE_TYPE_UNSUPPORTED'
    else:
        pair = upstream['document_tokens']
        assert upstream['unified_usage_present'] and set(pair) == {'input_tokens', 'output_tokens'}
        assert pair['input_tokens'] == 5 + 904 * pages  # Independent reference for these fixed pages.
        assert pair['output_tokens'] == upstream['ordinary_usage']['completion_tokens']
        assert receipt['tokens'] == {**pair, 'status': 'available', 'source': 'upstream_reported', 'reason': None}
        assert checked_json(client.get(task_path, params=params), 200)['usage'] == pair
    row['same_receipt_in_api_artifact_and_database'] = True
    row['idempotent_submission'] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--key-file', type=Path, required=True)
    parser.add_argument('--route', required=True)
    parser.add_argument('--image-digest', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--mode', choices=CASES, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    settings = settings_for(args)
    key = private_text(args.key_file)
    # Approve only this verified image in the disposable process, preserving actual provenance.
    with patch.object(document_ocr, 'RUNTIME_DIGEST', args.image_digest):
        catalog = settings.catalog()
        app = create_app(settings)
        service = app.state.service
        require_empty_database(service)
        identity = service.auth.authenticate(key)
        service.auth.authorize(identity, MODEL, catalog[MODEL])
        with local_api(app, args.port) as url, httpx.Client(base_url=url, timeout=30, trust_env=False,
                headers={'Authorization': 'Bearer ' + key}) as client, (args.output / 'summary.jsonl').open('x') as summary:
            for name, pages in CASES[args.mode]:
                row = {'case': name, 'pages': pages, 'image_digest': args.image_digest, 'upstream': {}, 'passed': False}
                try:
                    run_case(client, service, args, row)
                    row['passed'] = True
                finally:
                    line = json.dumps(row, sort_keys=True)
                    summary.write(line + '\n')
                    summary.flush()
                    print(line, flush=True)


if __name__ == '__main__':
    main()
