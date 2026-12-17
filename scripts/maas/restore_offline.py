"""Authenticate a retained MaaS snapshot or E9 control archive and recover a private local file."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from maas_platform.backup_validation import validate_members


def verify_digest(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Backup digest mismatch")


def verify_snapshot(path: Path) -> None:
    files = {"database.dump", "artifacts.tar", "config.tar"}
    with tarfile.open(path, "r:") as archive:
        validate_members(archive.getmembers(), files | {"manifest.json"})
        with archive.extractfile("manifest.json") as stream:
            manifest = json.load(stream)["files"]
        if set(manifest) != files:
            raise ValueError("Incomplete snapshot manifest")
        for name in files:
            member = archive.getmember(name)
            with archive.extractfile(member) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != manifest[name]["sha256"] or member.size != manifest[name]["bytes"]:
                raise ValueError("Snapshot member mismatch")
            if name.endswith(".tar"):
                with archive.extractfile(member) as stream, tarfile.open(fileobj=stream, mode="r:") as inner:
                    validate_members(inner.getmembers())


def restore(ciphertext: Path, receipt: Path, key: Path, output: Path, *, control: bool = False) -> None:
    if key.stat().st_mode & 0o077 or output.parent.stat().st_mode & 0o077:
        raise PermissionError("Use a private key file and private output directory")
    if os.path.lexists(output):
        raise FileExistsError("Refusing to overwrite a recovered file")
    secret = key.read_bytes()
    if not secret:
        raise ValueError("Missing recovery key")
    info = json.loads(receipt.read_bytes())
    if not isinstance(info, dict):
        raise ValueError("Expected a JSON receipt")
    if control:
        if "id" in info or not (info.get("format") or info.get("scheme")):
            raise ValueError("Expected an E9 control receipt")
    elif not info.get("id") or not info.get("archive_sha256"):
        raise ValueError("Missing snapshot digest")

    # The E9 control tar uses a separate receipt schema with both SHA-256 digests.
    control_tar = control and any(k.startswith("ciphertext_") for k in info)
    if control_tar:
        if "hmac_sha256" in info or "encrypted_bytes" in info or not info.get("archive_sha256"):
            raise ValueError("Invalid control archive receipt")
        size, tag = info["ciphertext_bytes"], info["ciphertext_hmac_sha256"]
    else:
        size, tag = info["encrypted_bytes"], info["hmac_sha256"]

    # Only decrypt the exact bytes authenticated, even if the source changes during recovery.
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        copy = Path(work) / "ciphertext"
        mac = hmac.new(secret, digestmod="sha256")
        with ciphertext.open("rb") as source, copy.open("xb") as target:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                mac.update(block)
                target.write(block)
        if copy.stat().st_size != size or not hmac.compare_digest(mac.hexdigest(), tag):
            raise ValueError("Ciphertext authentication failed")
        if control_tar:
            verify_digest(copy, info["ciphertext_sha256"])

        plain = Path(work) / "plaintext"
        with plain.open("xb") as target:
            os.fchmod(target.fileno(), 0o600)
            subprocess.run(
                ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                 "-pass", "stdin", "-in", str(copy)],
                input=secret, stdout=target, stderr=subprocess.PIPE, check=True,
            )
        if "archive_sha256" in info:
            verify_digest(plain, info["archive_sha256"])
        if not control:
            verify_snapshot(plain)
        # Publish only a complete result, without replacing even a concurrently created path.
        os.link(plain, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ciphertext", type=Path)
    parser.add_argument("receipt", type=Path, help="Trusted JSON receipt for this encrypted file")
    parser.add_argument("output", type=Path, help="New file in an existing private directory")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--control", action="store_true", help="E9 control material instead of a task snapshot")
    args = parser.parse_args()
    try:
        restore(args.ciphertext, args.receipt, args.key, args.output, control=args.control)
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Offline recovery failed ({type(exc).__name__}). Check the input files and permissions.\n")


if __name__ == "__main__":
    main()
