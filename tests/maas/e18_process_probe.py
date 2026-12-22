"""Test-side hooks for isolated E18 process checks. Never import from an application."""
import json
import logging
import os
import runpy
import sys
import threading
import time

from e18_isolated import ROOT, MARK, CLOCK


def install(role, mode):
    from maas_platform import diagnostics as d
    original_stop, write = d.stop, os.write
    calls = [0, 0]
    prefix = ROOT / (mode + '-' + role)
    blocked = mode in ('blocked', 'recover')

    def note(suffix, value):
        prefix.with_suffix('.'+suffix).write_text(json.dumps(value))

    def track(fd, data):
        if fd == 2:
            calls[0] += 1
        n = write(fd, data)
        if fd == 2:
            calls[1] += 1
        return n

    def fill():
        while not d.enabled() or not (ROOT/'fill').exists():
            time.sleep(.01)
        w = d._writer
        assert w.thread.daemon and os.get_blocking(2)
        if blocked:
            while True:
                for _ in range(128):
                    d.emit('task_claimed', dict(task_id='task_'+'a'*32, attempt=1))
                finished = calls[1]
                if w.queue.full() and calls[0] == finished+1:
                    time.sleep(.12)
                    if calls == [finished+1, finished] and w.queue.full():
                        break
                time.sleep(.005)
            assert not d.emit('executor_stopped', {}) and w.losses['full'] > 0
        start = CLOCK()
        note('ready', [start, w.queue.qsize(), w.losses.get('full', 0)])
        while not (ROOT/'release').exists():
            if blocked:
                assert calls == [finished+1, finished] and w.queue.full()
            time.sleep(.01)
        note('elapsed', CLOCK()-start)
        if mode == 'recover':
            while not w.queue.empty():
                time.sleep(.001)
            assert d.emit('operation_failed', dict(stage='internal', code='framework'))
            note('drained', CLOCK())

    def stop():
        start = CLOCK()
        original_stop()
        count = calls[0]
        name = dict(api='uvicorn.error', executor='maas.worker', observer='maas.observer')[role]
        logging.getLogger(name).error(MARK)
        assert not d.enabled() and calls[0] == count
        note('late', [CLOCK()-start, d._writer.thread.is_alive(), start, CLOCK()])

    d.stop, os.write = stop, track
    threading.Thread(target=fill, daemon=True).start()


def measure_worker():
    from maas_platform.worker import Worker
    from maas_platform.service import TaskService
    original, claim, context = Worker.__init__, TaskService.claim, Worker._context
    times, leases = {}, []
    beat = TaskService.heartbeat_many

    class Active(dict):
        def __setitem__(self, token, task):
            super().__setitem__(token, task)
            times[token].append(CLOCK())

    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.active = Active()

    def claimed(self, *args, **kwargs):
        task = claim(self, *args, **kwargs)
        if task:
            times[task['token']] = [CLOCK()]
        elif (ROOT/'align').exists() and not (ROOT/'idle').exists():
            (ROOT/'idle').write_text(str(CLOCK()))
        return task

    def ctx(self, task, started):
        times[task['token']].append(CLOCK())
        return context(self, task, started)

    def heartbeat(self, *args):
        result = beat(self, *args)
        leases.append(CLOCK())
        return result

    Worker.__init__, TaskService.claim, Worker._context, TaskService.heartbeat_many = init, claimed, ctx, heartbeat
    return times, leases


if __name__ == '__main__':
    role, mode, module, *args = sys.argv[1:]
    sys.argv = [module, *args]
    if mode != 'reference':
        install(role, mode)
    if role == 'executor':
        times, leases = measure_worker()
    try:
        if role == 'executor':
            from maas_platform.worker import main
            main()
        else:
            runpy.run_module(module, run_name='__main__')
    finally:
        if role == 'executor':
            (ROOT/(mode+'.times')).write_text(json.dumps([list(times.values()), leases]))
