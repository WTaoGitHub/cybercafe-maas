"""Run with pytest and OpenSSL using synthetic archives only."""
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile

import pytest

from scripts.maas.restore_offline import restore


def pack(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()


def snapshot(*, unsafe=False, bad_manifest=False):
    files = {
        "database.dump": b"mock database",
        "artifacts.tar": pack({"../escape" if unsafe else "output": b"sample"}),
        "config.tar": pack({"catalog.json": b"{}"}),
    }
    manifest = {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                for name, data in files.items()}
    if bad_manifest:
        manifest["database.dump"]["bytes"] += 1
    return pack({**files, "manifest.json": json.dumps({"files": manifest}).encode()})


def encrypt(directory, data, *, control=False):
    key = directory / "backup.key"
    key.write_bytes(secrets.token_hex(32).encode())
    key.chmod(0o600)
    encrypted = directory / "backup.enc"
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                    "-salt", "-pass", "file:" + str(key), "-out", str(encrypted)], input=data, check=True)
    receipt = directory / "receipt.json"
    info = ({"format": "postgresql-custom"} if control else
            {"id": "snapshot-1234567890", "archive_sha256": hashlib.sha256(data).hexdigest()})
    info["hmac_sha256"] = hmac.digest(key.read_bytes(), encrypted.read_bytes(), "sha256").hex()
    info["encrypted_bytes"] = encrypted.stat().st_size
    receipt.write_text(json.dumps(info))
    return encrypted, receipt, key, directory / "recovered"


@pytest.mark.parametrize("control", [False, True])
def test_offline_cli_recovers_private_file_without_overwrite(tmp_path, control):
    data = b"control dump" if control else snapshot()
    encrypted, receipt, key, output = encrypt(tmp_path, data, control=control)
    subprocess.run([sys.executable, "-m", "scripts.maas.restore_offline", encrypted, receipt, output,
                    "--key", key, *(["--control"] if control else [])], check=True)
    assert output.read_bytes() == data
    assert output.stat().st_mode & 0o777 == 0o600
    output.write_bytes(b"retained")
    with pytest.raises(FileExistsError):
        restore(encrypted, receipt, key, output, control=control)
    assert output.read_bytes() == b"retained"


@pytest.mark.parametrize("change", ["ciphertext", "key", "permissions", "size", "missing_digest", "wrong_type"])
def test_invalid_inputs_rejected_before_decryption(tmp_path, monkeypatch, change):
    encrypted, receipt, key, output = encrypt(tmp_path, snapshot())
    if change == "ciphertext":
        data = encrypted.read_bytes()
        encrypted.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    elif change == "key":
        key.write_bytes(b"wrong")
    elif change == "permissions":
        key.chmod(0o644)
    elif change in {"size", "missing_digest"}:
        info = json.loads(receipt.read_bytes())
        if change == "size":
            info["encrypted_bytes"] += 1
        else:
            del info["archive_sha256"]
        receipt.write_text(json.dumps(info))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("Started decryption"))
    with pytest.raises((ValueError, PermissionError)):
        restore(encrypted, receipt, key, output, control=change == "wrong_type")
    assert set(tmp_path.iterdir()) == {encrypted, receipt, key}


@pytest.mark.parametrize("failure", ["digest", "inner_path", "manifest", "openssl", "concurrent"])
def test_unverified_plaintext_never_published(tmp_path, monkeypatch, failure):
    data = snapshot(unsafe=failure == "inner_path", bad_manifest=failure == "manifest")
    encrypted, receipt, key, output = encrypt(tmp_path, data)
    if failure == "digest":
        info = json.loads(receipt.read_bytes())
        info["archive_sha256"] = "0" * 64
        receipt.write_text(json.dumps(info))
    if failure == "openssl":
        monkeypatch.setenv("PATH", str(tmp_path))
    if failure == "concurrent":
        link = os.link

        def publish(source, destination):
            Path(destination).write_bytes(b"retained")
            link(source, destination)

        monkeypatch.setattr(os, "link", publish)
    with pytest.raises((ValueError, FileNotFoundError, FileExistsError)):
        restore(encrypted, receipt, key, output)
    if failure == "concurrent":
        assert output.read_bytes() == b"retained"
        output.unlink()
    assert set(tmp_path.iterdir()) == {encrypted, receipt, key}


@pytest.mark.parametrize("bad_field", [None, "ciphertext_hmac_sha256", "ciphertext_sha256", "archive_sha256"])
def test_control_tar_authenticates_ciphertext_and_checks_both_digests(tmp_path, bad_field):
    data = pack({"control.json": b"{}"})
    encrypted, receipt, key, output = encrypt(tmp_path, data, control=True)
    info = json.loads(receipt.read_bytes())
    info["format"] = "tar"
    info["ciphertext_bytes"] = info.pop("encrypted_bytes")
    info["ciphertext_hmac_sha256"] = info.pop("hmac_sha256")
    info["ciphertext_sha256"] = hashlib.sha256(encrypted.read_bytes()).hexdigest()
    info["archive_sha256"] = hashlib.sha256(data).hexdigest()
    if bad_field:
        info[bad_field] = "0" * 64
    receipt.write_text(json.dumps(info))
    if bad_field:
        with pytest.raises(ValueError, match="authentication failed|digest mismatch"):
            restore(encrypted, receipt, key, output, control=True)
        assert set(tmp_path.iterdir()) == {encrypted, receipt, key}
    else:
        restore(encrypted, receipt, key, output, control=True)
        assert output.read_bytes() == data
