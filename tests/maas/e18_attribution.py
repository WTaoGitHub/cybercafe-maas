"""Negative control for the isolated E18 harnesses only. No deployment switch."""
import runpy
import sys
from pathlib import Path


def bypass_events():
    # Keep the same writers, entry points, filters and readiness handshake.
    # Skip opt-in trace collection as well as unconditional transport events.
    from maas_platform import diagnostics

    emit = diagnostics.emit

    def startup_only(event, fields, *, at=None):
        if event == 'executor_started':
            return emit(event, fields, at=at)
        return False

    diagnostics.enabled = lambda: False
    diagnostics.emit = startup_only


if __name__ == '__main__':
    if not Path('/.dockerenv').is_file() or not Path('/pg-socket/.s.PGSQL.49723').is_socket():
        raise SystemExit('Requires the isolated stream test container')
    sys.argv.pop(0)
    if sys.argv[0] not in ('uvicorn', 'maas_platform.observe', 'maas_platform.worker'):
        raise SystemExit('Unexpected test process')
    bypass_events()
    runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)
