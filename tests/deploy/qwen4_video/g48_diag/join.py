"""Join Basalt v0.11 G48-A observations, soak_d2 client records and NFS completions."""

import argparse
import csv
import json
import re
from collections import defaultdict
from pathlib import Path

START = 155189248
BLOB = 1769488
PAGE = 4096
GROW = re.compile(r"elastic KV: (\d+) cells backed \(\+(\d+) MiB\), the expert cache (\d+) -> (\d+) slots")
LEND = re.compile(r"a read lends cache slots for a part of 46003 tokens \(chunk (\d+)\)")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def extract(lines, start, stop):
    tables, reads, growth, prompts = [], [], [], []
    for seq, line in enumerate(lines, 1):
        tag, number, tap, kind, raw = line.split(" ", 4)
        require(tag == "D48" and int(number) == seq, f"diagnostic gap at {seq}")
        at = int(tap) - start
        if kind == "L" and 0 <= at <= stop:
            if m := GROW.search(raw):
                cells, mib, before, after = map(int, m.groups())
                growth.append(dict(tap_us=at, cells=cells, add_mib=mib, before=before,
                                   after=after, removed=before-after, prefill=""))
            if m := LEND.search(raw):
                prompts.append((at, int(m[1])))
        if kind in ("T", "R"):
            data = list(map(int, raw.split()))
            if 0 <= data[0]-start <= stop:
                (tables if kind == "T" else reads).append(data)
    return tables, reads, growth, prompts


def loans(tables, prompts, growth, start, boundary):
    # The tap can flush native log lines after the corresponding table update.
    # Match in order and check the time gap. Verify the exact inverse on return.
    result = {}
    kv = [g for g in growth if g["cells"] == 46236]
    require(len(prompts) == len(kv), "incomplete prompt KV log")
    for i, (at, chunk) in enumerate(prompts, 1):
        candidates = [j for j, t in enumerate(tables)
                      if abs(t[0]-start-at) < 200000 and t[6] > 700 and t[7] == 0]
        require(len(candidates) == 1, f"ambiguous loan {i}")
        j = candidates[0]
        ts, serial, before, low, old_count, count, n, added, lo, hi = tables[j]
        require((old_count, count, n, lo, hi) == (before, low, before-low, low, before-1),
                f"not a dense suffix at {serial}")
        end, back, a, b, ac, bc, deleted, restored, *_ = tables[j+1]
        require((back, a, b, ac, bc, deleted, restored) ==
                (serial+1, low, before, low, before, 0, n), f"return at {serial}")
        g = kv[i-1]
        require(abs(g["tap_us"]-at) < 200000, f"KV and loan diverge at {serial}")
        g["prefill"] = i
        result[serial] = dict(prefill=i, table=serial, start_us=ts-start, return_us=end-start,
                              chunk=chunk, kv_after=g["after"], slots=before, borrowed=n,
                              first_slot=low, boundary=boundary, outside=max(0, boundary-low))
    return result


def experts(events, reads, start):
    groups = defaultdict(list)
    for t, end, table, low, flat, current, last, size in reads:
        e = events[table]
        require(e["start_us"] <= t-start <= end-start <= e["return_us"], f"read outside {table}")
        require((current, low, size) == (-1, e["first_slot"], BLOB), f"invalid read {table}")
        groups[table, last, flat].append((t-start, end-start))
    rows = []
    for (table, slot, flat), calls in sorted(groups.items()):
        e = events[table]
        calls.sort()
        rows.append(dict(prefill=e["prefill"], table=table, last_slot=slot, flat_id=flat,
                         layer=flat//256, expert=flat%256, offset=START+flat*BLOB,
                         calls=len(calls), first_us=calls[0][0], first_end_us=calls[0][1],
                         last_end_us=calls[-1][1], start_page_reads=0))
    return rows


def nfs(lines, events, missing, mono):
    # Keep all overlapping IDs, including reads crossing into an adjacent blob.
    # Do not count the same NFS completion twice. A read-ahead can extend past a blob.
    result = []
    for line in lines:
        if not line[:1].isdigit():
            continue
        ns, off, n = map(int, line.split())
        us = round((ns-mono)/1000)
        candidates = [e for e in events.values() if e["start_us"]-100000 <= us <= e["return_us"]+100000]
        require(len(candidates) == 1, f"ambiguous NFS completion {ns}")
        e = candidates[0]
        rows = [r for r in missing if r["table"] == e["table"]]
        starts, overlaps = [], []
        for r in rows:
            if off == r["offset"]//PAGE*PAGE:
                r["start_page_reads"] += 1
                starts.append(r["flat_id"])
            if off+n > r["offset"] and off < r["offset"]+BLOB:
                overlaps.append(r["flat_id"])
        result.append(dict(prefill=e["prefill"], table=e["table"], nfs_us=us, offset=off,
                           length=n, start_id="|".join(map(str, starts)),
                           overlaps="|".join(map(str, overlaps))))
    # Coalesce adjacent or overlapping byte ranges *within* each loan. This
    # links readahead completions without assigning their bytes to a single ID.
    group = 0
    last_table = end = -1
    ids = defaultdict(set)
    for row in sorted(result, key=lambda r: (r["table"], r["offset"])):
        if row["table"] != last_table or row["offset"] > end:
            group += 1
            last_table = row["table"]
            end = 0
        end = max(end, row["offset"] + row["length"])
        row["range_id"] = group
        ids[group].update(filter(None, row["overlaps"].split("|")))
    for row in result:
        row["range_experts"] = "|".join(sorted(ids[row["range_id"]], key=int))
    return sorted(result, key=lambda r: r["nfs_us"])


def save(prefix, suffix, rows):
    if not rows:
        return
    with Path(f"{prefix}-{suffix}.csv").open("x", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", type=Path, help="soak_d2 run directory with sibling .read and .sum")
    parser.add_argument("diag", type=Path, help="numbered D48 lines starting at 1")
    parser.add_argument("prefix", help="new output file prefix")
    args = parser.parse_args()
    run = args.phase
    meta = json.loads((run/"end.json").read_text())
    start = round(meta["start_wall"]*1e6)
    stop = round(meta["end_wall"]*1e6)-start
    mono = round(meta["start_mono"]*1e9)
    log = args.diag.read_text()
    require(log.count(" INIT ") == 1 and re.search(r" INIT \d+ \d+ 0 0$", log, re.M), "initialization")
    slots = int(re.search(r"(\d+) in the GPU cache; adaptive swaps", log)[1])
    backed, budget = map(int, re.search(r"(\d+) of the prompt path's (\d+) lendable slots", log).groups())
    require(backed == budget, "partial startup coverage")
    tables, reads, growth, prompts = extract(log.splitlines(), start, stop)
    events = loans(tables, prompts, growth, start, slots-backed)
    missing = experts(events, reads, start)
    network = nfs(run.with_suffix(".read").read_text().splitlines(), events, missing, mono)
    total = int(re.search(r"@target: (\d+)", run.with_suffix(".sum").read_text())[1])
    require(sum(r["length"] for r in network) == total, "NFS counters disagree")
    clients = sorted((json.loads(s) for s in (run/"metrics.jsonl").read_text().splitlines()),
                     key=lambda r: r["begin"]+r["first_s"])
    require(len(events) == meta["issued"] == len(clients), "loan count")
    # Every first response must fall between its own return and the next one,
    # allowing 100 ms across hosts. Vision may start before the response arrives.
    previous_first = -1
    for e, c in zip(events.values(), clients):
        rows = [r for r in missing if r["table"] == e["table"]]
        net = [r for r in network if r["table"] == e["table"]]
        delay = round((c["begin"]+c["first_s"])*1e6)-start-e["return_us"]
        require(c["begin"]*1e6-start < e["start_us"] and delay >= -100000
                and previous_first < e["return_us"]-100000,
                f"client association at {e['table']}")
        previous_first = e["return_us"] + delay
        e.update(client_index=c["index"], window=c["window"], first_minus_return_us=delay,
                 missing=len(rows), preads=sum(r["calls"] for r in rows),
                 nfs_events=len(net), nfs_bytes=sum(r["length"] for r in net))
    print(slots, backed, len(growth), len(events), len(missing), len(reads), len(network), total)
    for suffix, rows in [("kv", growth), ("loans", list(events.values())),
                         ("experts", missing), ("nfs", network)]:
        save(args.prefix, suffix, rows)


if __name__ == "__main__":
    main()
