"""Run one isolated image step. See results/e18-phase4 for ordering, mounts and isolation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import httpx
import psycopg

from maas_platform.auth import AuthConnector
from maas_platform.config import Settings
from maas_platform.maintenance import Maintenance
from maas_platform.recovery import probe_registered_models
from maas_platform.service import TaskService

from e18_isolated import (ROOT, HOST, API, MOCK, CRED, CLOCK, MARK, environment,
                          release, client, call_sync, task, stream)

HERE = Path(__file__).parent
ROLES = ('observer', 'api', 'executor')


def wait(check, timeout=15):
    end = CLOCK()+timeout
    while CLOCK() < end:
        try:
            if check():
                return
        except httpx.ConnectError:
            pass
        time.sleep(.025)
    raise TimeoutError(check)


def commands(candidate):
    factory = 'maas_platform.api_entry:create_deployed_app' if candidate else 'maas_platform.api:create_app'
    return {'api': ['uvicorn', factory, '--factory', *(['--no-access-log'] if candidate else []),
                    '--host', HOST, '--port', str(API)],
            'executor': ['maas_platform.worker'],
            'observer': ['maas_platform.observe', '--loop', '--output', str(ROOT/'monitor')]}


def exercise(mode, samples, focus, *, bypass_events=False, profile_api=False, chat_only=False):
    candidate = mode not in ('original', 'rollback', 'reference')
    hooks = mode in ('normal', 'blocked', 'recover', 'reference')
    blocked = mode in ('blocked', 'recover')
    stats = dict(mode=mode, exits={}, pids={}, samples=samples, focus=focus,
                 bypass_events=bypass_events, profile_api=profile_api, chat_only=chat_only)
    release()
    with ExitStack() as stack:
        cfg = Settings.from_env()
        service = TaskService(cfg, AuthConnector(cfg))
        stack.callback(service.auth.client.close)
        service.db.migrate()
        control = Maintenance(service)
        db = stack.enter_context(psycopg.connect(cfg.database_url, autocommit=True))
        c = stack.enter_context(client())

        def scalar(sql, *params):
            row = db.execute(sql, params).fetchone()
            return row[0] if row else None

        def count():
            return scalar('SELECT count(*) FROM ocr_usage_records')

        def current():
            return scalar('SELECT generation FROM capacity_snapshot WHERE expires_at>clock_timestamp()') or 0

        def owned():
            status = control.status()
            assert status['reason'] == 'test_agent_e18_gate' and status['managed_requests_drained']
            return status['generation']

        if mode == 'original':
            assert count() == 0 and not scalar('SELECT count(*) FROM tasks')
            service.pause(True, 'test_agent_e18_gate')
        elif not control.status()['paused']:
            # A failed test after resume may leave this disposable database open.
            assert control.status()['reason'] == 'test_agent_e18_gate'
            service.pause(True, 'test_agent_e18_gate')
        generation = owned()
        procs, sinks, reads = {}, {}, {}
        for name in ('hold', 'release', 'inflight', 'fill', 'align', 'idle'):
            (ROOT/name).unlink(missing_ok=True)

        def cleanup(p):
            if p.poll() is None:
                p.terminate()
                p.communicate(timeout=15)

        def read(role):
            reads[role] = threading.Thread(target=lambda: sinks[role].write(procs[role].stderr.read()))
            reads[role].start()

        def launch(role):
            if role == 'gateway':
                cmd = [sys.executable, str(HERE/'e18_isolated.py'), 'gateway']
            else:
                args = commands(candidate)[role]
                if profile_api and role == 'api':
                    args[1] = 'e18_api_probe:stream_factory'
                if bypass_events:
                    cmd = [sys.executable, str(HERE/'e18_attribution.py'), *args]
                elif hooks:
                    cmd = [sys.executable, str(HERE/'e18_process_probe.py'), role, mode, *args]
                else:
                    cmd = args if role == 'api' else [sys.executable, '-m', *args]
            out = stack.enter_context((ROOT/(mode+'-'+role+'.out')).open('wb'))
            sinks[role] = stack.enter_context((ROOT/(mode+'-'+role+'.log')).open('wb'))
            p = subprocess.Popen(cmd, stdout=out, stderr=subprocess.PIPE if blocked and role in ROLES else sinks[role])
            procs[role] = p
            stats['pids'][role] = p.pid
            print(mode, role, p.pid, flush=True)
            stack.callback(cleanup, p)

        launch('gateway')
        wait(lambda: httpx.get(f'http://{HOST}:{MOCK}/v1/models', trust_env=False).is_success)
        old = scalar('SELECT generation FROM capacity_snapshot') or 0
        launch('observer')
        wait(lambda: current()>old)
        if mode == 'original':
            service.set_capacity_mode(True)
            generation = owned()
        launch('api')
        wait(lambda: c.get('/healthz').is_success)
        launch('executor')
        wait(lambda: b'executor_started' in (ROOT/(mode+'-executor.log')).read_bytes()
             if not blocked else scalar('SELECT count(*) FROM capacity_snapshot') == 1)
        assert owned() == generation
        before = count()
        probes = []
        control.resume(lambda: probes.extend(probe_registered_models(service, CRED, ROOT/'probe.png')))
        assert len(probes) == 3 and count() == before
        stats.update(probes=len(probes), before=before, generation=generation)
        if candidate:
            assert c.get('/healthz?private='+MARK).is_success
        if not hooks:
            step(c, mode, db, stats)
        else:
            def note(role, suffix):
                return ROOT/(mode+'-'+role+'.'+suffix)

            def notes(suffix):
                wait(lambda: all(note(k, suffix).stat().st_size if note(k, suffix).exists()
                                 else False for k in ROLES))
                return {k: json.loads(note(k, suffix).read_text()) for k in ROLES}

            for role in ROLES:
                for suffix in ('ready', 'elapsed', 'drained', 'late'):
                    note(role, suffix).unlink(missing_ok=True)
            (ROOT/'fill').touch()
            if candidate:
                stats['filled'] = {k:v[1:] for k,v in notes('ready').items()}
                if blocked:
                    assert all(q == 1024 and lost for q,lost in stats['filled'].values())
            start = CLOCK()
            (ROOT/'hold').touch()
            ident = task(c, f'test_agent_e18_{mode}_{generation}')
            wait(lambda: (ROOT/'inflight').exists())
            samples, runtime = [], []
            for i in range(61):
                time.sleep(max(0, start+i-CLOCK()))
                t = CLOCK()
                call_sync(c)
                runtime.append(round((CLOCK()-t)*1000, 2))
                samples.append((CLOCK(), *db.execute("""
                  SELECT extract(epoch from lease_until)::float8, lease_until>clock_timestamp(),
                    (SELECT generation FROM capacity_snapshot WHERE expires_at>clock_timestamp())
                    FROM tasks WHERE id=%s AND state='RUNNING'""", (ident,)).fetchone()))
                assert samples[-1][2] and samples[-1][3]
            (ROOT/'release').touch()
            if candidate:
                stats['seconds'] = notes('elapsed')
                assert min(stats['seconds'].values()) >= 60
            if mode in ('normal', 'blocked', 'recover', 'reference'):
                with ThreadPoolExecutor(2) as pool:
                    running = pool.submit(stream, c, False, 160, .005)
                    time.sleep(.15)
                    assert not running.done()
                    stamp = CLOCK()
                    if mode == 'recover':
                        for role in ROLES:
                            read(role)
                    t = CLOCK()
                    call_sync(c)
                    stats['recovery_call_ms'] = round(1000*(CLOCK()-t), 3)
                    if mode == 'recover':
                        stats['drain_ms'] = {k:round(1000*(v-stamp),3) for k,v in notes('drained').items()}
                    stats['recovery_stream'] = running.result()
                time.sleep(5.1)
                samples.append((CLOCK(), *db.execute("""
                  SELECT extract(epoch from lease_until)::float8, lease_until>clock_timestamp(),
                    (SELECT generation FROM capacity_snapshot WHERE expires_at>clock_timestamp())
                    FROM tasks WHERE id=%s AND state='RUNNING'""", (ident,)).fetchone()))
                assert samples[-1][2] and samples[-1][3]
            (ROOT/'hold').unlink()
            wait(lambda: scalar("SELECT state FROM tasks WHERE id=%s", ident) == 'SUCCEEDED')
            stats['sync_ms'] = sorted(runtime)
            changes = [s[0] for i,s in enumerate(samples) if not i or s[3]!=samples[i-1][3]]
            stats['refresh_s'] = [round(b-a, 3) for a,b in zip(changes,changes[1:])]
            assert len(changes) >= 6
            assert count()-before == 64
        assert all(p.poll() is None for p in procs.values())
        service.pause(True, 'test_agent_e18_gate')
        stats['next_generation'] = owned()
        stats['after'] = count()
        stats['fresh'] = current()
        assert stats['fresh'] > old and not scalar('SELECT count(*) FROM maas_dispatch_slots')

        stops = {}
        def stop(role):
            p = procs[role]
            if hooks and role == 'executor':
                # Sample the same point of the real 500 ms empty-claim loop.
                (ROOT/'align').touch()
                wait(lambda: (ROOT/'idle').exists() and (ROOT/'idle').stat().st_size)
                idle = float((ROOT/'idle').read_text())
                time.sleep(max(0, idle+.050-CLOCK()))
                stats['idle_offset_ms'] = round(1000*(CLOCK()-idle), 2)
            if hooks and role == 'observer':
                # Align both exits with the next committed refresh, without changing the interval.
                generation = current()
                wait(lambda: current() > generation)
                time.sleep(.1)
            mark = CLOCK()
            p.terminate()
            wait(lambda: p.poll() is not None, timeout=10)
            code = p.returncode
            elapsed = CLOCK()-mark
            stops[role] = mark
            if role in reads:
                reads[role].join(timeout=3)
                assert not reads[role].is_alive()
            elif p.stderr is not None:
                sinks[role].write(p.stderr.read())
            sinks[role].flush()
            stats['exits'][role] = [code, round(elapsed,4)]
            assert code == 0 or (role == 'api' and code == -15)

        for role in reversed(ROLES):
            stop(role)
        if hooks and candidate:
            timings = notes('late')
            stats['late'] = {k:v[:2] for k,v in timings.items()}
            stats['signal_to_log_stop_s'] = {k:round(v[2]-stops[k],4) for k,v in timings.items()}
            assert all(v[1] == (mode=='blocked') for v in stats['late'].values())
        if hooks:
            times, leases = json.loads((ROOT/(mode+'.times')).read_text())
            assert len(times) == 1 and len(leases) >= 11
            a,b,d = times[0]
            stats.update(return_active_context_ms=[round(1000*(b-a),4), round(1000*(d-b),4)],
                         first_lease_s=round(leases[0]-b,3),
                         renewals_s=[round(y-x,3) for x,y in zip(leases,leases[1:])])
        check_logs(mode, candidate, stats)
    return stats


def step(c, mode, db, stats):
    stats['sync'] = bool(call_sync(c))
    ident = task(c, f"test_agent_e18_{mode}_{stats['generation']}")
    wait(lambda: c.get('/maas/v1/tasks/'+ident).json()['status'] == 'SUCCEEDED')
    (ROOT/(mode+'.id')).write_text(ident)
    for path in ROOT.glob('*.id'):
        task_id = path.read_text()
        r = c.get('/maas/v1/tasks/'+task_id).raise_for_status().json()
        assert r['status']=='SUCCEEDED'
        result = c.get('/maas/v1/artifacts/'+r['result_artifact_id']).raise_for_status().json()
        assert result['outputs']['lines'][0]['text']=='ok'
        assert c.get('/maas/v1/tasks/'+task_id+'/usage').json()['source_id'] == task_id
    stats['retrieved'] = len(list(ROOT.glob('*.id')))
    stats['streams'] = {}
    for resp in (False, True):
        for n in (1, 128):
            if stats['chat_only'] and (resp or n != 1):
                continue
            if stats['focus'] and not resp and n == 128:
                continue
            runs = 40 if stats['focus'] and n == 128 else stats['samples']
            stats['streams'][f'{"responses" if resp else "chat"}_{n}'] = [
                stream(c, resp, n, delay=0, slow=n>1) for _ in range(runs)]
    assert db.execute('SELECT count(*) FROM ocr_usage_records').fetchone()[0] == stats['before']+2+sum(map(len, stats['streams'].values()))


def check_logs(mode, candidate, stats):
    stats['drops'] = {}
    for role in ROLES:
        data = (ROOT/(mode+'-'+role+'.log')).read_bytes()
        out = (ROOT/(mode+'-'+role+'.out')).read_bytes()
        assert MARK.encode() not in data+out and (ROOT/CRED).read_bytes() not in data+out
        if not candidate:
            continue
        assert not out and b'Traceback' not in data
        rows = [json.loads(line) for line in data.splitlines() if line.endswith(b'}')]
        stats['drops'][role] = sum(r['count'] for r in rows if r['event']=='log_dropped')
        if stats['bypass_events']:
            expected = ['executor_started'] if role == 'executor' else []
            assert [r['event'] for r in rows] == expected
            continue
        if mode == 'recover':
            assert stats['drops'][role] and any(r.get('code')=='framework' for r in rows)
        if mode not in ('blocked', 'recover'):
            assert not stats['drops'][role]
            if role == 'api' and mode == 'candidate':
                from collections import Counter
                counts = Counter(r['request_id'] for r in rows if r.get('stream') and r.get('request_id'))
                assert len(counts) == sum(map(len, stats['streams'].values())) and len(set(counts.values())) == 1
                stats['stream_events'] = list(counts.values())[0]


if __name__ == '__main__':
    os.umask(0o077)
    assert Path('/.dockerenv').is_file() and Path('/pg-socket/.s.PGSQL.49723').is_socket()
    os.environ.update(environment())
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('original','candidate','rollback','normal','blocked','recover','reference'))
    parser.add_argument('--samples', type=int, choices=(6, 40, 160), default=6)
    scenarios = parser.add_mutually_exclusive_group()
    scenarios.add_argument('--chat-only', action='store_true', help='recheck the single chunk Chat tail')
    scenarios.add_argument('--focus', action='store_true', help='repeat short streams and the Responses slow read')
    probe = parser.add_mutually_exclusive_group()
    probe.add_argument('--profile-api', action='store_true', help='instrument a separate candidate pass')
    probe.add_argument('--bypass-events', action='store_true', help='candidate negative control only')
    args = parser.parse_args()
    if (args.bypass_events or args.profile_api) and args.mode != 'candidate':
        parser.error('attribution requires candidate')
    mode = args.mode
    report = exercise(**vars(args))
    if args.profile_api:
        assert (ROOT/'timing.json').is_file()
    (ROOT/(mode+'.json')).write_text(json.dumps(report, indent=2)+'\n')
    print(mode, report['exits'], report['after'])
