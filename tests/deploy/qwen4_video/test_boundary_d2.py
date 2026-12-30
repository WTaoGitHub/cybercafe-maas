"""Offline checks for the single-client mixed G48 replay."""
import json
from unittest.mock import Mock

import pytest

import boundary_d2 as replay


def test_single_mixed_cycle(tmp_path, monkeypatch):
    monkeypatch.setattr(replay, "verify_150", Mock())
    monkeypatch.setattr(replay, "inputs", Mock(return_value=[]))
    monkeypatch.setattr(replay, "payload", Mock(return_value=(2, b"", {})))
    clock = Mock()
    clock.monotonic.side_effect = [0] * (len(replay.MIX) + 1) + [1]
    monkeypatch.setattr(replay, "time", clock)

    def complete(client, endpoint, data, schema, row):
        row.update(status="completed", input_tokens=row["target"], output_tokens=1, client_s=0.1)

    monkeypatch.setattr(replay, "request", complete)
    dest = tmp_path / "mixed"
    replay.run(None, None, "model", "", "", dest, "mixed", seconds=1, workers=1)
    rows = [json.loads(line) for line in (dest / "metrics.jsonl").read_text().splitlines()]
    assert {r["worker"] for r in rows} == {1}
    assert tuple(r["input_tokens"] for r in rows) == replay.MIX


@pytest.mark.parametrize("mode,workers", [("pairs", 1), ("calibrate", 2), ("mixed", 3)])
def test_invalid_concurrency(mode, workers, tmp_path):
    with pytest.raises(ValueError, match="one client"):
        replay.run(None, None, "model", "", "", tmp_path / "out", mode, workers=workers)
