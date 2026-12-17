"""Exercise generic async models without installing the optional PDF adapter."""
import importlib.util

import pytest

from maas_platform.errors import ServiceError
from maas_platform.task_submission import SubmissionControl, main
from test_integration import env, submit


def test_legacy_transfer_commands_are_unavailable():
    assert importlib.util.find_spec('maas_platform.task_cutover') is None
    for args in (['export'], ['activate'], ['identify'], ['unfreeze', '--manifest', 'old.json']):
        with pytest.raises(SystemExit) as exc:
            main([*args, '--model', 'mock.echo'])
        assert exc.value.code == 2


@pytest.mark.parametrize('state', ['QUEUED', 'RETRY_WAIT', 'RUNNING', 'CANCEL_REQUESTED'])
def test_non_ocr_pending_tasks_block_reopening(env, state):
    client, service, settings, *_ = env
    control = SubmissionControl(settings, 'mock.echo')
    with pytest.raises(ServiceError) as exc:
        control.check_drained()
    assert exc.value.code == 'MODEL_NOT_FROZEN'
    ident = submit(client).json()['id']
    with service.db.transaction() as c:
        c.execute('UPDATE tasks SET state=%s WHERE id=%s', (state, ident))
    control.freeze()
    with pytest.raises(ServiceError) as exc:
        control.unfreeze()
    assert exc.value.code == 'MODEL_NOT_DRAINED'
    assert submit(client).json()['id'] == ident
    assert submit(client, input={'text': 'other'}).status_code == 409
    assert submit(client, 'new').status_code == 503


@pytest.mark.parametrize('state', ['DISPATCHING', 'UNKNOWN'])
def test_unfreeze_rechecks_activity_after_successful_check(env, state):
    client, service, settings, *_ = env
    control = SubmissionControl(settings, 'mock.echo')
    control.freeze()
    control.check_drained()
    with service.db.transaction() as c:
        c.execute("""INSERT INTO sync_activity(token,project,model,state,deadline)
                     VALUES('other','a','other.model','UNKNOWN',now()),('probe','b','mock.echo',%s,now())""",
                  (state,))
    with pytest.raises(ServiceError) as exc:
        control.unfreeze()
    assert exc.value.code == 'MODEL_NOT_DRAINED'
    assert submit(client).status_code == 503
    with service.db.transaction() as c:
        c.execute("UPDATE sync_activity SET state='COMPLETED' WHERE token='probe'")
    control.unfreeze()
    assert submit(client).status_code == 202


def test_invalid_target_does_not_create_freeze(env):
    _, service, settings, *_ = env
    with pytest.raises(ServiceError) as exc:
        SubmissionControl(settings, 'mistyped').freeze()
    assert exc.value.code == 'MODEL_NOT_FOUND'
    with service.db.transaction() as c:
        assert not c.execute('SELECT 1 FROM task_submission_freezes').fetchone()


def test_first_release_ignores_but_preserves_reserved_keys(monkeypatch, request):
    """The rollback release must work against the pre-retirement schema."""
    import hashlib
    from maas_platform import db

    schema = [p for p in db.migration_files() if p.name < '028']
    monkeypatch.setattr(db, 'migration_files', lambda: schema)
    client, service, settings, *_ = request.getfixturevalue('env')
    key = 'old-store'
    digest = hashlib.sha256(key.encode()).hexdigest()
    with service.db.transaction() as c:
        c.execute("INSERT INTO task_external_keys(project,key_hash,task_id) VALUES('a',%s,'archived')", (digest,))
    control = SubmissionControl(settings, 'mock.echo')
    control.freeze()
    assert submit(client, key).status_code == 503
    control.unfreeze()
    first = submit(client, key)
    assert first.status_code == 202
    assert submit(client, key).json()['id'] == first.json()['id']
    assert submit(client, key, input={'text': 'changed'}).status_code == 409
    with service.db.transaction() as c:
        assert c.execute('SELECT * FROM task_external_keys').fetchall() == [
            {'project': 'a', 'key_hash': digest, 'task_id': 'archived'}]


def test_fresh_database_has_only_local_task_keys(env):
    client, service, *_ = env
    service.db.migrate()
    with service.db.transaction() as c:
        assert c.execute("SELECT to_regclass('public.task_external_keys') AS old").fetchone()['old'] is None
        assert not c.execute('SELECT 1 FROM task_submission_freezes').fetchone()
    first = submit(client)
    assert first.status_code == 202 and submit(client).json()['id'] == first.json()['id']
