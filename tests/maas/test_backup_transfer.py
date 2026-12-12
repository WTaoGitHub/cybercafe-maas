import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts.maas import backup_transfer as backup


@pytest.mark.parametrize('failure', ['source', 'encryption', 'metadata', 'publication'])
def test_failed_fetch_can_retry_without_overwriting_retained_backup(tmp_path, monkeypatch, failure):
    name = 'snapshot-1234567890'
    store = tmp_path / 'backups'
    path, meta = store / (name+'.enc'), store / (name+'.json')
    monkeypatch.setattr(backup, 'LOCAL_STATE', tmp_path)
    monkeypatch.setattr(backup, 'STORE', store)
    monkeypatch.setattr(backup, 'KEY', tmp_path / 'key')
    monkeypatch.setattr(sys, 'argv', ['backup_transfer', 'fetch', name])

    def source(*args, **kwargs):
        proc = MagicMock(stdout=io.BytesIO(b'archive'), returncode=int(failure == 'source'))
        proc.__enter__.return_value = proc
        return proc

    def encrypt(*args, stdout, **kwargs):
        stdout.write(b'ciphertext')
        return SimpleNamespace(returncode=int(failure == 'encryption'))

    def status(*args, **kwargs):
        return json.dumps({'ok':failure != 'metadata', 'archive_sha256':'a'*64})

    link = backup.os.link
    def publish(src, dst):
        if failure == 'publication' and dst == meta:
            raise OSError('disk full')
        link(src, dst)

    monkeypatch.setattr(backup.subprocess, 'Popen', source)
    monkeypatch.setattr(backup.subprocess, 'run', encrypt)
    monkeypatch.setattr(backup.subprocess, 'check_output', status)
    monkeypatch.setattr(backup.os, 'link', publish)
    with pytest.raises((RuntimeError, OSError)):
        backup.main()
    assert not path.exists() and not meta.exists()
    failure = None
    backup.main()
    assert path.read_bytes() == b'ciphertext'
    assert json.loads(meta.read_text())['hmac_sha256'] == backup.mac(path)
    assert not (path.stat().st_mode | meta.stat().st_mode) & 0o077
    with pytest.raises(RuntimeError, match='overwrite'):
        backup.main()
