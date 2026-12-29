"""Offline tests for the dual-client D2 replay. No model or NFS access."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

import soak_d2


class ReplayTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "batch"
        self.items = [(i, b"", {}) for i in range(1, 69)]

    def run_batch(self, count=None):
        pair = Barrier(2, timeout=5)

        def complete(client, url, payload, schema, row):
            if row["index"] < 2 and count != 1:
                pair.wait()
            row.update(status="completed", input_tokens=46004, output_tokens=800, client_s=1.0)

        with patch.object(soak_d2, "request", complete), patch.object(soak_d2, "read_bytes", return_value=0):
            soak_d2.replay(self.items, "", "", self.dest, 0, count=count)
        rows = [json.loads(line) for line in (self.dest / "metrics.jsonl").read_text().splitlines()]
        meta = json.loads((self.dest / "end.json").read_text())
        self.assertEqual(meta["issued"], len(rows))
        self.assertFalse(meta["stopped"])
        if len(rows) > 1:
            self.assertEqual({row["worker"] for row in rows}, {1, 2})
        return [r["window"] for r in sorted(rows, key=lambda row: row["index"])]

    def test_count_shared_between_clients(self):
        self.assertEqual(self.run_batch(10), list(range(1, 11)))

    def test_one_request(self):
        self.assertEqual(self.run_batch(1), [1])

    def test_default_warmup(self):
        self.assertEqual(self.run_batch(), [9, 40, 44])

    def test_reject_repetition_and_conflicting_modes(self):
        for seconds, count in [(0, 0), (0, 69), (1, 5)]:
            with self.assertRaises(ValueError):
                soak_d2.replay(self.items, "", "", self.dest, seconds, count=count)
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
