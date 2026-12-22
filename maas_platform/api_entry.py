"""Only the Uvicorn deployment uses this factory."""
from . import diagnostics


def create_deployed_app():
    diagnostics.protect_process()
    try:
        from .api import create_app
        return create_app(deployed=True)
    except Exception:
        diagnostics.emit('operation_failed', {'stage': 'internal', 'code': 'startup'})
        raise SystemExit(1) from None
