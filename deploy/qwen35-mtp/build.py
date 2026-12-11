"""Add the Qwen MTP backport to a digest-verified skopeo dir: image."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

BASE = "sha256:cf5b2fdd087eb4f6d261736967cc5cde974bd22ff4df50365f8fa419b6b4c484"
PR_HEAD = "aa8fd088a7f05a92e26f28c3b6fb649c3c841775"
SITE = "usr/local/lib/python3.12/dist-packages"
FILES = {
    "vllm/model_executor/models/qwen3_5_mtp.py": "10868ab446c1e44828f8db3c729be592fdce5a51a0b447caca413a552081d6e5",
    "vllm/models/qwen3_5/nvidia/mtp.py": "01019860db10d86eee26ec4760bbc3f50b96eafd7ae771511338ca81b5370e43",
}


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def put_blob(directory, data, media_type):
    key = digest(data)
    (directory / key[7:]).write_bytes(data)
    return {"mediaType": media_type, "size": len(data), "digest": key}


def build(base, output):
    raw = (base / "manifest.json").read_bytes()
    if digest(raw) != BASE:
        raise ValueError("Unexpected base manifest")
    manifest = json.loads(raw)
    raw_config = (base / manifest["config"]["digest"][7:]).read_bytes()
    assert digest(raw_config) == manifest["config"]["digest"]
    config = json.loads(raw_config)
    assert (config["os"], config["architecture"]) == ("linux", "amd64")

    # Layer 26 installs the vLLM wheel in this exact, pinned manifest.
    wheel_layer = base / manifest["layers"][26]["digest"][7:]
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        root = Path(work)
        with tarfile.open(wheel_layer, "r|gz") as archive:
            for entry in archive:
                name = entry.name.removeprefix(SITE + "/")
                if name in FILES and entry.name == SITE + "/" + name:
                    data = archive.extractfile(entry).read()
                    assert hashlib.sha256(data).hexdigest() == FILES[name]
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_bytes(data)
        patch = Path(__file__).with_name("mtp-v0.34.0.patch").resolve()
        subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i", str(patch)],
                       cwd=root, check=True)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name in sorted(FILES):
                data = (root / name).read_bytes()
                compile(data, name, "exec")
                entry = tarfile.TarInfo(SITE + "/" + name)
                entry.size = len(data)
                entry.mode = 0o644
                archive.addfile(entry, io.BytesIO(data))
        layer = buffer.getvalue()

    output.mkdir()
    # Hard-link immutable parent blobs. Both directories must be on one filesystem.
    for name in {blob["digest"][7:] for blob in manifest["layers"]}:
        os.link(base / name, output / name)
    (output / "version").write_bytes((base / "version").read_bytes())
    manifest["layers"].append(put_blob(output, gzip.compress(layer, mtime=0),
                                        manifest["layers"][-1]["mediaType"]))
    config["rootfs"]["diff_ids"].append(digest(layer))
    config["history"].append({"created_by": "Backport Qwen MTP vocabulary sharing for PP=1"})
    labels = config["config"].setdefault("Labels", {})
    labels["org.opencontainers.image.base.digest"] = BASE
    labels["ai.vllm.qwen.mtp-pr-54201.revision"] = PR_HEAD
    manifest["config"] = put_blob(output, json.dumps(config).encode(), manifest["config"]["mediaType"])
    result = json.dumps(manifest).encode()
    (output / "manifest.json").write_bytes(result)
    print(digest(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output directory already exists")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as work:
        staged = Path(work) / "image"
        build(args.base, staged)
        staged.rename(args.output)
