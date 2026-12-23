"""Offline tests. Run pytest on this file."""
import hashlib
import io
import json
import threading
from types import SimpleNamespace

import pytest

import soak_chat as soak


WINDOWS = [(i, b"payload", 60) for i in (3, 9, 14)]


def test_12h_cutoff_and_drain(monkeypatch):
    # Both lanes complete a pair every simulated 3700 seconds.
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    clock.time = clock.monotonic
    monkeypatch.setattr(soak, "time", clock)

    def advance():
        clock.now += 3700

    pair = threading.Barrier(2, action=advance, timeout=3)

    def send(raw, row, start):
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

    def send(raw, row, start):
        pair.wait()
        if row["seq"] == 0:
            raise TimeoutError("private text")
        assert stop.wait(3)
        row.update(first_s=1, input_tokens=10, output_tokens=1)

    out = io.StringIO()
    report = soak.phase(WINDOWS, send, out, stop, soak.DURATION)
    assert report["sent"] == 2 and report["failed"] == 1 and not report["complete"]
    assert "TimeoutError" in out.getvalue() and "private" not in out.getvalue()


@pytest.mark.parametrize("clients", [1, 2, 4])
def test_warmup_only(clients):
    ready = threading.Barrier(clients, timeout=3)

    def send(raw, row, start):
        ready.wait()
        row.update(first_s=1, input_tokens=10, output_tokens=1)

    report = soak.phase(WINDOWS, send, io.StringIO(), threading.Event(), 0, clients)
    assert report["complete"] and report["sent"] == clients and "by_start_hour" not in report


@pytest.mark.parametrize("case,error", [
    ("ok", None), ("length", None), ("empty", None), ("no_finish", "incomplete"), ("no_done", "missing_done"),
    ("no_usage", "invalid_usage"), ("bad_json", None),
    ("bad_order", None), ("error", "stream_error"), ("other", "wrong_model"),
    ("internal_usage", "wrong_model"),
])
def test_stream(case, error):
    segment = dict(start_image="first", evidence=["first"], title_en="A", title_zh="甲",
                   description_en="B", description_zh="乙")
    text = json.dumps(dict(segments=[segment] * (2 if case == "bad_order" else 1)))

    if case == "empty":
        text = ""

    def frame(**data):
        model = "other" if case == "other" else soak.MODEL
        if case == "internal_usage" and "usage" in data:
            model = soak.INTERNAL_MODEL
        return b"data: " + json.dumps(dict(model=model, **data)).encode() + b"\n"

    finish = {"length": "length", "no_finish": None}.get(case, "stop")
    lines = [
        frame(choices=[dict(delta=dict(content=text[:5]))]),
        frame(choices=[dict(delta=dict(content="!" if case == "bad_json" else text[5:]),
                            finish_reason=finish)]),
    ]
    if case == "error":
        lines.append(frame(error={"message": "private"}))
    if case != "no_usage":
        lines.append(frame(choices=[], usage=dict(prompt_tokens=100, completion_tokens=0 if case == "empty" else 10)))
    if case != "no_done":
        lines.append(b"data: [DONE]\n")
    row = {}
    assert soak.read_stream(lines, row, soak.time.monotonic()) == error
    if not error:
        assert row["input_tokens"] == 100 and row["finish_reason"] == finish
        assert "segments" not in row and "schema_ok" not in row
        summary = soak.summarize([row], 1)
        assert summary["length_stops"] == int(case == "length")
        if case == "empty":
            assert summary["no_content"] == 1 and summary["first_p95_s"] is None
            assert summary["output_tokens"] == 0
        else:
            assert row["output_tokens"] == 10 and 0 <= row["first_s"] <= row["seconds"]


@pytest.mark.parametrize("args", [
    ["-d", "0"], ["--duration", "-1"], ["-d", "0h"], ["-d", "12x"], ["--duration", "m"],
    ["--smoke", "out", "--duration", "5s"],
    ["-c", "0"], ["--concurrency", "-2"], ["-c", "1.5"],
    ["--base-url", "http://maas.example"], ["--base-url", "https://test:pass@maas.example"],
    ["--base-url", "https://maas.example", "--port", "80"],
    ["--base-url", "https://gateway.example/v1?key=hidden"], ["--base-url", "https://gateway.example/v1#tag"],
    ["--base-url", "https://gateway.example/v1/responses"], ["--base-url", "https://gateway.example/../v1"],
    ["--base-url", "https://gateway.example:99999/v1"], ["--base-url", "https://gateway.example/chat/completions"],
    ["--base-url", "https://gateway.example/%2e/v1"], ["--base-url", "http://gateway.example/v1"],
    ["--model", ""], ["--model", "bad name"],
])
def test_invalid_options(monkeypatch, args):
    monkeypatch.setattr(soak.sys, "argv", ["soak_chat.py", *args])
    monkeypatch.setattr(soak, "load_windows", lambda _: pytest.fail("invalid options reached input"))
    with pytest.raises(SystemExit) as exc:
        soak.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("base,path", [
    ("https://maas.example", "/maas/v1"),
    ("https://maas.example/maas/v1/", "/maas/v1"),
    ("http://maas-service:18831", "/maas/v1"),
    ("http://[::1]:8080/v1", "/v1"),
    ("https://gateway.example/v1/", "/v1"),
    ("https://gateway.example/org/test/v1/chat/completions", "/org/test/v1"),
])
def test_chat_base(base, path):
    assert soak.chat_base(base) == "/".join(base.split("/")[:3]) + path


@pytest.mark.parametrize("model", [None, "tenant/qwen4"])
def test_gateway_smoke(monkeypatch, tmp_path, model):
    dest = tmp_path / "out"
    base = "https://gateway.example:8443/team/v1"
    args = ["soak_chat.py", "--base-url", base, "-c", "1", "--smoke", str(dest)]
    if model:
        args.extend(["--model", model])
    expected = model or soak.MODEL
    body = dict(model=soak.INTERNAL_MODEL, messages=[{"content": "原样保留"}], stream=True)
    raw = json.dumps(body).encode()
    monkeypatch.setattr(soak.sys, "argv", args)
    monkeypatch.setattr(soak.sys, "stdin", io.StringIO("test-key"))
    monkeypatch.setattr(soak, "load_windows", lambda _: [(1, raw, 60)])
    monkeypatch.setattr(soak.signal, "signal", lambda *_: None)

    def respond(request, timeout):
        assert request.full_url == base + "/chat/completions"
        assert request.get_method() == "POST" and request.get_header("Authorization") == "Bearer test-key"
        assert json.loads(request.data) == dict(body, model=expected)
        frames = [dict(model=expected, choices=[dict(delta=dict(content="!"), finish_reason="stop")]),
                  dict(model=expected, choices=[], usage=dict(prompt_tokens=10, completion_tokens=1))]
        stream = io.BytesIO(b"".join(b"data: " + json.dumps(f).encode() + b"\n\n" for f in frames)
                            + b"data: [DONE]\n\n")
        stream.status, stream.headers = 200, {}
        return stream

    monkeypatch.setattr(soak, "build_opener", lambda *_: SimpleNamespace(open=respond))
    soak.main()
    plan = json.loads((dest / "plan.json").read_text())
    assert plan["sha256"] == hashlib.sha256(raw).hexdigest() and plan["model"] == expected
    html = (dest / "report.html").read_text(encoding="utf-8")
    assert "Gateway Chat" in html and expected in html and "短测完成" in html
    for file in dest.iterdir():
        text = file.read_text(encoding="utf-8")
        assert "gateway.example" not in text and "test-key" not in text


@pytest.mark.parametrize("options,seconds", [
    ([], 43200), (["-d", "90"], 90), (["--duration", "30s"], 30),
    (["--duration", "90m"], 5400), (["-d", "2h"], 7200),
])
def test_cli_concurrency_and_endpoint(monkeypatch, tmp_path, options, seconds):
    dest = tmp_path / "run"
    monkeypatch.setattr(soak.sys, "argv", ["soak_chat.py", "--concurrency", "3", "--base-url",
                                           "https://maas.example/", "--run", str(dest), *options])
    monkeypatch.setattr(soak.sys, "stdin", io.StringIO("test-key"))
    monkeypatch.setattr(soak, "load_windows", lambda _: WINDOWS)
    monkeypatch.setattr(soak.signal, "signal", lambda *_: None)
    clock = SimpleNamespace(now=0)
    clock.time = clock.monotonic = lambda: clock.now
    monkeypatch.setattr(soak, "time", clock)
    group = threading.Barrier(3, action=lambda: setattr(clock, "now", clock.now + seconds / 2), timeout=3)

    def post(endpoint, key, raw, row, start, expected_model):
        assert endpoint == "https://maas.example/maas/v1/chat/completions"
        assert raw == b"payload" and expected_model == soak.MODEL
        assert key == "test-key"
        group.wait()
        row.update(first_s=1, input_tokens=10, output_tokens=1)

    monkeypatch.setattr(soak, "post", post)
    soak.main()
    plan = json.loads((dest / "plan.json").read_text())
    assert plan["concurrency"] == 3 and plan["duration_s"] == seconds
    assert json.loads((dest / "warmup.json").read_text())["passed"] == 3
    formal = json.loads((dest / "formal.json").read_text())
    assert formal["passed"] == 6 and formal["elapsed_s"] == seconds
    assert sum(h["elapsed_s"] for h in formal["by_start_hour"]) == seconds
    html = (dest / "report.html").read_text(encoding="utf-8")
    assert "正式压测完成" in html and "100.00%" in html
    assert html.count("第 ") == len(formal["by_start_hour"])
    assert "test-key" not in html and "maas.example" not in html


@pytest.mark.parametrize("mode,fail_at,title", [
    ("--smoke", None, "短测完成"), ("--run", 1, "预热提前停止"), ("--run", 2, "正式压测提前停止"),
])
def test_short_and_interrupted_reports(monkeypatch, tmp_path, mode, fail_at, title):
    dest = tmp_path / "out"
    monkeypatch.setattr(soak.sys, "argv", ["soak_chat.py", "-c", "1", mode, str(dest)])
    monkeypatch.setattr(soak.sys, "stdin", io.StringIO("test-key"))
    monkeypatch.setattr(soak, "load_windows", lambda _: WINDOWS)
    monkeypatch.setattr(soak.signal, "signal", lambda *_: None)
    calls = 0

    def post(endpoint, key, raw, row, start, expected_model):
        nonlocal calls
        assert endpoint == "http://127.0.0.1:18830/maas/v1/chat/completions"
        calls += 1
        row.update(request_id="private-id", input_tokens=100, output_tokens=0)
        if calls == fail_at:
            row["http"] = 429
            return "http_error"

    monkeypatch.setattr(soak, "post", post)
    if fail_at:
        with pytest.raises(SystemExit):
            soak.main()
    else:
        soak.main()
    html = (dest / "report.html").read_text(encoding="utf-8")
    assert title in html and "private-id" not in html and "test-key" not in html
    assert ("HTTP 429" in html) == bool(fail_at)
    assert ("正式压测尚未开始" in html) == (fail_at == 1)
    assert ("第 1 小时" in html) == (fail_at == 2)
