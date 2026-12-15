"""Measure byte overlap in the experts section of a Basalt v2 pack. See README.md."""
import argparse
import json
from pathlib import Path
import struct


def expert_range(pack):
    with pack.open("rb") as f:
        magic, version, count, size = struct.unpack("<8sIIQ40x", f.read(64))
        if magic != b"BASALTMF" or version != 2 or pack.stat().st_size != size or not 1 <= count <= 511:
            raise ValueError("Invalid Basalt v2 header")
        sections = [struct.unpack("<64sQQ48x", f.read(128)) for _ in range(count)]
    (start, length), = [(o, n) for name, o, n in sections if name.rstrip(b"\0") == b"experts"]
    if not length or start < 65536 or start + length > size:
        raise ValueError("Invalid experts section")
    return start, start + length


def summarize(events, start, end):
    """Intersect each read with [start, end) and count overlapping bytes with multiplicity."""
    intervals = []
    file_bytes = 0
    for offset, length in events:
        if offset < 0 or length <= 0:
            raise ValueError("Invalid read")
        file_bytes += length
        left, right = max(offset, start), min(offset + length, end)
        if left < right:
            intervals.append((left, right))
    total = unique = 0
    cursor = start
    for left, right in sorted(intervals):
        total += right - left
        unique += max(0, right - max(cursor, left))
        cursor = max(cursor, right)
    return dict(file_bytes=file_bytes, expert_bytes=total, unique_bytes=unique, repeated_bytes=total-unique)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("pack", type=Path)
    p.add_argument("batch", type=Path, help="measure_concurrent output directory")
    p.add_argument("events", type=Path, help="Filtered monotonic_ns offset length triples")
    p.add_argument("clock", type=Path, help="Two [monotonic_ns, time_ns] pairs bracketing the capture")
    args = p.parse_args()
    info = json.loads((args.batch / "batch.json").read_text())
    rows = [json.loads(line) for line in (args.batch / "metrics.jsonl").read_text().splitlines()]
    if not rows or info["failed"] or info["completed"] != len(rows):
        p.error("Incomplete batch")
    (m0, w0), (m1, w1) = json.loads(args.clock.read_text())
    first = round(min(r["begin"] for r in rows) * 1e9)
    last = round(max(r["end"] for r in rows) * 1e9)
    if not (m0 < m1 and w0 <= first < last <= w1):
        p.error("Trace did not bracket batch")
    if abs((m1-m0) - (w1-w0)) > 10_000_000:
        p.error("Clock offset changed by more than 10 ms")

    def reads():
        with args.events.open() as events:
            if events.readline().strip() != "READY":
                p.error("Missing probe startup marker")
            for line in events:
                if not line.strip():
                    continue
                t, off, length = map(int, line.split())
                wall = w0 + (t-m0) * (w1-w0) // (m1-m0)
                if first <= wall <= last:
                    yield off, length

    result = summarize(reads(), *expert_range(args.pack))
    if result["file_bytes"] > info["nfs_bytes"]:
        p.error("File reads exceed NFS server total, check timing and units")
    print(json.dumps(dict(result, server_bytes=info["nfs_bytes"])))


if __name__ == "__main__":
    main()
