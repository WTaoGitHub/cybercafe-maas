"""Run from the repository root with python -m pytest -q tests/maas/test_log_trace.py."""
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys

import pytest

from maas_platform import diagnostics as d
from scripts.maas import log_trace as trace

REQ = 'req_' + '1' * 32
TASK = 'task_' + '2' * 32
REF = '3' * 64
SECRET = 'private-SENTINEL'
HEADER = dict(v=1, ts='2026-12-22T01:02:03.010Z', role='api', level='INFO')
SUBMITTED = dict(HEADER, event='task_submitted', request_id=REQ, task_id=TASK, created=False)
CLAIMED = dict(HEADER, event='task_claimed', role='executor', task_id=TASK, attempt_ref=REF, attempt=1)


def line(obj):
    return (json.dumps(obj) + '\n').encode()


def run(capsys, data, key='request_id', value=REQ, status=0):
    assert trace.trace(BytesIO(data), key, value) == status
    out, err = capsys.readouterr()
    assert SECRET not in out + err and ('证据不全' in err) == bool(status)
    return [json.loads(s) for s in out.splitlines()]


def test_exact_ids_and_multiple_settlements(capsys):
    first = dict(CLAIMED, event='task_settled', commit='unconfirmed', receipt='unknown')
    second = dict(first, commit='no_change', receipt='not_written')
    data = b''.join(map(line, [dict(SUBMITTED, request_id='req_'+'4'*32),
                               SUBMITTED, CLAIMED, first, second]))
    assert run(capsys, data) == [SUBMITTED]
    assert run(capsys, data, 'task_id', TASK)[1:] == [SUBMITTED, CLAIMED, first, second]
    assert run(capsys, data, 'attempt_ref', REF) == [CLAIMED, first, second]


def test_legacy_capacity_and_timeouts(capsys):
    published = {'generation': 1, 'global': {'total': 2}, 'pools': {SECRET: {'total': 2}},
                 'observed_at': 1, 'detected_at': 2, 'commit_ack_at': 3}
    admission = {'gate': 'sync', 'decision': 'authorized', 'generation': 1, 'decision_at': 4.25,
                 'model': SECRET, 'pool': SECRET, 'request_id': REQ, 'task_id': None, 'attempt_ref': REF,
                 'global': [0, 2], 'global_async': [0, 1], 'pool_total': [0, 2],
                 'pool_async': [0, 1], 'pool_sync_waiting': 0, 'project_total': [0, 1]}
    transport = {'gate': 'sync', 'start_at': 5.25, 'attempt_ref': REF}
    data = (b'INFO:maas_platform.capacity_observe:capacity_published ' + line(published)
            + b'INFO:     capacity_admission ' + line(admission)
            + b'INFO:uvicorn.error.capacity_admission:capacity_transport ' + line(transport)
            + f'WARNING:maas.api:sync_timeout request={REQ} phase=connect code=UPSTREAM_CONNECT_FAILED\n'.encode()
            + (f'WARNING:maas_platform.chat_stream:sync_timeout request={REQ} model={SECRET} '
               'phase=idle code=UNKNOWN_BACKEND_ACTIVITY\n').encode())
    decision, connect, idle = run(capsys, data)
    assert decision['global'] == [0, 2] and decision['decision_at'] == 4.25
    assert decision['task_id'] is None and 'role' not in decision and 'v' not in decision
    assert (connect['timeout_phase'], idle['timeout_phase']) == ('connect', 'idle')
    assert run(capsys, data, 'attempt_ref', REF) == [decision, dict(transport, event='capacity_transport')]


def test_writer_to_cli(tmp_path):
    fields = dict(request_id=REQ, attempt_ref=REF, sync_state='UNKNOWN', outcome='UNKNOWN',
                  commit='ack', receipt='not_written', model=SECRET)
    payload = d._encode('api', 10.25, 'sync_settled', d.snapshot('sync_settled', fields, [SECRET]))
    failed = dict(HEADER, event='operation_failed', request_id=REQ, code='internal',
                  stage='internal', exc_type='KeyError', exc_location='service.py:642')
    cmd = [sys.executable, '-B', str(Path(trace.__file__).resolve()), '--request-id', REQ]
    result = subprocess.run(cmd, input=payload + line(failed), cwd=tmp_path, capture_output=True,
                            timeout=5, check=True)
    assert SECRET.encode() not in result.stdout and not result.stderr
    settled, error = map(json.loads, result.stdout.splitlines())
    assert settled['level'] == 'WARNING' and settled['attempt_ref'] == REF
    assert error == failed and not list(tmp_path.iterdir())


@pytest.mark.parametrize('args', [[], ['--request-id', SECRET], ['--task-id', REQ],
                                  ['--attempt-ref', REF+'a'], ['--req', REQ],
                                  ['--request-id', REQ, '--task-id', TASK], ['--unknown', SECRET],
                                  ['--request-id', REQ, '--request-id', REQ]])
def test_bad_args(args, capsys, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['log_trace.py', *args])
    with pytest.raises(SystemExit) as raised:
        trace.main()
    assert raised.value.code == 2 and SECRET not in capsys.readouterr().err


@pytest.mark.parametrize('bad', [
    b'\xff\n', b'unknown ' + SECRET.encode() + b'\n', b'{}\n', b'[' * 3000 + b'\n',
    b'x' * d.PUBLISHED_LIMIT + line(SUBMITTED), line(SUBMITTED)[:-1],
    line(dict(SUBMITTED, token=SECRET)), line(dict(SUBMITTED, usage_id=SECRET)),
    line(dict(SUBMITTED, role=SECRET)), line(dict(SUBMITTED, v=True)),
    line(dict(SUBMITTED, ts='2026-13-22T01:02:03.010Z')), line(dict(SUBMITTED, request_id=REQ+'a')),
    line(dict(SUBMITTED, created=1)), line(dict(SUBMITTED, event=SECRET)),
    line(dict(HEADER, event='operation_failed', request_id=REQ, code='internal',
              stage='internal', exc_type=SECRET)),
    line(dict(HEADER, event='operation_failed', request_id=REQ, code='internal',
              stage='internal', exc_location=SECRET+'.py:42')),
    line(dict(HEADER, event='operation_failed', request_id=REQ, code='internal',
              stage='internal', exc_location='../service.py:42')),
    line(dict(HEADER, event='log_dropped', reason='full', count=1)),
    b'{"token":"private-SENTINEL","token":"ok"}\n',
    b'capacity_admission {}\n', b'capacity_published []\n',
    f'sync_timeout request={REQ} phase=idle code={SECRET}\n'.encode(),
])
def test_malformed_or_missing_evidence(capsys, bad):
    assert run(capsys, line(SUBMITTED) + bad, status=1) == [SUBMITTED]


def test_truncation_and_no_mapping(capsys, monkeypatch):
    assert not run(capsys, line(CLAIMED), status=1)
    single = dict(HEADER, event='operation_failed', stage='auth', code='UNAUTHENTICATED', request_id=REQ)
    assert run(capsys, line(single), status=1) == [single]
    monkeypatch.setattr(trace, 'MAX_MATCHES', 2)
    assert run(capsys, line(SUBMITTED)*3, status=1) == [SUBMITTED, SUBMITTED]


def test_read_error(capsys):
    class Broken:
        def readline(self, size):
            assert size == d.PUBLISHED_LIMIT + 1
            raise OSError(SECRET)
    assert trace.trace(Broken(), 'request_id', REQ) == 1
    err = capsys.readouterr().err
    assert '证据不全' in err and SECRET not in err
