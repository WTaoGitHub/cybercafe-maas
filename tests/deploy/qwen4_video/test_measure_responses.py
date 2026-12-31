"""Offline checks for the Qwen4 replays. See README.md for the dataset and commands."""
import hashlib
import json
from threading import Barrier
from unittest.mock import MagicMock

import pytest

import measure_concurrent as concurrent
import measure_responses as replay


def test_fixed_batch_checks_all_files_in_numeric_order(tmp_path, monkeypatch):
    payloads = [str(i).encode() for i in range(150)]
    for i, raw in enumerate(payloads):
        (tmp_path / f"{i}.json").write_bytes(raw)
    hashes = "".join(hashlib.sha256(raw).hexdigest() for raw in payloads)
    monkeypatch.setattr(replay, "INPUTS_150_SHA256", hashlib.sha256(hashes.encode()).hexdigest())
    replay.verify_150(tmp_path)
    (tmp_path / "149.json").write_bytes(payloads[0])
    with pytest.raises(ValueError, match="original 150-window"):
        replay.verify_150(tmp_path)


@pytest.mark.parametrize("option,model", [("nvfp4", replay.NVFP4_MODEL), ("blackwell", replay.BLACKWELL_MODEL)])
def test_short_window_requires_batch_and_correct_route(option, model, monkeypatch, tmp_path):
    content = [{"type": "input_text"}] + [{"type": "input_image"}] * 14
    body = {"model": replay.BASE_MODEL, "input": [{"content": content}], "text": {"format": {"schema": {}}}}
    client = MagicMock()
    args = (client, "unused", json.dumps(body), 0, tmp_path)
    with pytest.raises(ValueError, match="60-image"):
        replay.measure(*args, idle=False, **{option: True})
    client.post.assert_not_called()

    monkeypatch.setattr(replay, "read_bytes", lambda: 0)
    response = client.post.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_lines.return_value = [
        b'data: {"type":"response.output_text.delta","delta":"ok"}',
        b'data: {"type":"response.completed","response":{"status":"completed","model":"other"}}',
    ]
    with pytest.raises(RuntimeError, match="Unexpected model"):
        replay.measure(*args, idle=False, full_batch=True, **{option: True})
    assert json.loads(client.post.call_args.kwargs["data"]) == dict(body, model=model)


def test_ud35_keeps_input_and_checks_returned_model(monkeypatch, tmp_path):
    body = dict(model=replay.BASE_MODEL, input=[dict(content=[dict(type="input_text"), dict(type="input_image")])],
                text=dict(format=dict(schema={})))
    client = MagicMock()
    monkeypatch.setattr(replay, "read_bytes", lambda: 0)
    response = client.post.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_lines.return_value = [
        b'data: {"type":"response.output_text.delta","delta":"ok"}',
        b'data: {"type":"response.completed","response":{"status":"completed","model":"other"}}',
    ]
    with pytest.raises(RuntimeError, match="Unexpected model"):
        replay.measure(client, "unused", json.dumps(body), 0, tmp_path, idle=False, ud35=True)
    assert json.loads(client.post.call_args.kwargs["data"]) == dict(body, model=replay.UD35_MODEL)
    with pytest.raises(ValueError, match="only one"):
        concurrent.run(tmp_path, tmp_path, 2, 150, "unused", "unused", ud35=True, nvfp4=True)


def test_concurrent_nvfp4_checks_input_and_counts_overlapping_reads_once(tmp_path, monkeypatch):
    payloads = [str(i).encode() for i in range(150)]
    for i, raw in enumerate(payloads):
        (tmp_path / f"{i}.json").write_bytes(raw)
    output = tmp_path / "batch"
    args = (tmp_path, output, 2, 150, "unused", "unused")
    with pytest.raises(ValueError, match="original 150-window"):
        concurrent.run(*args, nvfp4=True)
    assert not output.exists()

    hashes = "".join(hashlib.sha256(raw).hexdigest() for raw in payloads)
    monkeypatch.setattr(concurrent, "INPUTS_150_SHA256", hashlib.sha256(hashes.encode()).hexdigest())
    monkeypatch.setattr(concurrent, "read_bytes", iter([0, 0, 42, 42]).__next__)
    monkeypatch.setattr(concurrent.time, "sleep", lambda _: None)
    both_started = Barrier(2, timeout=5)

    def fake_measure(client, endpoint, raw, index, folder, *, idle, nvfp4, full_batch, ud35):
        assert not ud35 and nvfp4 and full_batch and not idle and raw == payloads[index]
        if index < 2:
            both_started.wait()
        return dict(index=index, begin=1, end=2, client_s=1, input_tokens=2, output_tokens=1, cached=0,
                    thinking=0, nfs_read_bytes=42, idle_bytes=None, ordered=index != 1)

    monkeypatch.setattr(concurrent, "measure", fake_measure)
    concurrent.run(*args, nvfp4=True)
    batch = json.loads((output / "batch.json").read_text())
    rows = [json.loads(line) for line in (output / "metrics.jsonl").read_text().splitlines()]
    assert sorted(r["index"] for r in rows) == list(range(150))
    assert sum(r["ordered"] for r in rows) == 149
    assert batch["nfs_bytes"] == 42 and all("nfs_read_bytes" not in r for r in rows)
