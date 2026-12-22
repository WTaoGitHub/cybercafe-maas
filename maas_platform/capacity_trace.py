"""Correlate gate and transport events without logging raw attempt tokens."""
import hashlib
import json
import logging
import time


LOG = logging.getLogger('uvicorn.error.capacity_admission')


def attempt_ref(token):
    return hashlib.sha256(token.encode()).hexdigest()


def record_transport(gate, token):
    if LOG.isEnabledFor(logging.INFO):
        LOG.info('capacity_transport %s', json.dumps({
            'gate': gate, 'attempt_ref': attempt_ref(token), 'start_at': time.time(),
        }, separators=(',', ':')))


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
