"""Requires the PostgreSQL server tools and a non-root user. Uses a new Unix-socket-only cluster."""
from datetime import date
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
from uuid import uuid4

import psycopg
import pytest

from maas_platform import gpu_daily, gpu_daily_watch, gpu_time
from maas_platform.db import Database


@pytest.fixture
def metering_cluster():
    initdb = shutil.which('initdb')
    if not initdb or os.getuid() == 0:
        pytest.skip('Requires initdb and a non-root PostgreSQL server user')
    pg_ctl = Path(initdb).resolve().with_name('pg_ctl')
    with tempfile.TemporaryDirectory(prefix='e17-grants-') as socket:
        data = Path(socket) / 'pgdata'
        subprocess.run([initdb, '-D', data, '-U', 'test_owner', '--auth=trust', '--no-locale', '-E', 'UTF8'],
                       check=True, stdout=subprocess.DEVNULL)
        options = shlex.join(['-k', socket, '-p', '5432', '-c', 'listen_addresses=',
                              '-c', 'unix_socket_permissions=0700'])
        subprocess.run([pg_ctl, '-D', data, '-l', Path(socket) / 'pg.log', '-o', options, '-w', 'start'],
                       check=True, stdout=subprocess.DEVNULL)
        try:
            address = dict(host=socket, port=5432)
            with psycopg.connect(**address, dbname='postgres', user='test_owner', autocommit=True) as conn:
                assert conn.execute('SHOW listen_addresses').fetchone() == ('',)
                conn.execute('CREATE DATABASE e17_grants_test')
                conn.execute('CREATE ROLE maas_e17_sampler LOGIN')
                conn.execute('CREATE ROLE maas_e17_reporter LOGIN')
            yield {**address, 'dbname': 'e17_grants_test'}
        finally:
            subprocess.run([pg_ctl, '-D', data, '-m', 'fast', '-w', 'stop'], check=True, stdout=subprocess.DEVNULL)


def test_metering_writers_can_persist_and_seal_only_their_own_records(metering_cluster):
    def database(user):
        return Database(psycopg.conninfo.make_conninfo(user=user, **metering_cluster))

    owner = database('test_owner')
    owner.migrate()
    grants = Path(__file__).resolve().parents[2] / 'deploy/maas/control-plane/stacks/maas-ops/metering-grants.sql'
    with psycopg.connect(owner.url, autocommit=True) as conn:
        conn.execute(grants.read_text())
        conn.execute(grants.read_text())

    sampler = database('maas_e17_sampler')
    reporter = database('maas_e17_reporter')
    day = date(2026, 11, 5)
    start, _ = gpu_daily.bounds(day)
    session = uuid4()
    for at in (start + 30, start):
        gpu_time.save(sampler, at, session, {'test-gpu': True})
        gpu_daily_watch.persist(reporter, at, session, {'test-gpu': []})
    gpu_daily_watch.seal_pending(reporter, day)
    gpu_daily_watch.seal_pending(reporter, day)
    assert gpu_time.report(owner, str(day), start + 60)['total_online_gpu_seconds'] == 30
    with owner.transaction() as conn:
        rows = conn.execute('SELECT payload FROM e17.daily_reports WHERE day=%s', (day,)).fetchall()
        assert len(rows) == 1 and rows[0]['payload']['coverage']['covered_seconds'] == 30

    denied = {
        sampler: ['SELECT * FROM e17.samples', 'UPDATE e17.cards SET uuid=uuid',
                  'DELETE FROM e17.cards', 'SELECT * FROM e17.daily_observations',
                  "INSERT INTO e17.daily_observations VALUES (0,gen_random_uuid(),'{}')",
                  "INSERT INTO e17.daily_reports(day,payload) VALUES (current_date,'{}')"],
        reporter: ['SELECT * FROM e17.samples', "INSERT INTO e17.samples VALUES (0,gen_random_uuid(),'{}')",
                   'SELECT payload FROM e17.daily_reports', 'UPDATE e17.daily_reports SET payload=payload',
                   'DELETE FROM e17.daily_reports', 'UPDATE e17.daily_observations SET cards=cards',
                   "INSERT INTO e17.daily_reports(day,payload,attempts) VALUES (current_date,'{}',3)"],
    }
    for db, statements in denied.items():
        with psycopg.connect(db.url, autocommit=True) as conn:
            for statement in [*statements, 'SELECT * FROM public.tasks LIMIT 0',
                              'UPDATE public.maintenance SET paused=false WHERE false',
                              'CREATE TABLE e17.test_denied(n integer)']:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)
