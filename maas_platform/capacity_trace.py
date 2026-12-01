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
