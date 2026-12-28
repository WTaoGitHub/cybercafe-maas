"""Per-call diagnostics. No request bodies, exceptions, live DB rows or raw tokens are retained."""
import json

from . import diagnostics as diag
from .capacity_trace import attempt_ref, task_fields
from .errors import ServiceError
from .structure_trace import inspect_text


def failure_stage(code, status=None):
    if code in ('UNAUTHENTICATED', 'MODEL_FORBIDDEN', 'BINDING_INVALID') or code.startswith('AUTH_'):
        return 'auth'
    if code in ('SYNC_CAPACITY', 'CAPACITY_UNAVAILABLE', 'SYNC_CONTROLLER_CAPACITY', 'MAINTENANCE_PAUSED',
                'QUEUE_FULL', 'BACKEND_QUARANTINED'):
        return 'admission'
    if code.startswith(('IMAGE_', 'DOCUMENT_')):
        return 'prepare'
    if code in ('EXECUTION_NOT_STARTED', 'EXECUTOR_DRAINING', 'DISPATCH_DEFERRED', 'UPSTREAM_CONNECT_FAILED'):
        return 'dispatch'
    if code.startswith(('UPSTREAM_', 'UNKNOWN_BACKEND_', 'BACKEND_RESULT_')):
        return 'upstream'
    if code.startswith('OUTPUT_'):
        return 'parse'
    if code.startswith('STORAGE_') or code == 'RESULT_NOT_COMMITTED':
        return 'save'
    return 'validation' if status is not None and status < 500 else 'internal'


def failure(exc, stage=None):
    if not isinstance(exc, ServiceError):
        return dict(stage=stage or 'internal', code='internal', **diag.exception_fields(exc))
    code = diag.error_code(exc.code)
    facts = dict(code=code, stage=stage or failure_stage(code, exc.status))
    if exc.timeout_phase:
        facts['timeout_phase'] = exc.timeout_phase
    return facts


def _format(body, responses, prefix, fields):
    limit = (body.get('max_output_tokens') if responses else
             body.get('max_completion_tokens') or body.get('max_tokens'))
    if type(limit) is int and 0 < limit < 2**63:
        fields[prefix + '_max_tokens'] = limit
    container = body.get('text') if responses else body
    key = 'format' if responses else 'response_format'
    value = container.get(key) if isinstance(container, dict) else None
    kind = value.get('type') if isinstance(value, dict) else None
    if kind not in ('text', 'json_object', 'json_schema'):
        kind = 'missing' if value is None and (container is None or isinstance(container, dict)) else 'invalid'
    fields[prefix + '_format'] = kind
    spec = value if responses or not isinstance(value, dict) else value.get('json_schema')
    schema = spec.get('schema') if isinstance(spec, dict) else None
    fields[prefix + '_schema'] = isinstance(schema, dict)
    if isinstance(spec, dict) and type(spec.get('strict')) is bool:
        fields[prefix + '_strict'] = spec['strict']
    return schema


class _Fence:
    """Track only whether text arrived and up to two trailing backticks."""
    def __init__(self):
        self.ticks = 0
        self.found = None

    def add(self, text):
        if self.found or not text:
            return
        if not isinstance(text, str):
            self.found = None
            self.ticks = None
            return
        if self.ticks is None:
            return
        self.found = '```' in text or (self.ticks > 0 and text.startswith('`' * (3 - self.ticks)))
        if text == '`':
            self.ticks += 1
        else:
            self.ticks = 2 if text.endswith('``') else int(text.endswith('`'))


class SyncTrace:
    """One request, with separate observations for each finish (including cleanup)."""
    def __init__(self, request_id):
        self.fields = dict(request_id=request_id)
        self.results = ()
        self._fence = _Fence()

    def incoming(self, body, responses):
        try:
            self.fields['protocol'] = 'responses' if responses else 'chat'
            _format(body, responses, 'in', self.fields)
        except Exception:
            pass

    def outgoing(self, original, payload):
        # Compare only after validation bounded the schema. Never queue schema data.
        try:
            responses = self.fields['protocol'] == 'responses'
            after = _format(payload, responses, 'out', self.fields)
            if self.fields['in_schema'] and self.fields['out_schema']:
                before = _format(original, responses, 'in', {})
                self.fields['schema_equal'] = json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True)
        except Exception:
            pass

    def delta(self, text):
        try:
            self._fence.add(text)
            if self._fence.found:
                self.fields['fence'] = True
        except Exception:
            self._fence.ticks = None
            self._fence.found = None

    def finish_text(self, reason):
        self.fields['finish'] = reason  # already validated by the protocol parser
        if self._fence.found is not None:
            self.fields['fence'] = self._fence.found

    def final(self, envelope, responses):
        try:
            if responses:
                self.finish_text(envelope['status'])
                final = _Fence()
                for message in envelope['output']:
                    if message.get('type') == 'message':
                        for part in message['content']:
                            if part.get('type') == 'output_text':
                                final.add(part['text'])
                if final.found is not None:
                    key = 'final_fence' if self.fields.get('stream') else 'fence'
                    self.fields[key] = final.found
            else:
                choice, = envelope['choices']
                self.delta(choice['message'].get('content'))
                self.finish_text(choice['finish_reason'])
        except Exception:
            pass

    def structure(self, original, envelope, responses):
        # Evaluate the caller's contract even if adaptation dropped or changed it.
        if self.fields.get('in_format') not in ('json_schema', 'json_object'):
            return
        try:
            schema = _format(original, responses, 'in', {})
            if responses:
                parts = (part['text'] for msg in envelope['output'] if msg.get('type') == 'message'
                         for part in msg['content'] if part.get('type') == 'output_text')
            else:
                parts = [envelope['choices'][0]['message'].get('content')]
            self.fields.update(inspect_text(parts, schema))
        except Exception:
            self.fields['structure_skip'] = 'error'

    def admitted(self, token, name, stream, probe):
        try:
            self.fields.update(stream=stream, probe=probe, attempt_ref=attempt_ref(token))
            if diag.registered_model(name):
                self.fields['model'] = name
        except Exception:
            pass

    def settled(self, row, written):
        # Called only after a normal transaction exit. Publish one immutable snapshot
        # at a time so cancellation never exposes a partial row to the event loop.
        try:
            result = dict(commit='ack' if row else 'no_change',
                          receipt='written' if written else 'not_written')
            if row:
                result.update(sync_state=row['state'], outcome=row['outcome'])
            self.results += (result,)
        except Exception:
            pass

    def unconfirmed(self):
        self.results += (dict(commit='unconfirmed', receipt='unknown', stage='save'),)

    def stream_error(self, code):
        self.fields.update(code=diag.error_code(code), stage='upstream')

    def publish(self, exc=None):
        for result in self.results:
            def fields():
                facts = self.fields.copy()
                if isinstance(exc, Exception) and result is self.results[0]:
                    facts.update(failure(exc))
                facts.update(result)
                return facts
            diag.emit('sync_settled', fields)


class TaskTrace:
    """One lease. Only the finishing thread writes pending, only the awaiter consumes it."""
    def __init__(self):
        self.pending = None
        self.results = []
        self.upstream_status = None

    def begin(self):
        self.pending = dict(commit='unconfirmed', receipt='unknown')
        self.backend_state = None

    def confirmed(self, state, code, activity, written):
        # The transaction exited normally. The enclosing file lock may still be held.
        facts = dict(task_state=state, attempt_state=state,
                     receipt='written' if written else 'not_written', commit='ack')
        if activity:
            facts['backend_state'] = self.backend_state or activity['state']
        if code:
            facts['code'] = code
        self.pending = facts

    def collect(self, exc=None, changed=None):
        # Called only after the original await, never from a cancellation finally.
        if self.pending is None:
            return
        facts, self.pending = self.pending, None
        if changed is False:
            facts = dict(commit='no_change', receipt='not_written')
        elif exc is not None:
            facts.update(failure(exc, 'save'))
        self.results.append(facts)

    def publish(self, task, exc=None):
        if exc is not None and self.pending is None:
            diag.emit('operation_failed', lambda: {**task_fields(task), **failure(exc)})
        self.collect(exc)
        for result in self.results:
            def fields():
                facts = dict(task_fields(task), **result)
                if 'code' in facts:
                    facts['code'] = diag.error_code(facts['code'])
                    if 'stage' not in facts:
                        facts['stage'] = failure_stage(facts['code'])
                if self.upstream_status is not None:
                    facts['upstream_status'] = self.upstream_status
                return facts
            diag.emit('task_settled', fields)
