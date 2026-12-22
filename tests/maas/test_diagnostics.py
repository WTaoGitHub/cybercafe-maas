"""E18 phase 2. Run from the repository root with python -m pytest -q -s <this file>."""
import asyncio
import json
import logging
import threading
import time

import pytest

from maas_platform import capacity_trace, diagnostics as d

REQ = 'req_' + 'a' * 32
TASK = 'task_' + 'b' * 32
REF = 'c' * 64
SECRET = 'private-SENTINEL'


@pytest.fixture
def sink(monkeypatch):
    rows = []
    monkeypatch.setattr(d, '_writer', None)
    monkeypatch.setattr(d, '_write', lambda data: rows.append(json.loads(data)))
    yield rows
    d.stop()


def test_framework_lifecycle(sink, monkeypatch):
    logger = logging.Logger('controlled')
    logger.parent = logging.getLogger()
    original = list(logger.parent.handlers)
    d.protect(logger)
    d.protect(logger)
    logger.error(SECRET)
    assert not d.emit('operation_failed', {})
    with monkeypatch.context() as m:
        m.setattr(threading.Thread, 'start', lambda self: 1 / 0)
        assert not d.start('executor')
        logger.warning(SECRET)
    assert d.start('executor')
    writer = d._writer
    assert d.start('executor') and d._writer is writer and writer.thread.daemon
    assert not d.start('api')
    logger.exception('%s', SECRET)
    d.stop()
    logger.warning(SECRET)
    assert not logger.propagate and logger.handlers and logger.parent.handlers == original
    assert len(sink) == 1 and sink[0]['code'] == 'framework' and SECRET not in str(sink)


def test_background_snapshot_and_time(sink, monkeypatch):
    seen = []
    original = d._encode
    def encode(*args):
        seen.append(threading.current_thread())
        return original(*args)
    monkeypatch.setattr(d, '_encode', encode)
    assert d.start('observer', models=['ocr'], pools=['pool'])
    shared = {'total': 1, 'sync_priority': True}
    fields = {'global': {'total': 1, 'sync_reserved': 0, 'async_limit': 1},
              'pools': {'pool': shared}, 'generation': 1, 'observed_at': 8.5}
    assert d.emit(d.PUBLISHED, fields, at=1.25)
    shared['total'] = 0
    pair = [0, None]
    assert d.emit(d.ADMISSION, {'model': 'ocr', 'request_id': REQ, 'task_id': None,
                                'global': pair, 'gate': 'sync', 'decision': 'SYNC_CAPACITY'})
    pair[0] = 9
    d.stop()
    assert seen == [d._writer.thread] * 2
    assert sink[0]['ts'] == '1970-01-01T00:00:01.250Z' and sink[0]['pools']['pool']['total'] == 1
    assert sink[1]['global'] == [0, None] and sink[1]['task_id'] is None


def test_sensitive_fields(sink):
    class Hostile(str):
        def __str__(self):
            raise AssertionError
        __repr__ = __str__

    assert d.start('api', models=['ocr'])
    for key in ('source_id', 'usage_id', 'X-Usage-ID', 'token', 'prompt', 'response', 'url',
                'message', 'exc_type', 'exc_location', 'code', 'model', 'task_id', 'request_id',
                'attempt_ref', 'idempotency_key', 'authorization'):
        assert not d.emit('operation_failed', {key: SECRET})
    assert not d.emit('operation_failed', {'request_id': Hostile(REQ)})
    assert not d.emit('operation_failed', {'code': 'SYNC_CAPACITY', 'exc_type': 'KeyError'})
    assert not d.emit(d.ADMISSION, {'global': [0, {}]})
    assert not d.emit(d.TRANSPORT, {'start_at': float('nan')})
    assert not d.emit('task_claimed', {'attempt': 1 << 128})
    assert not d.emit('task_claimed', {'attempt': True})
    assert not d.emit('task_claimed', {'attempt': 1}, at=-1)
    assert not d.emit('task_claimed', {'model': 'a' * 129})
    assert not d.emit(SECRET, {})
    d.stop()
    assert all(row['event'] == 'log_dropped' for row in sink) and SECRET not in str(sink)


def test_exception_location(sink):
    class KeyErrorWithSecret(Exception):
        pass
    KeyErrorWithSecret.__name__ = SECRET
    assert d.exception_fields(KeyErrorWithSecret()) == {'exc_type': 'other'}
    try:
        capacity_trace.attempt_ref(None)
    except AttributeError as exc:
        fields = d.exception_fields(exc)
    assert fields['exc_type'] == 'AttributeError'
    assert fields['exc_location'].startswith('capacity_trace.py:')
    assert d.start('api')
    assert d.emit('operation_failed', dict(fields, code='internal', request_id=REQ))
    d.stop()
    assert sink[0]['level'] == 'ERROR' and SECRET not in str(sink)

    def recurse(n):
        if n:
            return recurse(n-1)
        capacity_trace.attempt_ref(None)
    try:
        recurse(33)
    except AttributeError as exc:
        assert d.exception_fields(exc) == {'exc_type': 'AttributeError'}
    try:
        exec(compile('raise KeyError()', capacity_trace.__file__, 'exec'), {})
    except KeyError as exc:
        assert d.exception_fields(exc) == {'exc_type': 'KeyError'}


def test_failure_does_not_change_business_outcome(sink, monkeypatch):
    assert d.start('executor')
    committed = []
    def fail():
        raise RuntimeError(SECRET)
    def operation(result, extract):
        try:
            if isinstance(result, BaseException):
                raise result
            committed.append(result)
            return result
        finally:
            d.emit('task_claimed', extract)

    for extract in (fail, lambda: {'attempt_ref': capacity_trace.attempt_ref(None)},
                    lambda: {'attempt_ref': SECRET}):
        assert operation(42, extract) == 42
        for exc in (ValueError(), asyncio.CancelledError(), SystemExit(3)):
            with pytest.raises(type(exc)) as raised:
                operation(exc, extract)
            assert raised.value is exc
    monkeypatch.setattr(d._writer.queue, 'put_nowait', lambda item: fail())
    assert operation(42, lambda: {'task_id': TASK}) == 42 and committed == [42] * 4
    with pytest.raises(asyncio.CancelledError):
        d.emit('task_claimed', lambda: (_ for _ in ()).throw(asyncio.CancelledError()))
    d.stop()
    assert SECRET not in str(sink)


def test_short_write_and_no_progress(monkeypatch):
    calls = []
    def write(fd, data):
        calls.append((fd, bytes(data)))
        return min(len(data), 2)
    monkeypatch.setattr(d.os, 'write', write)
    d._write(b'abcde')
    assert calls == [(2, b'abcde'), (2, b'cde'), (2, b'e')]
    monkeypatch.setattr(d.os, 'write', lambda fd, data: 0)
    with pytest.raises(OSError):
        d._write(b'abc')


@pytest.mark.parametrize('reason', ['encode', 'write', 'oversize'])
def test_writer_recovers(sink, monkeypatch, reason):
    original = d._encode
    def encode(role, at, event, fields):
        if fields.get('attempt') == 1:
            if reason == 'encode':
                raise ValueError(SECRET)
            if reason == 'oversize':
                return b'x' * (d.LIMIT + 1)
        return original(role, at, event, fields)
    def write(data):
        row = json.loads(data)
        if reason == 'write' and row.get('attempt') == 1:
            raise OSError(SECRET)
        sink.append(row)
    monkeypatch.setattr(d, '_encode', encode)
    monkeypatch.setattr(d, '_write', write)
    assert d.start('executor')
    for i in (1, 2):
        assert d.emit('task_claimed', {'attempt': i, 'task_id': TASK, 'attempt_ref': REF})
    d.stop()
    assert [(r['event'], r.get('reason')) for r in sink] == [('task_claimed', None), ('log_dropped', reason)]
    assert sink[-1]['count'] == 1 and SECRET not in str(sink)


def test_publication_bounds(sink):
    names = ['pool' + str(i).zfill(3) for i in range(d.MAX_POOLS)]
    values = dict(total=256, async_limit=128, ready_replicas=32, ready_slots_per_replica=8,
                  raw_total=256, sync_priority=False)
    fields = {'pools': dict.fromkeys(names, values), 'generation': 1, 'observed_at': time.time(),
              'detected_at': time.time(), 'commit_ack_at': time.time(), 'global': {'total': 32768}}
    assert d.start('observer', pools=names)
    assert d.emit(d.PUBLISHED, fields)
    fields['pools']['extra'] = values
    assert not d.emit(d.PUBLISHED, fields)
    d.stop()
    assert len(sink[0]['pools']) == len(names)
    print('pools', len(names), 'bytes', len(d._encode('observer', time.time(), d.PUBLISHED,
          {k: v for k, v in sink[0].items() if k in d._FIELDS[d.PUBLISHED]})))


def test_six_pool_envelope_and_oversize(sink):
    # Stage 1 found six pools. Bound every name and counter pessimistically.
    names = ['池' * 125 + str(i).zfill(3) for i in range(d.MAX_POOLS)]
    values = dict.fromkeys(('total', 'async_limit', 'ready_replicas', 'ready_slots_per_replica',
                            'raw_total'), 2**63 - 1)
    values['sync_priority'] = True
    assert d.start('observer', pools=names)
    assert d.emit(d.PUBLISHED, {'pools': dict.fromkeys(names[:6], values)})
    assert d.emit(d.PUBLISHED, {'pools': dict.fromkeys(names, values)})
    assert d.emit(d.PUBLISHED, {'pools': {}})
    d.stop()
    assert len(sink[0]['pools']) == 6
    assert sink[1]['pools'] == {}
    assert sink[2]['reason'] == 'oversize' and sink[2]['count'] == 1
