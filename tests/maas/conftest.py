"""Opt-in E18 test sink. Capture the actual queued snapshot without waiting for stderr."""
import json
import pytest


@pytest.fixture
def trace_rows(monkeypatch):
    from maas_platform import diagnostics as diag

    names = ['pp', 'qwen3.5-9b-fp8', 'mock.echo', 'mock.alias', 'mock.other'] + [f'arbitrary-model-{i}' for i in range(1, 11)]
    writer = diag._Writer('api', names, names + ['a', 'b'])
    monkeypatch.setattr(diag, '_writer', writer)
    rows = []
    monkeypatch.setattr(writer.queue, 'put_nowait', lambda item: rows.append(item))

    def select(event):
        # Encode only on inspection, never inside the instrumented business calls.
        return [json.loads(diag._encode(writer.role, *item)) for item in rows if item[1] == event]
    select.writer = writer
    return select
