"""GPUStack 2.3.1 owned model routes. Preview unless --apply is explicit."""
import argparse
import json
from pathlib import Path
import time

from apply import client, items, reconcile


def scan(api, args, changed=None):
    if api("/version")["version"] not in ("2.3.1", "v2.3.1"):
        raise ValueError("Expected GPUStack 2.3.1")
    restore = json.loads(args.restore.read_text()) if args.restore else None
    ids = [restore["after"]["id"]] if restore else [
        r["id"] for r in items(api, "model-routes") if r["owner_principal_id"] == args.owner
        and (changed is None or r["id"] == changed)]
    review = False
    for rid in ids:
        if rid in args.exclude:
            print(rid, "excluded", flush=True)
            continue
        try:
            action = reconcile(api, rid, args.owner, apply=args.apply,
                               backups=args.route_backups, restore=restore)
            print(rid, action, flush=True)
        except ValueError as exc:
            print(rid, "review", str(exc), flush=True)
            review = True
    return review


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", required=True)
    p.add_argument("--key-file", type=Path, required=True)
    p.add_argument("--owner", type=int, required=True)
    p.add_argument("--exclude", type=int, action="append", default=[])
    p.add_argument("--route-backups", type=Path)
    p.add_argument("--apply", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true")
    mode.add_argument("--restore", type=Path)
    args = p.parse_args()
    if args.apply and not args.route_backups:
        p.error("--apply requires --route-backups")
    api = client(args.url, args.key_file)
    review = scan(api, args)
    if not args.watch:
        return int(review)
    while True:
        deadline = time.monotonic() + 60
        try:
            with api("/v2/model-routes?watch=true", stream=True) as events:
                for line in events:
                    if time.monotonic() >= deadline:
                        break
                    if line.strip() and not line.startswith(b":"):
                        data = json.loads(line).get("data") or {}
                        if data.get("owner_principal_id") == args.owner:
                            scan(api, args, changed=data["id"])
        except (OSError, RuntimeError) as exc:
            print("watch interrupted", type(exc).__name__, flush=True)
        time.sleep(2)
        scan(api, args)


if __name__ == "__main__":
    raise SystemExit(main())
