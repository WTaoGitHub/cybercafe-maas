"""Render the worker gateway into a new, privately managed configuration directory."""

import argparse
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path


LISTENERS = (
    "ordinary.http.conf",
    "ordinary.stream.conf",
    "diskless.http.conf",
    "diskless.stream.conf",
    "registry.http.conf",
)
CLIENTS = ("ordinary-http", "ordinary-stream", "diskless-stream")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--worker-address", required=True, type=IPv4Address)
    for name in CLIENTS:
        parser.add_argument(f"--{name}-clients", required=True, action="append", type=IPv4Network)
    args = parser.parse_args()

    if args.worker_address.is_unspecified or args.worker_address == IPv4Address("127.0.0.1"):
        parser.error("the worker listener requires a separate, specific address")
    for name in CLIENTS:
        if any(network.prefixlen == 0 for network in getattr(args, name.replace("-", "_") + "_clients")):
            parser.error("a worker client network cannot allow all sources")

    source = Path(__file__).resolve().parent
    args.output.mkdir(mode=0o700)
    available = args.output / "available"
    available.mkdir()
    (args.output / "enabled").mkdir()
    (args.output / "nginx.conf").write_text((source / "nginx.conf").read_text())
    for name in LISTENERS:
        template = (source / name).read_text()
        (available / name).write_text(template.replace("@WORKER_ADDRESS@", str(args.worker_address)))
    for name in CLIENTS:
        networks = getattr(args, name.replace("-", "_") + "_clients")
        (args.output / f"{name}-clients.conf").write_text("".join(f"allow {net};\n" for net in networks))


if __name__ == "__main__":
    main()
