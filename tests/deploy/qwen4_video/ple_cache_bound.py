"""Conservative eviction candidates for Basalt v0.11.0 direct PLE reads.

Use a single cold process, the complete per-client NFS trace and the exact
table layout. See README.md. Counts are not measured row hits or evictions.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

PAGE = 4096
WAYS = 8
U64 = (1 << 64) - 1


def bucket(row, sets):
    # src/ngram/ple_reader.cpp, RowCache::touch (unsigned 64-bit product).
    x = (row * 0x9E3779B97F4A7C15) & U64
    return (x ^ (x >> 29)) % sets


def page_counts(lines, start, length):
    counts = Counter()
    for line in lines:
        fields = line.split()
        if not fields or fields[0] == "READY" or fields[0].startswith("@"):
            continue
        if len(fields) not in (3, 4):
            raise ValueError("Expected end_ns offset bytes [start_ns]")
        _, offset, size = map(int, fields[:3])
        if offset >= start + length or offset + size <= start:
            continue
        if size != PAGE or offset % PAGE:
            raise ValueError("Expected one aligned 4 KiB page per PLE event")
        counts[offset] += 1
    if not counts:
        raise ValueError("No PLE pages captured")
    return counts


def estimate(counts, start, length, width, capacity):
    if min(length, width, capacity) <= 0 or length % width or capacity % WAYS:
        raise ValueError("Invalid PLE dimensions or cache capacity")
    sets = capacity // WAYS
    occupancy = bytearray(sets)
    ranges = []
    end = start + length
    previous = 0
    candidates = 0
    for offset in sorted(counts):
        first = (max(offset, start) - start) // width
        last = (min(offset + PAGE, end) - start + width - 1) // width
        ranges.append((offset, first, last))
        # Count a row crossing a page boundary only once.
        lower = max(previous, first)
        candidates += last - lower
        for row in range(lower, last):
            slot = bucket(row, sets)
            if occupancy[slot] <= WAYS:
                occupancy[slot] += 1
        previous = last

    # Overestimate conflicts: even an unrequested row anywhere in a fetched
    # page can mark a set full. Include sets that filled after a repeated read.
    possible = sum(counts[o] - 1 for o, a, b in ranges if counts[o] > 1
                   and any(occupancy[bucket(row, sets)] > WAYS for row in range(a, b)))
    return dict(cache_rows=capacity, reads=sum(counts.values()), pages=len(counts),
                candidate_rows=candidates, possible_overflow_sets=occupancy.count(WAYS + 1),
                possible_eviction_reads=possible)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--length", type=int, required=True)
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--rows", type=int, required=True)
    args = parser.parse_args()
    with args.events.open() as stream:
        pages = page_counts(stream, args.start, args.length)
    print(json.dumps(estimate(pages, args.start, args.length, args.width, args.rows)))
