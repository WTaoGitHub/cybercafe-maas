"""Create the archived Qwen deployment on GPUStack 2.2.3. See README.md."""
import argparse
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import yaml

ROOT = Path(__file__).resolve().parent


def render(registry, cluster_id):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]{1,5})?", registry)
            or (":" in registry and not 1 <= int(registry.split(":")[1]) <= 65535)
            or (registry != "localhost" and "." not in registry and ":" not in registry)):
        raise ValueError("Registry must be host[:port], without credentials or path")
    if cluster_id < 1:
        raise ValueError("Expected a positive cluster ID")
    backend = yaml.safe_load((ROOT / "backend.yaml").read_text())
    model = yaml.safe_load((ROOT / "model.yaml").read_text())
    version = model["backend_version"]
    if (model["backend"] != backend["backend_name"] or version != backend["default_version"]
            or model["access_policy"] != "authed" or model["enable_model_route"] is not True):
        raise ValueError("Inconsistent backend version or route policy")
    cfg = backend["version_configs"][version]
    if not re.fullmatch(r"<REGISTRY>/maas/qwen35-vllm@sha256:[0-9a-f]{64}", cfg["image_name"]):
        raise ValueError("Expected a pinned Qwen image")
    cfg["image_name"] = cfg["image_name"].replace("<REGISTRY>", registry)
    model["cluster_id"] = cluster_id
    return backend, model


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def client(url, key_file):
    dest = urlsplit(url)
    if (not dest.hostname or dest.username is not None or dest.query or dest.fragment
            or dest.path not in ("", "/") or not (dest.scheme == "https" or
            (dest.scheme == "http" and dest.hostname in ("127.0.0.1", "::1")))):
        raise ValueError("Use an HTTPS origin or a loopback HTTP tunnel")
    if key_file.is_symlink() or not key_file.is_file() or key_file.stat().st_mode & 0o077:
        raise ValueError("Use a private key file (chmod 600)")
    key = key_file.read_text().strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError("Invalid key file")
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def api(path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = Request(url.rstrip("/") + path, data=data, headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with opener.open(req, timeout=30) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except HTTPError as exc:
            raise RuntimeError(f"{req.get_method()} {path}: HTTP {exc.code}") from None
    return api


def items(api, path):
    sep = "&" if "?" in path else "?"
    page = 1
    while True:
        result = api(f"/v2/{path}{sep}page={page}&perPage=100")
        yield from result["items"]
        if page >= result["pagination"]["totalPage"]:
            return
        page += 1


def find(api, path, field, name):
    matches = [r for r in items(api, path) if r[field] == name]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous {path}: {name}")
    return matches[0] if matches else None


def check(label, actual, expected):
    diff = [k for k, v in expected.items() if k not in actual or actual[k] != v]
    if diff:
        raise ValueError(f"{label} mismatch: {', '.join(diff)}")


def deploy(api, backend, model, apply=False):
    if api("/version")["version"] not in ("2.2.3", "v2.2.3"):
        raise ValueError("Only GPUStack 2.2.3 is supported")
    cluster = api(f"/v2/clusters/{model['cluster_id']}")
    check("cluster", cluster, {"id": model["cluster_id"], "provider": "Docker"})
    owner = cluster["owner_principal_id"]
    b = find(api, "inference-backends", "backend_name", model["backend"])
    m = find(api, "models", "name", model["name"])
    r = find(api, "model-routes", "name", model["name"])
    if bool(m) != bool(r) or (m and not b):
        raise ValueError("Incomplete existing deployment or name conflict; inspect before retrying")
    if b:
        version = model["backend_version"]
        if (b.get("owner_principal_id") not in (None, owner) or not b["enabled"]
                or b.get("default_env") or b.get("parameter_format")):
            raise ValueError("Existing backend scope, state or defaults differ")
        check("backend", b, {"health_check_path": backend["health_check_path"]})
        config = b["version_configs"].get(version) or {}
        check("backend version", config, backend["version_configs"][version])
        if config.get("env"):
            raise ValueError("Unexpected environment in backend version")
    if m:
        expected = dict(model, owner_principal_id=owner)
        del expected["enable_model_route"]
        check("model", m, expected)
        if any(m.get(k) for k in ("image_name", "run_command", "lora_list",
                                  "speculative_config", "extended_kv_cache")):
            raise ValueError("Unexpected model overrides")
        check("route", r, {"access_policy": "authed", "owner_principal_id": owner,
                           "categories": model["categories"], "generic_proxy": False})
        targets = list(items(api, f"model-route-targets?route_id={r['id']}"))
        if len(targets) != 1:
            raise ValueError("Expected one route target")
        check("target", targets[0], {"model_id": m["id"], "weight": 100})
        pool = {"cluster_id": cluster["id"], "owner_principal_id": owner,
                "model_id": m["id"], "routes": {model["name"]: r["id"]},
                "slots_per_replica": 1, "queue_limit": 1, "ready_slots_per_replica": 20}
        return {"action": "matched", "ready_replicas": m["ready_replicas"],
                "target_state": targets[0]["state"], "maas_pool_candidate": pool}
    if not apply:
        return {"action": "create", "backend": "reuse" if b else "create", "model": model["name"]}
    if not b:
        api("/v2/inference-backends", backend)
    api("/v2/models", model)
    result = deploy(api, backend, model)
    if result["action"] != "matched":
        raise ValueError("Creation not confirmed; inspect GPUStack")
    return dict(result, action="created")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--cluster-id", type=int, required=True)
    parser.add_argument("--url")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    backend, model = render(args.registry, args.cluster_id)
    if not args.url and not args.key_file and not args.apply:
        result = {"backend": backend, "model": model}
    elif args.url and args.key_file:
        result = deploy(client(args.url, args.key_file), backend, model, args.apply)
    else:
        parser.error("Online preview and --apply require --url and --key-file")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, yaml.YAMLError) as exc:
        raise SystemExit(f"Stopped: {exc}. Check target state before retrying.") from None
