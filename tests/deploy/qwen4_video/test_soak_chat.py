"""Offline tests. Run pytest on this file with jsonschema installed."""
import io
import json
import threading
from types import SimpleNamespace

import pytest

import soak_chat as soak


WINDOWS = [(i, b"payload", {}, 60) for i in (3, 9, 14)]


def test_12h_cutoff_and_drain(monkeypatch):
    # Both lanes complete a pair every simulated 3700 seconds.
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    clock.time = clock.monotonic
    monkeypatch.setattr(soak, "time", clock)

    def advance():
        clock.now += 3700

    pair = threading.Barrier(2, action=advance, timeout=3)

    def send(raw, schema, row, start):
        pair.wait()
        row.update(first_s=5, input_tokens=100, output_tokens=10)
        pair.wait()

    out = io.StringIO()
    report = soak.phase(WINDOWS, send, out, threading.Event(), soak.DURATION)
    rows = sorted(map(json.loads, out.getvalue().splitlines()), key=lambda r: r["seq"])
    assert soak.DURATION == 43200 and report["complete"]
    assert report["elapsed_s"] == 44400 and report["passed"] == 12
    assert report["output_tokens"] == 120 and report["input_tokens"] == 1200
    assert [r["window"] for r in rows] == [3, 9, 14] * 4
    assert max(r["offset_s"] for r in rows) < soak.DURATION
    assert len(report["by_start_hour"]) == 12
    assert sum(h["passed"] for h in report["by_start_hour"]) == 12


def test_failure_stops_dispatch_without_retry_or_private_logs():
    stop = threading.Event()
    pair = threading.Barrier(2, timeout=3)

    def send(raw, schema, row, start):
        pair.wait()
        if row["seq"] == 0:
            raise TimeoutError("private text")
        assert stop.wait(3)
        row.update(first_s=1, input_tokens=10, output_tokens=1)

    out = io.StringIO()
    report = soak.phase(WINDOWS, send, out, stop, soak.DURATION)
    assert report["sent"] == 2 and report["failed"] == 1 and not report["complete"]
    assert "TimeoutError" in out.getvalue() and "private" not in out.getvalue()


def test_warmup_only():
    def send(raw, schema, row, start):
        row.update(first_s=1, input_tokens=10, output_tokens=1)

    report = soak.phase(WINDOWS, send, io.StringIO(), threading.Event(), 0)
    assert report["complete"] and report["sent"] == 2 and "by_start_hour" not in report


@pytest.mark.parametrize("case,error", [
    ("ok", None), ("length", "incomplete"), ("no_done", "missing_done"),
    ("no_usage", "invalid_usage"), ("bad_json", "invalid_annotation"),
    ("bad_order", "invalid_annotation"), ("error", "stream_error"), ("other", "wrong_model"),
    ("internal_usage", "wrong_model"),
])
def test_stream(case, error):
    schema = {"properties": {"segments": {"prefixItems": [
        {"properties": {"start_image": {"enum": ["first"]}}}]}}}
    segment = dict(start_image="first", evidence=["first"], title_en="A", title_zh="甲",
                   description_en="B", description_zh="乙")
    text = json.dumps(dict(segments=[segment] * (2 if case == "bad_order" else 1)))

    def frame(**data):
        model = "other" if case == "other" else soak.MODEL
        if case == "internal_usage" and "usage" in data:
            model = soak.INTERNAL_MODEL
        return b"data: " + json.dumps(dict(model=model, **data)).encode() + b"\n"

    lines = [
        frame(choices=[dict(delta=dict(content=text[:5]))]),
        frame(choices=[dict(delta=dict(content="!" if case == "bad_json" else text[5:]),
                            finish_reason="length" if case == "length" else "stop")]),
    ]
    if case == "error":
        lines.append(frame(error={"message": "private"}))
    if case != "no_usage":
        lines.append(frame(choices=[], usage=dict(prompt_tokens=100, completion_tokens=10)))
    if case != "no_done":
        lines.append(b"data: [DONE]\n")
    row = {}
    assert soak.read_stream(lines, schema, row, soak.time.monotonic()) == error
    if not error:
        assert row["input_tokens"] == 100 and row["output_tokens"] == 10
        assert 0 <= row["first_s"] <= row["seconds"] and row["segments"] == 1
