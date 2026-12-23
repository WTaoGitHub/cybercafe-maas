"""Aggregate completed --recovery-probe runs. See results/e18-phase4/RECOVERY.md."""
from bisect import bisect_left
import json
import math
from pathlib import Path
from statistics import fmean
import sys


def read(path):
    return json.loads(path.read_text())


def ms(value):
    return round(value * 1000, 4)


def distribution(values):
    ordered = sorted(values)
    return [ms(ordered[math.ceil(len(ordered) * p) - 1]) for p in (.5, .95, .99, 1)]


def profile(directory):
    s = read(directory / "summary.json")
    mode = s["probe"]
    assert mode in ("base", "full", "drain", "noqueue")
    assert s["all_fresh"] and not s["unknown"] and s["usage"] == s["total_sync"] + s["total_async"]
    assert all(code == 0 or (role in ("api", "gateway") and code == -15)
               for role, code in s["exit"].items())
    assert all(count == 8 for count, _ in s["slots"])
    phases = s["phases"]
    left = s["profile_start"] + phases["steady"]["seconds"] + phases["burst"]["seconds"]
    right = left + phases["recovery"]["seconds"]
    result = dict(mode=mode, receipts=s["usage"], drain_s=s["drain_ready_s"],
                  burst_429=phases["burst"]["sync"]["status"].get("429", 0),
                  recovery_429=phases["recovery"]["sync"]["status"].get("429", 0),
                  burst_rps=s["burst_window"]["success_rps"], writers={})
    api = []
    if mode != "base":
        for role in ("api", "executor", "observer"):
            samples = read(directory / (role + "-writer.json"))
            counts = s["log_counts"][role]
            assert counts["lost"] == 0
            assert sum(counts.values()) == (len(samples) if mode == "full" else 0) + int(role == "executor")
            assert all((row[4] == 0) == (mode == "noqueue") for row in samples)
            if mode != "full":
                assert all(row[2] == row[3] == 0 for row in samples)
            if role == "api" and mode == "full":
                api = samples
            window = [row for row in samples if left <= row[0] < right]
            writer = {"events": len(window)}
            for i, key in enumerate(("queue", "encode", "write", "output", "cpu"), start=1):
                if mode == "noqueue" or (mode == "drain" and key in ("encode", "write")):
                    continue
                values = [row[i] for row in window]
                writer[key] = dict(ms=distribution(values), total=ms(sum(values)))
            result["writers"][role] = writer

    # Each process has one sequential writer. Include an output crossing the left edge.
    def overlap(start, end):
        i = max(0, bisect_left(api, [start]) - 1)
        duration = 0.
        while i < len(api) and api[i][0] < end:
            at, _, _, _, wall, _ = api[i]
            duration += max(0., min(end, at + wall) - max(start, at))
            i += 1
        return duration

    requests = read(directory / "requests.json")
    assert len(requests) == s["total_async"] + s["polls"]
    for kind in ("submit", "poll"):
        rows = []
        before, after = [], []
        for r in requests:
            start = r["client_start"]
            if r["endpoint"] != kind or not left <= start < right:
                continue
            execute = r["transaction"] - r["connect"] - r["exit"]
            wait = r["dispatch"] + r["resume"]
            assert 0 <= r["maintenance"] <= r["sql"] <= execute
            api_time = r["end"] - r["start"]
            assert r["transaction"] + wait <= api_time
            row = {k:r[k] for k in ("elapsed", "connect", "sql", "maintenance", "exit", "dispatch", "resume")}
            # Response delivery can overlap ASGI teardown. Keep the signed difference.
            row.update(execute=execute, wait=wait, api_other=api_time - r["transaction"] - wait,
                       client_difference=r["elapsed"] - api_time)
            if api:
                row["writer_overlap"] = overlap(start, start + r["elapsed"])
            (before if start - left < result["drain_s"] else after).append(r["elapsed"])
            rows.append(row)
        rows.sort(key=lambda x: x["elapsed"])
        tail = rows[-math.ceil(.05 * len(rows)):]
        q = {k:distribution(row[k] for row in rows) for k in rows[0]}
        expected = (phases["recovery"]["async"]["elapsed"] if kind == "submit"
                    else s["polling_by_start"]["recovery"])
        assert all(abs(x - expected[p]) < .0051 for x, p in zip(q["elapsed"], ("p50", "p95", "p99", "max")))
        result[kind] = dict(n=len(rows), ms=q, slow_n=len(tail),
                            before_n=len(before), before_ms=distribution(before), after_ms=distribution(after),
                            slow_mean={k:ms(fmean(t[k] for t in tail)) for k in rows[0]},
                            longest={k:ms(v) for k, v in rows[-1].items()})
    return result


if __name__ == "__main__":
    if not __debug__ or not sys.argv[1:]:
        raise SystemExit("Use python without -O and supply completed run directories in order")
    print(json.dumps([profile(Path(p)) for p in sys.argv[1:]], allow_nan=False))
