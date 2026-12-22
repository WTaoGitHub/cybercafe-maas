"""POSIX exit gate, ~1 minute. Run with python -m pytest -q -s <this file>."""
import json
import logging
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
SECRET = 'private-SENTINEL'


def child(mode):
    sys.path.insert(0, str(ROOT))
    from maas_platform import diagnostics as d

    stopping = False
    def terminate(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, terminate)

    logger = logging.Logger('controlled')
    logger.addHandler(logging.StreamHandler())
    d.protect(logger)
    logger.error(SECRET)
    assert os.get_blocking(2)
    started = finished = 0
    encoder = d._encode
    write = os.write
    def observe_write(fd, data):
        nonlocal started, finished
        assert fd == 2 and threading.current_thread().daemon
        started += 1
        result = write(fd, data)
        finished += 1
        return result
    def observe_encode(*args):
        assert threading.current_thread() is d._writer.thread
        return encoder(*args)
    d._encode = observe_encode
    os.write = observe_write
    assert d.start('executor')
    w = d._writer
    assert w.thread.daemon
    fields = dict(task_id='task_' + 'a'*32, attempt_ref='b'*64, attempt=1)
    if mode != 'normal':
        while True:
            for _ in range(128):
                d.emit('task_claimed', fields)
            if w.queue.full() and started > finished:
                before = finished
                time.sleep(.1)
                if w.queue.full() and before == finished and not d.emit('task_claimed', fields):
                    break
            time.sleep(.001)
        assert w.losses['full'] > 0
    print(json.dumps(dict(pid=os.getpid(), full=w.queue.full(), writes=finished,
                          dropped=w.losses.get('full', 0))), flush=True)
    samples = 0
    start = time.monotonic()
    while not stopping:
        if mode != 'normal':
            assert finished == before and started == before + 1 and w.queue.full()
            assert not d.emit('task_claimed', fields)
            samples += 1
        time.sleep(.01)
    duration = time.monotonic() - start
    if mode == 'recover':
        print('drain', flush=True)
        while not w.queue.empty():
            time.sleep(.01)
        assert d.emit('task_claimed', dict(fields, attempt=2))
    # Stand in for business cleanup, then try a final and a late log.
    logger.warning(SECRET)
    d.stop()
    logger.error(SECRET)
    assert os.get_blocking(2) and (w.thread.is_alive() == (mode == 'blocked'))
    print(json.dumps(dict(clean=True, seconds=duration, samples=samples,
                          rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)), flush=True)


def test_blocked_exit_and_recovery():
    procs = {}
    try:
        for mode in ('normal', 'blocked', 'recover'):
            p = subprocess.Popen([sys.executable, '-B', __file__, mode], cwd=ROOT,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            procs[mode] = p
            print(mode, p.pid, flush=True)
            assert select.select([p.stdout], [], [], 10)[0]
            ready = json.loads(p.stdout.readline())
            assert ready['pid'] == p.pid and ready['full'] == (mode != 'normal')
            if mode != 'normal':
                assert ready['dropped'] > 0
            print(ready, flush=True)
        time.sleep(60)
        times = {}
        for mode, p in procs.items():
            start = time.monotonic()
            p.terminate()
            if mode != 'recover':
                # Do not drain either stderr pipe until the interpreter has exited.
                assert p.wait(timeout=2) == 0
            else:
                assert select.select([p.stdout], [], [], 2)[0]
                assert p.stdout.readline().strip() == b'drain'
            out, err = p.communicate(timeout=5)
            times[mode] = time.monotonic() - start
            assert p.returncode == 0 and SECRET.encode() not in out + err
            end = json.loads(out)
            assert end['clean']
            print(mode, end, 'exit_s', times[mode], flush=True)
            if mode != 'normal':
                assert end['seconds'] >= 60 and end['samples'] >= 100
            if mode == 'recover':
                rows = [json.loads(line) for line in err.splitlines()]
                drops = [row for row in rows if row['event'] == 'log_dropped']
                # Filling the pipe may itself have produced an earlier summary.
                assert drops[-1]['reason'] == 'full' and drops[-1]['count'] >= end['samples']
                assert any(row.get('attempt') == 2 for row in rows)
                print('recovered drops', drops[-1]['count'])
        assert times['blocked'] - times['normal'] <= 1
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.kill()
            p.communicate()


if __name__ == '__main__':
    child(sys.argv[1])
