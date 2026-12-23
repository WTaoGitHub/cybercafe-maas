"""Separate timing pass for isolated E18 tests. No payloads, identifiers or per-frame hooks."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import time


def install(root):
    from maas_platform import api_entry, diagnostics
    from maas_platform.capacity_trace import Decisions
    from maas_platform.db import Database
    from maas_platform.inference_trace import SyncTrace

    current = ContextVar('measurement', default=None)
    clock = time.monotonic
    transaction = Database.transaction
    factory = api_entry.create_deployed_app
    samples = []

    @contextmanager
    def measured_transaction(*args, **kwargs):
        start = clock()
        try:
            with transaction(*args, **kwargs) as connection:
                yield connection
        finally:
            row = current.get()
            if row is not None:
                row['transaction'] += clock() - start

    def measure(owner, name):
        original = getattr(owner, name)

        def timed(*args, **kwargs):
            row = current.get()
            if row is None:
                return original(*args, **kwargs)
            start = clock()
            try:
                return original(*args, **kwargs)
            finally:
                row['diagnostics'] += clock() - start
                row['calls'] += 1
                if name == 'admitted':
                    row['stream'] = args[3]

        setattr(owner, name, timed)

    # Disjoint front-end calls. Do not time publish() around its nested emit().
    for owner, name in ((diagnostics, 'emit'), (Decisions, 'record'), (SyncTrace, '__init__'),
                        (SyncTrace, 'admitted'), (SyncTrace, 'settled')):
        measure(owner, name)
    Database.transaction = measured_transaction

    def profiled():
        app = factory()

        async def wrapper(scope, receive, send):
            if scope['type'] == 'lifespan':
                try:
                    await app(scope, receive, send)
                finally:
                    (root/'timing.json').write_text(json.dumps(samples))
                return
            if scope['type'] != 'http':
                return await app(scope, receive, send)
            row = dict(start=clock(), diagnostics=0., transaction=0., calls=0, stream=False)
            token = current.set(row)
            try:
                await app(scope, receive, send)
            finally:
                row['duration'] = clock() - row['start']
                current.reset(token)
                endpoint = getattr(scope.get('endpoint'), '__name__', '')
                if endpoint in ('get_task', 'submit', 'synchronous', 'responses'):
                    row['endpoint'] = endpoint
                    samples.append(row)
        return wrapper

    api_entry.create_deployed_app = profiled


def stream_factory():
    from e18_isolated import ROOT
    from maas_platform import api_entry
    install(ROOT)
    return api_entry.create_deployed_app()
