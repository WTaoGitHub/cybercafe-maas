"""Model-specific admission, receipts and recovery using disposable PostgreSQL databases."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from fastapi.testclient import TestClient
import httpx
from psycopg.conninfo import conninfo_to_dict
import pytest

from maas_platform.api import create_app
from maas_platform.auth import AuthConnector
from maas_platform.config import Settings
from maas_platform.db import Database
from maas_platform.errors import ServiceError
from maas_platform.task_submission import SubmissionControl, main
from maas_platform.worker import Worker
from test_documents import pdf
from test_inline_tasks import data_url
from test_integration import env, headers
from test_model_onboarding_integration import DOCUMENT, IMAGE, unified, submit_image, sync_ocr


def upstream_auth(settings):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={'data': []}))
    return AuthConnector(settings, httpx.Client(transport=transport))


def upload(client):
    response = client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'application/pdf'}, content=pdf(2))
    assert response.status_code == 201
    return response.json()['id']


def document(client, artifact, key, status=202, model=DOCUMENT):
    response = client.post('/maas/v1/tasks', headers=headers(idem=key), json={
        'model': model, 'input': {'document': {'artifact_id': artifact}},
    })
    assert response.status_code == status, response.json()
    return response.json()


def history(client, ident):
    path = '/maas/v1/tasks/' + ident
    result = client.get(path, headers=headers()).json()
    assert result['status'] == 'SUCCEEDED' and result['attempts'] == 1
    artifact = '/maas/v1/artifacts/' + result['result_artifact_id']
    response = client.get(artifact, headers=headers())
    assert response.status_code == 200 and response.json()['outputs']['page_count'] == 2
    receipt = client.get(path+'/usage', headers=headers()).json()
    assert result['usage'] == receipt
    assert receipt['successful_pages'] == 2 and response.json()['metering']['id'] == receipt['id']
    for private in (path, artifact, '/maas/v1/usages/'+receipt['id']):
        assert client.get(private, headers=headers('b')).status_code == 404
    return hashlib.sha256(response.content).hexdigest(), receipt


def test_freeze_by_alias_keeps_receipts_and_other_models_open(unified, monkeypatch, capsys):
    client, service, settings, calls, _ = unified
    monkeypatch.setattr(Settings, 'from_env', lambda: settings)
    artifact = upload(client)
    first = document(client, artifact, 'page')['id']
    main(['freeze', '--model', 'Unlimited-OCR-2'])
    assert json.loads(capsys.readouterr().out) == {'model': DOCUMENT, 'submissions': 'frozen'}
    main(['freeze', '--model', DOCUMENT])
    assert document(client, artifact, 'page', 200, 'Unlimited-OCR-2')['id'] == first
    assert document(client, upload(client), 'page', 409)['error']['code'] == 'IDEMPOTENCY_CONFLICT'
    assert document(client, artifact, 'new', 503)['error']['code'] == 'MODEL_SUBMISSIONS_CLOSED'
    for action in ('check-drained', 'unfreeze'):
        with pytest.raises(SystemExit) as exc:
            main([action, '--model', DOCUMENT])
        assert exc.value.code == 1 and capsys.readouterr().err.strip() == 'MODEL_NOT_DRAINED'
    assert Worker(service).run_once()
    proof = history(client, first)
    submit_image(client, idem='page', key='b')
    submit_image(client, idem='other-model')
    main(['check-drained', '--model', DOCUMENT])
    main(['unfreeze', '--model', 'Unlimited-OCR-2'])
    assert document(client, artifact, 'new', model='Unlimited-OCR-2')['id'] != first
    assert history(client, first) == proof and len(calls) == 1


def test_image_freeze_is_shared_by_projects_and_shortcut_but_not_sync(unified):
    client, service, settings, *_ = unified
    image = SubmissionControl(settings, 'PP-OCRv4')
    image.freeze()
    for key in ('a', 'b'):
        response = client.post('/maas/v1/ocr', headers=headers(key, 'shortcut'), json={
            'model': IMAGE, 'image_base64': data_url(),
        })
        assert response.status_code == 503 and response.json()['error']['code'] == 'MODEL_SUBMISSIONS_CLOSED'
    assert sync_ocr(client).status_code == 200
    document(client, upload(client), 'new-page')
    other = SubmissionControl(settings, DOCUMENT)
    other.freeze()
    SubmissionControl(settings, IMAGE).unfreeze()
    assert submit_image(client)
    assert document(client, upload(client), 'still-closed', 503)['error']['code'] == 'MODEL_SUBMISSIONS_CLOSED'


def test_terminal_task_with_unknown_execution_still_blocks_reopening(unified):
    client, service, settings, *_ = unified
    ident = document(client, upload(client), 'uncertain')['id']
    original = service.claim()
    service.begin_backend(original)
    service.finish(original, error=ServiceError('TRANSPORT_TIMEOUT', 'Uncertain execution'))
    control = SubmissionControl(settings, DOCUMENT)
    control.freeze()
    with pytest.raises(ServiceError) as unknown:
        control.unfreeze()
    assert unknown.value.code == 'MODEL_NOT_DRAINED'
    service.complete_backend(original)
    control.check_drained()
    control.unfreeze()
    assert client.get('/maas/v1/tasks/'+ident+'/usage', headers=headers()).status_code == 404


def test_backup_restores_receipt_idempotency_and_freeze(unified, tmp_path):
    old, service, original, *_ = unified
    uri = os.environ.get('MAAS_RESTORE_TEST_DATABASE_URL')
    bin_dir = os.environ.get('MAAS_TEST_PG_BIN')
    if not uri or not bin_dir:
        pytest.skip('Requires an empty disposable restore database and PostgreSQL tools')
    dbname = conninfo_to_dict(uri)['dbname']
    assert dbname.endswith('_test') and dbname != conninfo_to_dict(original.database_url)['dbname']
    art = upload(old)
    ident = document(old, art, 'snapshot-page')['id']
    assert Worker(service).run_once()
    expected = history(old, ident)
    SubmissionControl(original, DOCUMENT).freeze()
    with Database(uri).transaction() as c:
        assert not c.execute("SELECT to_regclass('public.tasks') AS tasks").fetchone()['tasks']
    dump = tmp_path/'database.dump'
    subprocess.run([str(Path(bin_dir)/'pg_dump'), '-Fc', '-f', str(dump), original.database_url], check=True, timeout=30)
    subprocess.run([str(Path(bin_dir)/'pg_restore'), '--exit-on-error', '-d', uri, str(dump)], check=True, timeout=30)
    new_artifacts = tmp_path/'restored-artifacts'
    shutil.copytree(original.artifact_root, new_artifacts)
    restored = replace(original, database_url=uri, artifact_root=new_artifacts)
    with TestClient(create_app(restored, upstream_auth(restored))) as proof:
        assert history(proof, ident) == expected
        assert document(proof, art, 'snapshot-page', 200)['id'] == ident
        assert document(proof, art, 'new-key', 503)['error']['code'] == 'MODEL_SUBMISSIONS_CLOSED'


def test_upgrade_and_first_release_rollback_preserve_local_tasks(monkeypatch, request):
    from maas_platform import db

    # Load the real 027 schema before the shared app fixture starts and migrates.
    rollback_schema = [p for p in db.migration_files() if p.name < '028']
    with monkeypatch.context() as old:
        old.setattr(db, 'migration_files', lambda: rollback_schema)
        client, service, settings, *_ = request.getfixturevalue('unified')
        artifact = upload(client)
        ident = document(client, artifact, 'current')['id']
        assert Worker(service).run_once()
        proof = history(client, ident)
        SubmissionControl(settings, DOCUMENT).freeze()
        with service.db.transaction() as c:
            c.execute("INSERT INTO task_external_keys(project,key_hash,task_id) VALUES('a',%s,'archived')",
                      (hashlib.sha256(b'legacy').hexdigest(),))

    service.db.migrate()
    service.db.migrate()
    with service.db.transaction() as c:
        assert c.execute("SELECT to_regclass('public.task_external_keys') AS old").fetchone()['old'] is None
        assert c.execute("SELECT 1 FROM maas_migrations WHERE name='029_retire_task_external_keys.sql'").fetchone()
    assert history(client, ident) == proof
    assert document(client, artifact, 'current', 200)['id'] == ident
    assert document(client, artifact, 'legacy', 503)['error']['code'] == 'MODEL_SUBMISSIONS_CLOSED'

    # The first release has the same application code but lacks 029. Its startup must
    # neither recreate the retired table nor require it to process a new submission.
    monkeypatch.setattr(db, 'migration_files', lambda: rollback_schema)
    with TestClient(create_app(settings, upstream_auth(settings))) as rollback:
        assert history(rollback, ident) == proof
        assert document(rollback, artifact, 'current', 200)['id'] == ident
        SubmissionControl(settings, 'Unlimited-OCR-2').unfreeze()
        new_id = document(rollback, artifact, 'legacy')['id']
        assert new_id != ident and document(rollback, artifact, 'legacy', 200)['id'] == new_id
        assert document(rollback, upload(rollback), 'legacy', 409)['error']['code'] == 'IDEMPOTENCY_CONFLICT'
    with service.db.transaction() as c:
        assert c.execute("SELECT to_regclass('public.task_external_keys') AS old").fetchone()['old'] is None
