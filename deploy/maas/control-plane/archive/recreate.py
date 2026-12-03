"""Recreate a stopped historical host-network container from its original archive."""

import argparse
import http.client
import json
import socket
from pathlib import Path
from urllib.parse import urlencode


class DockerConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def recreate(record, name):
    original = record["original"]
    host_config = original["HostConfig"]
    if host_config["NetworkMode"] != "host":
        raise ValueError("This archive format covers historical host-network containers")

    spec = {
        **original["Config"],
        "Image": record["snapshot_image"],
        "HostConfig": host_config,
    }
    conn = DockerConnection("localhost", timeout=20)
    try:
        conn.request("POST", "/containers/create?" + urlencode({"name": name}),
                     body=json.dumps(spec), headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        result = response.read()
        if response.status != 201:
            raise RuntimeError(f"Docker create failed with HTTP {response.status}")
        return json.loads(result)["Id"]
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("--name", help="Override the original container name")
    args = parser.parse_args()
    record = json.loads(args.record.read_text())
    name = args.name or record["original"]["Name"].removeprefix("/")
    print(recreate(record, name))


if __name__ == "__main__":
    main()
