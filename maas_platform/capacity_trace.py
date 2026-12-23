"""Correlate gate and transport events without logging raw attempt tokens."""
import hashlib
import time

from . import diagnostics as diag

# Bound event-loop work per claim, regardless of tenant/model cardinality.
MAX_DENIALS = 32


def attempt_ref(token):
    return hashlib.sha256(token.encode()).hexdigest()


def record_transport(gate, token):
    diag.emit(diag.TRANSPORT, lambda: dict(gate=gate, start_at=time.time(), attempt_ref=attempt_ref(token)))


def task_fields(task):
    return dict(task_id=task['id'], attempt=task['attempts'], attempt_ref=attempt_ref(task['token']))


class Decisions:
    """One transaction. With a worker-owned batch, publish only once the lease is protected."""
    def __init__(self):
        self.entries = []
        self.overflow = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        # This context encloses the transaction, so rollback and commit both finish first.
        self.publish()

    def record(self, admission, gate, model, project, decision, *, request_id=None, task_id=None, token=None):
        if not diag.enabled():
            return
        if token is None and len(self.entries) >= MAX_DENIALS:
            self.overflow += 1
            return
        try:
            if decision is None:
                decision = admission.async_denial(model, project)
            facts = admission.decision_fields(gate, model, project, decision, request_id, task_id)
            self.entries.append((facts['decision_at'], facts, token))
        except Exception:
            self.overflow += 1

    def publish(self):
        for at, facts, token in self.entries:
            # The local token is consumed during synchronous field extraction, never queued.
            diag.emit(diag.ADMISSION, lambda: dict(facts, attempt_ref=attempt_ref(token) if token else None),
                      at=at)
        self.entries.clear()
        if self.overflow:
            diag.record_overflow(self.overflow)
            self.overflow = 0


def start_diagnostics(role, settings, catalog=()):
    """Read the trusted names once, outside the request path."""
    from . import diagnostics
    pools = ()
    try:
        if settings.capacity_policy_file:
            from .config import read_capacity_policy
            pools = read_capacity_policy(settings.capacity_policy_file).pools
    except Exception:
        # A bad policy must not suppress unrelated health/error events.
        pass
    diagnostics.start(role, models=catalog, pools=pools)
