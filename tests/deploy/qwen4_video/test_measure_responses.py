"""Offline checks for the serial 5070 replay. See README.md for the dataset and commands."""
import hashlib
import json
from unittest.mock import MagicMock

import pytest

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
