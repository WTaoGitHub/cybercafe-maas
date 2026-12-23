"""Upgrade, rollback and dedicated-project audit for the optional sync links."""
import pytest
import psycopg

from scripts.maas.runtime.endurance_24h_audit import cleanup, reconcile
from test_integration import env


PROJECT = 'test_agent_endurance_e16audit'


def activity(c, token, project=PROJECT):
    c.execute("""INSERT INTO sync_activity(token,project,model,state,outcome,deadline)
                 VALUES (%s,%s,'ocr.default','COMPLETED','SUCCEEDED',now())""", (token, project))


def link(c, token, project=PROJECT):
    c.execute("""INSERT INTO usage_request_links(project,source_id,request_id_digest)
                 VALUES (%s,%s,%s)""", (project, token, bytes(32)))


def test_upgrade_and_rollback_audit(env):
    _, service, *_ = env
    db = service.db
    with db.transaction() as c:
        c.execute('DROP TABLE usage_request_links')
        c.execute('ALTER TABLE sync_activity DROP COLUMN usage_exempt_reason')
        c.execute("DELETE FROM maas_migrations WHERE name='030_usage_request_links.sql'")
        activity(c, 'old')
    assert 'usage_links' not in cleanup(db, service.store, PROJECT)['before']
    with db.transaction() as c:
        activity(c, 'historical')
    db.migrate()
    db.migrate()
    with db.transaction() as c:
        assert reconcile(c, PROJECT)['usage_links'] == 0
        assert c.execute('SELECT usage_exempt_reason FROM sync_activity').fetchone()['usage_exempt_reason'] is None
        activity(c, 'rollback')
        link(c, 'rollback')
        link(c, 'orphan')
        activity(c, 'other', 'b')
        link(c, 'other', 'b')
        with pytest.raises(psycopg.errors.UniqueViolation), c.transaction():
            link(c, 'rollback')
    result = cleanup(db, service.store, PROJECT)
    assert result['before']['usage_links'] == 2
    assert not any(result['after'].values())
    with db.transaction() as c:
        other = reconcile(c, 'b')
        assert other['usage_links'] == other['sync_calls'] == 1


def test_audit_refuses_cross_project_link(env):
    _, service, *_ = env
    with service.db.transaction() as c:
        activity(c, 'mixed')
        link(c, 'mixed', 'b')
    with pytest.raises(RuntimeError, match='different projects'):
        cleanup(service.db, service.store, PROJECT)
    with service.db.transaction() as c:
        assert reconcile(c, PROJECT)['sync_calls'] == reconcile(c, 'b')['usage_links'] == 1
