"""Check a decrypted E9 registry supplement without extracting blobs or contacting a registry."""
import argparse
import hashlib
import json
import re
import tarfile


def verify(path):
    with tarfile.open(path, "r:") as archive:
        entries = archive.getmembers()
        if len(entries) != len(set(archive.getnames())) or any(not e.isfile() for e in entries):
            raise ValueError("Expected unique regular files")
        with archive.extractfile("inventory.json") as stream:
            inv = json.load(stream)
        if inv["schema"] != 1:
            raise ValueError("Unsupported inventory version")
        repos = inv["repositories"]
        manifests = {digest for group in repos.values() for digest in group}
        stored = set(inv["included_objects"])
        external = set(inv["verified_separately"])
        sizes = inv["descriptors"]
        if (stored & external or stored | external != set(sizes)
                or any(not re.fullmatch(r"sha256:[0-9a-f]{64}", d) for d in manifests | set(sizes))):
            raise ValueError("Invalid descriptor inventory")
        names = {d: "blobs/sha256/" + d[7:] for d in manifests | stored}
        if set(archive.getnames()) != {"inventory.json", *names.values()}:
            raise ValueError("Archive members differ from inventory")
        for digest, name in names.items():
            with archive.extractfile(name) as stream:
                actual = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    actual.update(block)
            if actual.hexdigest() != digest[7:]:
                raise ValueError("Content digest mismatch")
            if digest in stored and archive.getmember(name).size != sizes[digest]:
                raise ValueError("Content size mismatch")
        used = set()
        for digest in manifests:
            with archive.extractfile(names[digest]) as stream:
                manifest = json.load(stream)
            if manifest.get("schemaVersion") != 2:
                raise ValueError("Invalid manifest version")
            if "manifests" in manifest:
                for child in manifest["manifests"]:
                    target = child["digest"]
                    if target not in manifests or archive.getmember(names[target]).size != child["size"]:
                        raise ValueError("Invalid child manifest reference")
            else:
                for descriptor in [manifest["config"], *manifest["layers"]]:
                    target = descriptor["digest"]
                    if sizes.get(target) != descriptor["size"]:
                        raise ValueError("Invalid config or layer reference")
                    used.add(target)
        if used != set(sizes):
            raise ValueError("Unreferenced descriptors in inventory")
        for repository, tags in inv["tags"].items():
            if repository not in repos or not set(tags.values()) <= set(repos[repository]):
                raise ValueError("Tag points outside its repository")
    return {"repositories": len(repos), "tags": sum(map(len, inv["tags"].values())),
            "manifests_checked": len(manifests), "supplement_objects_checked": len(stored),
            "cache_objects_requiring_separate_check": len(external)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tar", help="Decrypted, authenticated supplement.tar in a private directory")
    print(json.dumps(verify(parser.parse_args().tar)))
