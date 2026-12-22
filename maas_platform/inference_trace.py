"""Per-call diagnostics. No request bodies, exceptions, live DB rows or raw tokens are retained."""
from . import diagnostics as diag
from .capacity_trace import attempt_ref
from .errors import ServiceError


def failure(exc, stage=None):
    if not isinstance(exc, ServiceError):
        return dict(stage=stage or 'internal', code='internal', **diag.exception_fields(exc))
    code = diag.error_code(exc.code)
    if not stage:
        if code in ('UNAUTHENTICATED', 'MODEL_FORBIDDEN', 'AUTH_UNAVAILABLE'):
            stage = 'auth'
        elif code in ('SYNC_CAPACITY', 'CAPACITY_UNAVAILABLE', 'SYNC_CONTROLLER_CAPACITY',
                      'MAINTENANCE_PAUSED', 'QUEUE_FULL', 'BACKEND_QUARANTINED'):
            stage = 'admission'
        elif code.startswith(('IMAGE_', 'DOCUMENT_')):
            stage = 'prepare'
        elif code.startswith(('UPSTREAM_', 'UNKNOWN_BACKEND_', 'BACKEND_RESULT_')):
            stage = 'upstream'
        elif code.startswith('OUTPUT_'):
            stage = 'parse'
        elif code.startswith('STORAGE_'):
            stage = 'save'
        elif exc.status < 500:
            stage = 'validation'
    facts = dict(code=code, stage=stage or 'internal')
    if exc.timeout_phase:
        facts['timeout_phase'] = exc.timeout_phase
    return facts


class SyncTrace:
    """One request, with separate observations for each finish (including cleanup)."""
    def __init__(self, request_id):
        self.fields = dict(request_id=request_id)
        self.results = ()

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
