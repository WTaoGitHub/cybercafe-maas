"""Check generated worker ACLs offline with pytest. No Docker or privileged network access."""
from pathlib import Path
import re
import subprocess
import sys

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
RENDER = DEPLOY / "maas/control-plane/stacks/worker-gateway/render.py"
PILOT = DEPLOY / "bootstrap/clone/pilot-native.nginx.conf.template"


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


def test_diskless_cache_access_is_list_only(tmp_path):
    target = tmp_path / "gateway"
    result = render(target)
    assert result.returncode == 0, result.stderr
    marker = 'map "$request_method:$uri" $p4_native_path {'
    for config in (target / "available/diskless.http.conf", PILOT):
        native = config.read_text().split(marker, 1)[1].split("}", 1)[0]
        assert "default 0;" in native
        rules = re.findall(r'~([^"\s]+)"?\s+1;', native)

        for path in ("/v2/cache-service-instances", "/v2/cache-providers"):
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                for suffix in ("", "/1", "-extra"):
                    request = f"{method}:{path}{suffix}"
                    allowed = any(re.search(rule, request) for rule in rules)
                    assert allowed == (method == "GET" and not suffix), (config, request)


@pytest.mark.parametrize("invalid", [{"address": "0.0.0.0"}, {"ordinary_http": "0.0.0.0/0"}])
def test_worker_gateway_rejects_unrestricted_listener_or_source(tmp_path, invalid):
    target = tmp_path / "gateway"
    assert render(target, **invalid).returncode != 0
    assert not target.exists()
