"""Check generated worker ACLs offline with pytest. No Docker or privileged network access."""
from pathlib import Path
import subprocess
import sys

import pytest


RENDER = Path(__file__).resolve().parents[2] / "deploy/maas/control-plane/stacks/worker-gateway/render.py"


def render(output, *, address="192.0.2.10", ordinary_http="192.0.2.11/32"):
    return subprocess.run([
        sys.executable, str(RENDER), str(output), "--worker-address", address,
        "--ordinary-http-clients", ordinary_http, "--ordinary-stream-clients", "192.0.2.12/32",
        "--diskless-stream-clients", "192.0.2.13/32",
    ], capture_output=True, text=True)


def test_worker_gateway_keeps_distinct_client_lists_and_default_deny(tmp_path):
    target = tmp_path / "gateway"
    result = render(target)
    assert result.returncode == 0, result.stderr
    for index, name in enumerate(("ordinary.http", "ordinary.stream", "diskless.stream"), start=11):
        acl = name.replace(".", "-") + "-clients.conf"
        assert (target / acl).read_text() == f"allow 192.0.2.{index}/32;\n"
        config = (target / "available" / (name + ".conf")).read_text()
        assert "listen 192.0.2.10:" in config
        assert f"include /run/worker-gateway/{acl};\n    deny all;" in config
    native = (target / "available/diskless.http.conf").read_text()
    assert "listen 192.0.2.10:18444 ssl;" in native
    assert "include /run/maas-p4/clients.conf;\n    deny all;" in native
    assert "if ($p4_native_path = 0) { return 404; }" in native


@pytest.mark.parametrize("invalid", [{"address": "0.0.0.0"}, {"ordinary_http": "0.0.0.0/0"}])
def test_worker_gateway_rejects_unrestricted_listener_or_source(tmp_path, invalid):
    target = tmp_path / "gateway"
    assert render(target, **invalid).returncode != 0
    assert not target.exists()
