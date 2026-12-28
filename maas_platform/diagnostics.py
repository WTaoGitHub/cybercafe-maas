"""Opt-in process diagnostics. Call emit only after releasing business locks."""
import json
import logging
import math
import os
import queue
import re
import sys
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timezone

from .structure_trace import ERROR_KINDS, MAX_ERRORS

QUEUE_SIZE = 1024
MAX_POOLS = 128
PUBLISHED = 'capacity_published'
ADMISSION = 'capacity_admission'
TRANSPORT = 'capacity_transport'
LIMIT = 4096
PUBLISHED_LIMIT = 32768
ROLES = ('api', 'executor', 'observer')
IDS = {'request_id': re.compile(r'req_[a-f0-9]{32}'), 'task_id': re.compile(r'task_[a-f0-9]{32}'),
       'attempt_ref': re.compile(r'[a-f0-9]{64}')}
_PAIRS = {'global', 'global_async', 'pool_total', 'pool_async', 'project_total'}
_TIMES = {'decision_at', 'start_at', 'observed_at', 'detected_at', 'commit_ack_at'}
_TASK = {'task_id', 'attempt', 'attempt_ref', 'task_state', 'model'}
_RESULT = {'attempt_ref', 'commit', 'receipt', 'model', 'upstream_status', 'terminal',
           'timeout_phase', 'code', 'stage', 'probe', 'stream', 'exc_type', 'exc_location'}
INPUT_FIELDS = {'protocol', 'in_format', 'in_schema', 'in_strict'}
_FORMAT = {'missing', 'text', 'json_object', 'json_schema', 'invalid'}
_OUTPUT = {'in_max_tokens', 'out_max_tokens', 'json_valid', 'schema_valid', 'schema_error_count',
           'schema_error_kind', 'structure_skip', 'out_format', 'out_schema', 'out_strict',
           'schema_equal', 'fence', 'final_fence', 'finish'}
_FIELDS = {
    PUBLISHED: {'generation', 'observed_at', 'detected_at', 'commit_ack_at', 'global', 'pools'},
    ADMISSION: _PAIRS | set(IDS) | {'generation', 'decision', 'decision_at', 'pool_sync_waiting',
                                    'model', 'pool', 'gate'},
    TRANSPORT: {'gate', 'attempt_ref', 'start_at'},
    'task_submitted': {'request_id', 'task_id', 'created', 'task_state', 'model'},
    'task_claimed': _TASK,
    'task_deferred': _TASK | {'reason', 'attempt_state'},
    'task_settled': _TASK | _RESULT | {'request_id', 'attempt_state', 'backend_state'},
    'sync_settled': _RESULT | INPUT_FIELDS | _OUTPUT | {'request_id', 'sync_state', 'outcome'},
    'operation_failed': set(IDS) | INPUT_FIELDS | {'attempt', 'stage', 'code', 'status', 'exc_type', 'exc_location',
                                    'model', 'timeout_phase', 'upstream_status', 'stream', 'probe'},
    'log_dropped': {'reason', 'count'},
}
# Existing operational markers keep their names. Only fixed categories and counts survive.
_NOTICES = {
    'executor_started': {'pid', 'legacy_slots', 'legacy_global_limit', 'legacy_project_limit'},
    'executor_stopped': set(),
    'executor_automatic_capacity': {'slots', 'basis'},
    'executor_local_limit_reached': {'slots', 'basis'},
    'alert_open': {'alert', 'severity'}, 'alert_resolved': {'alert'},
    'artifact_gc': {'expired', 'orphans'},
}
_WARNINGS = {'lease_heartbeat_unavailable', 'worker_loop_unavailable', 'worker_maintenance_unavailable',
             'capacity_observer_unavailable', 'quarantine_listener_disconnected', 'pp_gateway_intent_write_failed',
             'capacity_database_unavailable', 'capacity_observation_unavailable', 'capacity_observation_stale',
             'shutdown_event_cleanup_unavailable', 'document_cleanup_failed', 'model_context_omitted'}
_FIELDS.update(_NOTICES)
_FIELDS.update({event: set() for event in _WARNINGS})
_DENIALS = {'EXECUTOR_DRAINING', 'MAINTENANCE_PAUSED', 'CAPACITY_REDUCED', 'SYNC_PRIORITY', 'BACKEND_QUARANTINED', 'CAPACITY_UNAVAILABLE', 'SYNC_CAPACITY'}
_INTERNAL = {'internal', 'framework', 'startup', 'cleanup'}
_DROPS = {'full', 'invalid', 'enqueue', 'encode', 'oversize', 'write', 'overflow'}
_ERRORS = (KeyError, ValueError, TypeError, RuntimeError, AttributeError, IndexError, OSError, AssertionError)
_STATES = {'DISPATCHING', 'COMPLETED', 'UNKNOWN', 'RESOLVED'}
_ENUM = {
    'schema_error_kind': ERROR_KINDS, 'structure_skip': {'limit', 'no_text', 'error'},
    'protocol': {'chat', 'responses'},
    'in_format': _FORMAT, 'out_format': _FORMAT,
    'finish': {'stop', 'length', 'completed', 'incomplete', 'failed'},
    'basis': {'available_memory', 'unmeasured_memory', 'file_descriptors'},
    'alert': {'BACKEND_QUARANTINED', 'DISK_LOW', 'STORAGE_QUOTA_NEAR', 'QUEUE_NEAR_FULL', 'QUEUE_WAIT',
              'MAINTENANCE_PAUSED', 'OBSERVABILITY_UNAVAILABLE'},
    'severity': {'info', 'warning', 'critical'},
    'decision': _DENIALS | {'authorized', 'claimed'},
    'gate': {'sync', 'async_claim', 'async_dispatch'},
    'task_state': {'QUEUED', 'RUNNING', 'RETRY_WAIT', 'CANCEL_REQUESTED', 'CANCELLED', 'SUCCEEDED', 'FAILED'},
    'attempt_state': {'RUNNING', 'DEFERRED', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'UNKNOWN', 'INTERRUPTED', 'LEASE_EXPIRED', 'RETRY_WAIT'},
    'sync_state': _STATES, 'backend_state': _STATES,
    'outcome': {'SUCCEEDED', 'REJECTED', 'UNKNOWN'},
    'commit': {'ack', 'no_change', 'unconfirmed'}, 'receipt': {'written', 'not_written', 'unknown'},
    'timeout_phase': {'connect', 'first_output', 'idle', 'total'},
    'stage': {'auth', 'validation', 'prepare', 'admission', 'dispatch', 'upstream', 'parse', 'save',
              'response', 'internal'},
    'code': _DENIALS | _INTERNAL | {
            'other', 'AUTH_UNAVAILABLE', 'AUTH_DENIED', 'AUTH_REVOKED', 'BINDING_INVALID',
            'REQUEST_SIZE', 'INPUT_SIZE', 'INPUT_NOT_FOUND', 'ASYNC_UNSUPPORTED', 'ARTIFACT_CORRUPT',
            'ARTIFACT_UNAVAILABLE', 'MODELS_UNAVAILABLE', 'MODEL_CATALOG_INVALID', 'USAGE_NOT_AVAILABLE',
            'IDEMPOTENCY_REQUIRED', 'IDEMPOTENCY_IN_PROGRESS', 'MODEL_REVISION_CHANGED', 'MODEL_NOT_FROZEN',
            'IMAGE_FETCH_FAILED', 'IMAGE_FETCH_CAPACITY', 'IMAGE_URL_NOT_ALLOWED', 'IMAGE_INVALID',
            'DOCUMENT_FORMAT', 'DOCUMENT_RENDER_SIZE', 'DOCUMENT_RESOURCE_LIMIT', 'DOCUMENT_PIXELS',
            'BACKEND_RESULT_UNAVAILABLE', 'EXECUTION_NOT_STARTED', 'DEADLINE_EXCEEDED', 'LEASE_EXPIRED',
            'NO_RESULT', 'OUTPUT_ENCODING', 'OUTPUT_SIZE', 'RESULT_NOT_COMMITTED', 'ATTEMPTS_EXHAUSTED',
            'MEDIA_TYPE', 'STORAGE_FULL', 'STORAGE_QUOTA', 'MOCK_TRANSIENT', 'NOT_FOUND', 'RESULT_EXPIRED',
            'UNKNOWN_BACKEND_ACTIVITY', 'UPSTREAM_CONNECT_FAILED',
            'UPSTREAM_REJECTED', 'SYNC_INPUT', 'SYNC_UNSUPPORTED', 'SYNC_CONTROLLER_CAPACITY',
            'QUEUE_FULL', 'MODEL_NOT_FOUND', 'MODEL_FORBIDDEN', 'UNAUTHENTICATED', 'INPUT_INVALID',
            'OUTPUT_INVALID', 'IDEMPOTENCY_CONFLICT', 'IMAGE_FETCH_TIMEOUT', 'RUNTIME_EXCEEDED',
            'INTERRUPTED', 'DISPATCH_DEFERRED'},
    'exc_type': {cls.__name__ for cls in _ERRORS} | {'UniqueViolation', 'other'},
}
_PACKAGE = os.path.dirname(__file__) + os.sep


def _package_module(name):
    module_name = 'maas_platform.' + name[:-3]
    main = sys.modules.get('__main__')
    if getattr(getattr(main, '__spec__', None), 'name', None) == module_name:
        return main  # python -m maas_platform.worker / observe
    return sys.modules.get(module_name)


def exception_fields(exc):
    """Only for unexpected failures. Never inspect source, message or locals."""
    result = {}
    try:
        kind = type(exc)
        result['exc_type'] = next((cls.__name__ for cls in _ERRORS if kind is cls), 'other')
        if kind is getattr(sys.modules.get('psycopg.errors'), 'UniqueViolation', None):
            result['exc_type'] = 'UniqueViolation'
        tb = BaseException.__traceback__.__get__(exc)
        location = None
        for _ in range(32):
            if tb is None:
                break
            frame = tb.tb_frame
            path = frame.f_code.co_filename
            if path.startswith(_PACKAGE):
                name = path[len(_PACKAGE):]
                if re.fullmatch(r'[a-zA-Z_]\w{0,95}\.py', name, re.ASCII):
                    module = _package_module(name)
                    if (module and vars(module) is frame.f_globals and module.__file__ == path
                            and 0 < tb.tb_lineno <= 999999):
                        location = f'{name}:{tb.tb_lineno}'
            tb = tb.tb_next
        if tb is None and location:
            result['exc_location'] = location
    except Exception:
        pass
    return result


def _uint(value):
    return type(value) is int and 0 <= value < 2**63


def _timestamp(value):
    return (type(value) in (int, float) and 0 <= value < 253402300799 and math.isfinite(value))


def _limits(values, keys):
    if type(values) is not dict or len(values) > len(keys):
        raise ValueError
    copy = {}
    for key, value in values.items():
        if type(key) is not str or len(key) > 32 or key not in keys:
            raise ValueError
        if not (type(value) is bool if key == 'sync_priority' else _uint(value)):
            raise ValueError
        copy[key] = value
    return copy


def _field(event, key, value, models, pools, sources):
    if value is None and event == ADMISSION and key in {*IDS, 'pool', 'generation'}:
        return None
    if type(value) is str:
        if len(value) > 128:
            raise ValueError
        if key in IDS and IDS[key].fullmatch(value):
            return value
        if (key == 'model' and value in models) or (key == 'pool' and value in pools):
            return value
        if key == 'reason' and value in (_DROPS if event == 'log_dropped' else _DENIALS):
            return value
        if key in _ENUM and value in _ENUM[key]:
            return value
        if key == 'exc_location' and re.fullmatch(r'[A-Za-z_]\w{0,95}\.py:[1-9]\d{0,5}', value, re.ASCII):
            name = value.split(':')[0]
            if sources is not None:  # Offline trace reader, never import business modules.
                if name in sources:
                    return value
            else:
                module = _package_module(name)
                if module and module.__file__ == _PACKAGE + name:
                    return value
    if key in ('created', 'stream', 'probe', 'terminal', 'in_schema', 'out_schema', 'in_strict',
               'out_strict', 'schema_equal', 'fence', 'final_fence', 'json_valid', 'schema_valid') and type(value) is bool:
        return value
    if key in ('in_max_tokens', 'out_max_tokens') and _uint(value) and value > 0:
        return value
    if key == 'schema_error_count' and _uint(value) and value <= MAX_ERRORS:
        return value
    if key in ('attempt', 'generation', 'count', 'pool_sync_waiting', 'slots', 'pid', 'legacy_slots',
               'legacy_global_limit', 'legacy_project_limit', 'expired', 'orphans') and _uint(value):
        return value
    if key in ('status', 'upstream_status') and _uint(value) and 100 <= value <= 599:
        return value
    if key in _TIMES and _timestamp(value):
        return value
    if event == ADMISSION and key in _PAIRS and type(value) in (tuple, list) and len(value) == 2:
        used, limit = value
        if _uint(used) and (limit is None or _uint(limit)):
            return used, limit
    if key == 'global' and event == PUBLISHED:
        return _limits(value, {'total', 'async_limit', 'sync_reserved', 'sync_priority'})
    if key == 'pools' and type(value) is dict and len(value) <= MAX_POOLS:
        copy = {}
        for name, limits in value.items():
            if type(name) is not str or len(name) > 128 or name not in pools:
                raise ValueError
            copy[name] = _limits(limits, {'total', 'async_limit', 'ready_replicas',
                                         'ready_slots_per_replica', 'raw_total', 'sync_priority'})
        return copy
    raise ValueError


def snapshot(event, fields, models=(), pools=(), *, sources=None):
    """Project onto the event schema, copying only registered scalar facts."""
    if type(event) is not str or len(event) > 40 or type(fields) is not dict or len(fields) > 32:
        raise ValueError
    allowed = _FIELDS[event]
    result = {}
    for key, value in fields.items():
        if type(key) is not str or len(key) > 32 or key not in allowed:
            raise ValueError
        result[key] = _field(event, key, value, models, pools, sources)
    if ('exc_type' in result or 'exc_location' in result) and result.get('code') != 'internal':
        raise ValueError
    return result


def _level(event, fields):
    if event in ('worker_loop_unavailable', 'pp_gateway_intent_write_failed', 'capacity_observer_unavailable'):
        return 'ERROR'
    if event in _WARNINGS or event in ('alert_open', 'executor_local_limit_reached'):
        return 'WARNING'
    if fields.get('code') in _INTERNAL:
        return 'ERROR'
    if (event == 'log_dropped' or 'timeout_phase' in fields or fields.get('commit') == 'unconfirmed'
            or 'UNKNOWN' in fields.values() or fields.get('code') in (
                'UNKNOWN_BACKEND_ACTIVITY', 'IMAGE_FETCH_TIMEOUT', 'RUNTIME_EXCEEDED', 'DEADLINE_EXCEEDED')):
        return 'WARNING'
    return 'INFO'


def _encode(role, at, event, fields):
    ts = datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    row = dict(v=1, ts=ts, role=role, level=_level(event, fields), event=event, **fields)
    return (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode()


def _write(data):
    view = memoryview(data)
    while view:
        sent = os.write(2, view)
        if sent <= 0:
            raise OSError
        view = view[sent:]


class _Writer:
    def __init__(self, role, models, pools):
        if type(role) is not str or role not in ROLES:
            raise ValueError
        self.role = role
        self.models, self.pools = frozenset(models), frozenset(pools)
        for names in (self.models, self.pools):
            if any(type(s) is not str or not re.fullmatch(r'[^\s\x00-\x1f]{1,128}', s) or '://' in s
                   for s in names):
                raise ValueError
        self.queue = queue.Queue(QUEUE_SIZE)
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.losses = {}
        self.thread = threading.Thread(target=self.run, name='maas-diagnostics', daemon=True)

    def drop(self, reason, count=1):
        with self.lock:
            self.losses[reason] = self.losses.get(reason, 0) + count

    def output(self, at, event, fields):
        try:
            data = _encode(self.role, at, event, fields)
            if len(data) > (PUBLISHED_LIMIT if event == PUBLISHED else LIMIT):
                return 'oversize'
        except Exception:
            return 'encode'
        try:
            _write(data)
        except Exception:
            return 'write'
        return None

    def run(self):
        next_report = 0
        while not self.done.is_set() or not self.queue.empty():
            try:
                item = self.queue.get(timeout=0.05)
            except queue.Empty:
                item = None
            if item:
                error = self.output(*item)
                if error:
                    self.drop(error)
                    continue
            if self.losses and time.monotonic() >= next_report:
                with self.lock:
                    pending, self.losses = self.losses, {}
                if pending:
                    next_report = time.monotonic() + 5
                    for reason, count in pending.items():
                        if self.output(time.time(), 'log_dropped', dict(reason=reason, count=count)):
                            self.drop(reason, count)


_lifecycle = threading.Lock()
_writer = None


def start(role, *, models=(), pools=()):
    """Pass trusted deployment names, never names supplied by a request."""
    global _writer
    with _lifecycle:
        if type(role) is not str:
            return False
        if _writer is not None and _writer.thread.is_alive():
            return not _writer.done.is_set() and _writer.role == role
        try:
            writer = _Writer(role, models, pools)
            writer.thread.start()
            _writer = writer
            return True
        except Exception:
            return False


def stop():
    """Reserve part of the one-second process budget for interpreter teardown."""
    with _lifecycle:
        writer = _writer
        if writer is None or writer.done.is_set():
            return
        with writer.lock:
            writer.done.set()
    try:
        writer.thread.join(timeout=0.75)
    except Exception:
        pass


def isolate(record, *args):
    """Only for diagnostic bookkeeping. May run under a business lock, so never log here."""
    try:
        return record(*args)
    except Exception:
        return None


def error_code(code):
    return code if type(code) is str and len(code) <= 64 and code in _ENUM['code'] else 'other'


def registered_model(name):
    writer = _writer
    return writer is not None and type(name) is str and len(name) <= 128 and name in writer.models


def enabled():
    writer = _writer
    return writer is not None and not writer.done.is_set()


def emit(event, fields, *, at=None):
    """A callable may extract fields/hash a token here. Only its snapshot is queued."""
    writer = _writer
    if writer is None or writer.done.is_set():
        return False
    reason = 'invalid'
    try:
        at = time.time() if at is None else at
        if not _timestamp(at):
            raise ValueError
        data = snapshot(event, fields() if callable(fields) else fields, writer.models, writer.pools)
        reason = 'enqueue'
        with writer.lock:
            if writer.done.is_set():
                return False
            writer.queue.put_nowait((at, event, data))
            return True
    except queue.Full:
        writer.drop('full')
    except Exception:
        writer.drop(reason)
    return False


def record_overflow(count):
    """Account for decisions beyond a caller's bounded staging area."""
    writer = _writer
    if writer and not writer.done.is_set() and _uint(count) and count:
        writer.drop('overflow', count)


# Starlette reports through the application handler, then re-raises to Uvicorn.
# Keep only an integer in this ASGI task, never the exception or traceback.
_reported = ContextVar('maas_reported_exception', default=None)


def reported(exc):
    _reported.set(id(exc))


class _SafeHandler(logging.Handler):
    def emit(self, record):
        if (record.name == 'uvicorn.error' and type(record.exc_info) is tuple and len(record.exc_info) == 3
                and id(record.exc_info[1]) == _reported.get()):
            return
        # Never format a framework message, its arguments or its exception.
        if type(record.msg) is str and type(record.name) is str and record.name.startswith(('maas.', 'maas_platform.')):
            event = record.msg.partition(' ')[0]
            if event in _WARNINGS:
                emit(event, {})
                return
            if event == 'alert_open':
                emit(event, lambda: dict(alert=record.args[0], severity=record.args[1]))
                return
            if event == 'alert_resolved':
                emit(event, lambda: dict(alert=record.args[0]))
                return
            if event == 'artifact_gc':
                emit(event, lambda: dict(expired=record.args[0], orphans=record.args[1]))
                return
        if type(record.levelno) is int and record.levelno >= logging.WARNING:
            emit('operation_failed', {'stage': 'internal', 'code': 'framework'})


def protect(logger):
    """Explicit entry-point hook. Keep the sink in place before start and after stop."""
    logger.handlers[:] = [_SafeHandler()]
    logger.propagate = False


def protect_process():
    """Deployment only. Never restore synchronous handlers during teardown."""
    # Both Uvicorn HTTP protocols use hasHandlers() to decide whether to
    # construct per-request access records. Even a discard handler enables it.
    access = logging.getLogger('uvicorn.access')
    access.disabled = True
    access.handlers.clear()
    access.propagate = False
    for name in (None, 'uvicorn', 'uvicorn.error', 'httpx', 'httpcore'):
        logger = logging.getLogger(name)
        protect(logger)
        if name in (None, 'httpx', 'httpcore'):
            logger.setLevel(logging.WARNING)
    for name in ('maas', 'maas_platform'):
        logging.getLogger(name).setLevel(logging.INFO)
