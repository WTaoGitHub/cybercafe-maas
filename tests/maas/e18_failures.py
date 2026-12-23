"""E18 startup and exception isolation, after the disposable image switch exercise."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import psycopg

from e18_gate import commands, wait
from e18_isolated import ROOT, MARK, environment, release
from maas_platform.config import Settings
from maas_platform.db import Database

HERE = Path(__file__).parent


def fault(case, blocked):
    role = 'api' if case in ('factory', 'migration') else 'executor' if case == 'worker' else 'observer'
    args = commands(True)[role]
    config = dict(os.environ)
    output = ROOT / (case+'-'+str(blocked))
    if case in ('factory', 'worker'):
        config['MAAS_CATALOG_FILE'] = str(ROOT/MARK)
    elif case == 'migration':
        config['MAAS_DATABASE_URL'] = config['MAAS_DATABASE_URL'].replace('e18_gate_test', MARK)
    else:
        output.mkdir()
        # Force the atomic status rename to fail, without touching any existing status file.
        (output/('status.json' if case=='status' else 'capacity.json')).mkdir()
        args[-1] = str(output)
    r,w = os.pipe()
    try:
        if blocked:
            # Fill the private pipe before the child inherits it. fd 2 remains blocking.
            os.set_blocking(w, False)
            try:
                while True:
                    os.write(w, b' '*4096)
            except BlockingIOError:
                os.set_blocking(w, True)
        start = time.monotonic()
        process = subprocess.Popen(args if role=='api' else [sys.executable,'-m',*args],
                                   env=config, stderr=w, stdout=subprocess.PIPE)
        os.close(w)
        w = -1
        try:
            if case=='capacity':
                wait(lambda: (output/'status.json').is_file())
                time.sleep(1)
                assert process.poll() is None
                process.terminate()
            process.wait(timeout=12)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        elapsed = time.monotonic()-start
        with os.fdopen(os.dup(r),'rb') as pipe:
            err = pipe.read().strip()
        out = process.stdout.read()
        assert not out and MARK.encode() not in err and b'Traceback' not in err
        if blocked:
            assert not err
        elif case in ('status','capacity','migration'):
            rows = [json.loads(line) for line in err.splitlines()]
            assert any(row['event']=='operation_failed' for row in rows)
        if case=='capacity':
            assert process.returncode==0
        else:
            assert process.returncode in (1,3)
        return process.pid, process.returncode, round(elapsed, 3)
    finally:
        os.close(r)
        if w >= 0:
            os.close(w)


def lookup():
    results = {}
    for mode in ('original','candidate','rollback'):
        task_id = (ROOT/(mode+'.id')).read_text()
        for role in (('api','executor') if mode=='candidate' else ('executor',)):
            raw = (ROOT/(mode+'-'+role+'.log')).read_bytes()
            cmd = [sys.executable,'/app/scripts/maas/log_trace.py','--task-id',task_id]
            result = subprocess.run(cmd,input=raw,capture_output=True,timeout=8)
            assert result.returncode == (0 if mode=='candidate' else 1)
            assert MARK.encode() not in result.stdout+result.stderr
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            assert rows and all(r['task_id']==task_id for r in rows)
            if role=='executor':
                assert any(r.get('attempt_ref') for r in rows)
            else:
                assert sorted(r['created'] for r in rows if r['event']=='task_submitted')==[False,True]
            results[mode+'-'+role] = [result.returncode,len(rows)]
    return results


if __name__=='__main__':
    os.umask(0o077)
    assert Path('/.dockerenv').exists() and Path('/pg-socket/.s.PGSQL.49723').is_socket()
    os.environ.update(environment())
    release()
    cfg = Settings.from_env()
    Database(cfg.database_url).migrate()
    with psycopg.connect(cfg.database_url) as conn:
        assert not conn.execute("SELECT id FROM tasks WHERE state='RUNNING'").fetchone()
    print('lookup', lookup(), flush=True)
    with subprocess.Popen([sys.executable,str(HERE/'e18_isolated.py'),'gateway'],
                          stderr=subprocess.DEVNULL) as gw:
        try:
            for case in ('factory','worker','migration','status','capacity'):
                normal, blocked = (fault(case, flag) for flag in (False,True))
                print(case, normal, blocked, flush=True)
                assert normal[1]==blocked[1]
        finally:
            gw.terminate()
            gw.wait(timeout=10)
