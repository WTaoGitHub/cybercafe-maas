"""Join G48-B/C/D D48 observations with client metrics and NFS completions."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from join import experts, extract, nfs, require, save

LEND = re.compile(r"^D48 \d+ (\d+) L a read lends cache slots for a part of (\d+) tokens \(chunk (\d+)\)", re.M)


def match_loans(log, start, stop, clients, elastic, staged=False):
    # Unbacked planned slots must not be counted as RAM copies.
    slots = int(re.search(r"(\d+) in the GPU cache; adaptive swaps", log)[1])
    backed, planned = map(int, re.search(r"(\d+) of the prompt path's (\d+) lendable slots", log).groups())
    require(0 < backed <= planned < slots, "unexpected backup counts")
    require(log.count(" INIT ") == 1 and re.search(r" INIT \d+ \d+ 0 0$", log, re.M), "observer")
    tables, reads, growth, _ = extract(log.splitlines(), start, stop)
    require(elastic or not growth, "elastic KV growth in a fixed-KV test")
    prompts = [(int(t)-start, int(tokens), int(chunk)) for t, tokens, chunk in LEND.findall(log)
               if 0 <= int(t)-start <= stop]
    require(prompts and (clients is None or len(prompts) == len(clients)), "loan count")
    # Native logs distinguish prefill from vision. The upload sequence independently
    # verifies the removed suffix and its restoration, including for smaller chunks.
    events = {}
    previous_first = -1
    for i, (tap, tokens, chunk) in enumerate(prompts, 1):
        indices = [j for j, t in enumerate(tables)
                   if abs(t[0]-start-tap) < 200000 and t[6] > 700 and t[7] == 0]
        require(len(indices) == 1, f"ambiguous loan {i}")
        j = indices[0]
        ts, serial, before, low, old_count, count, removed, added, lo, hi = tables[j]
        require(before == slots or (elastic and before < slots), f"unexpected capacity at {serial}")
        require(serial not in events and (old_count, count, removed, lo, hi) ==
                (before, low, before-low, low, before-1), f"unexpected suffix at {serial}")
        end, back, a, b, ac, bc, deleted, restored, *_ = tables[j+1]
        if staged:
            # With one active request Basalt can refill the suffix in several
            # uploads. End the read interval at the first addition, before decode.
            require((back, a, ac, deleted) == (serial+1, low, low, 0)
                    and 0 < restored <= removed and low+restored == bc <= b <= before,
                    f"first restore at {serial}")
        else:
            require((back, a, b, ac, bc, deleted, restored) ==
                    (serial+1, low, before, low, before, 0, removed), f"return at {serial}")
        if elastic:
            # Apply only to this benchmark: every prefill follows a KV grow.
            # Generation can also grow KV, so require a close time and cell count.
            near = [g for g in growth if abs(g["tap_us"]-tap) < 200000
                    and tokens <= g["cells"] <= tokens + 512]
            require(len(near) == 1 and near[0]["prefill"] == "", f"KV pairing at {serial}")
            near[0]["prefill"] = i
        win = delay = index = ""
        if clients is not None:
            c = clients[i-1]
            index = c["index"]
            win = c.get("window", index+1)
            first = round((c["begin"]+c["first_s"])*1e6)-start
            delay = first-(end-start)
            require(c["begin"]*1e6 < ts and delay >= -100000 and previous_first < end-start-100000
                    and c["input_tokens"] == tokens+1, f"client mismatch at {serial}")
            previous_first = first
        events[serial] = dict(prefill=i, table=serial, start_us=ts-start, return_us=end-start,
                              tokens=tokens, chunk=chunk, slots=before, borrowed=removed, first_slot=low,
                              planned_boundary=slots-planned, backed_boundary=slots-backed,
                              outside_plan=max(0, slots-planned-low), outside_ram=max(0, slots-backed-low),
                              client_index=index, window=win, first_minus_return_us=delay)
        if staged:
            events[serial]["first_restored"] = restored
    return events, experts(events, reads, start), growth


def phase(root, label, log, delta, elastic, staged=False):
    run = root / label
    start = round(float(run.with_suffix(".start").read_text())*1e6)
    stop = round(float(run.with_suffix(".end").read_text())*1e6)-start
    clients = None
    if label != "edge":
        clients = sorted((json.loads(s) for s in (run/"metrics.jsonl").read_text().splitlines()),
                         key=lambda r: r["begin"]+r["first_s"])
    events, missing, growth = match_loans(log, start, stop, clients, elastic, staged)
    # Adjacent loans can overlap in the cross-host timing tolerance. Only loans
    # with observed pread calls are candidates. Keep every NFS row and fail if
    # its time or its contiguous file range cannot be matched.
    tables = {m["table"] for m in missing}
    candidates = {k: v for k, v in events.items() if k in tables}
    network = nfs(run.with_suffix(".read").read_text().splitlines(), candidates, missing, start*1000-delta)
    require(all(r["range_experts"] for r in network), "NFS range without a matching file read")
    total = int(re.search(r"@target: (\d+)", run.with_suffix(".sum").read_text())[1])
    require(sum(r["length"] for r in network) == total, "NFS counters disagree")
    for e in events.values():
        rows = [r for r in missing if r["table"] == e["table"]]
        net = [r for r in network if r["table"] == e["table"]]
        e.update(missing=len(rows), preads=sum(r["calls"] for r in rows),
                 nfs_events=len(net), nfs_bytes=sum(r["length"] for r in net))
        if staged:
            e["first_restore_us"] = e.pop("return_us")
            e["first_minus_restore_us"] = e.pop("first_minus_return_us")
    print(label, len(events), "outside RAM", Counter(e["outside_ram"] for e in events.values()),
          "missing", len(missing), "network", len(network), total)
    return list(events.values()), missing, network, growth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elastic-kv", action="store_true", help="allow varying expert cache capacity (G48-D)")
    parser.add_argument("--staged-return", action="store_true", help="end each loan at first refill (S1)")
    parser.add_argument("root", type=Path)
    parser.add_argument("prefix")
    parser.add_argument("labels", nargs="+")
    args = parser.parse_args()
    log = (args.root/"diag").read_text()
    wall, mono = map(int, (args.root/"clock").read_text().splitlines()[0].split())
    result = [[], [], [], []]
    for label in args.labels:
        for rows, data in zip(result, phase(args.root, label, log, wall-mono, args.elastic_kv, args.staged_return)):
            rows.extend(dict(phase=label, **r) for r in data)
    for suffix, rows in zip(("loans", "experts", "nfs", "kv"), result):
        save(args.prefix, suffix, rows)


if __name__ == "__main__":
    main()
