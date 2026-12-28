"""Preview or create one archived GPUStack deployment. See README.md."""
import argparse
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import yaml


LOCAL_FL2VA = Path(__file__).resolve().parent / "models/minimax-h3-fl2va-int4.yaml"


def configure_placement(config, model, gpu_id):
    labels = model["worker_selector"]
    if labels is None:
        labels = {}
    if not isinstance(labels, dict) or not all(
            isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
            for k, v in labels.items()):
        raise ValueError("Expected worker labels with nonempty string keys and values")
    selector = model["gpu_selector"]
    if selector is None:
        selector = {}
    if not isinstance(selector, dict) or selector.keys() - {"gpu_ids", "gpus_per_replica"}:
        raise ValueError("Invalid GPU selector")
    count = selector.get("gpus_per_replica")
    if count is not None and (type(count) is not int or count < 1):
        raise ValueError("Expected a positive integer for gpus_per_replica")

    # Only this archived deployment needs files cached on one specific worker.
    if config.resolve() == LOCAL_FL2VA:
        if (model["name"] != LOCAL_FL2VA.stem or model["backend"] != "tela-h3-w4a8-custom"
                or model["source"] != "local_path"
                or model["local_path"] != "/srv/maas/model-cache/tela-v0.5.18-fl2va/SHA256SUMS"
                or labels != {"worker-name": "<WORKER>"}
                or selector.get("gpu_ids") != ["<GPU>"] or count != 1):
            raise ValueError("Unexpected worker-local FL2VA configuration")
        if not gpu_id or not re.fullmatch(r"[\w.-]+:cuda:[0-9]+", gpu_id):
            raise ValueError("Worker-local files require an approved --gpu-id worker-name:cuda:index")
        model["worker_selector"] = {"worker-name": gpu_id.split(":")[0]}
        selector["gpu_ids"] = [gpu_id]
    elif gpu_id is not None or "worker-name" in labels or selector.get("gpu_ids") not in (None, []):
        raise ValueError("This deployment requires automatic placement")
    elif model["gpu_selector"] is not None:
        # GPUStack 2.2.3 iterates gpu_ids at startup and returns both keys on readback.
        model["gpu_selector"] = {"gpu_ids": [], "gpus_per_replica": count}


def check_health_paths(backend, model):
    # GPUStack 2.2.3 skips startup probes for an empty custom backend path.
    # An explicit model override takes precedence even when it is empty.
    paths = {"health_check_path": backend.get("health_check_path")}
    override = "GPUSTACK_MODEL_HEALTH_CHECK_PATH"
    env = model.get("env") or {}
    if override in env:
        paths[override] = env[override]
    for field, value in paths.items():
        if not isinstance(value, str) or not re.fullmatch(r"/\S*", value):
            raise ValueError(f"Expected {field} to start with / and contain no whitespace")


def render(config, registry, cluster_id, *, replicas=None, gpu_id=None):
    if registry is not None and (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]{1,5})?", registry)
            or (":" in registry and not 1 <= int(registry.split(":")[1]) <= 65535)
            or (registry != "localhost" and "." not in registry and ":" not in registry)):
        raise ValueError("Registry must be host[:port], without credentials or path")
    if cluster_id < 1:
        raise ValueError("Expected a positive cluster ID")
    bundle = yaml.safe_load(config.read_text(encoding="utf-8"))
    model = bundle["model"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+-custom", model["backend"]):
        raise ValueError("Expected a custom backend name")
    path = config.parent.parent / "backends" / (model["backend"] + ".yaml")
    backend = yaml.safe_load(path.read_text(encoding="utf-8"))
    check_health_paths(backend, model)
    version = model["backend_version"]
    versions = backend["version_configs"]
    if (backend["backend_name"] != model["backend"] or version not in versions
            or backend["default_version"] not in versions
            or model["access_policy"] not in ("authed", "allowed_principals")
            or model["enable_model_route"] is not True):
        raise ValueError("Inconsistent backend version or route policy")
    for cfg in versions.values():
        image = cfg["image_name"]
        if not re.fullmatch(r"(?:<REGISTRY>|ghcr\.io)/[a-z0-9._/-]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("Expected a digest-pinned image without credentials")
        if image.startswith("<REGISTRY>"):
            if not registry:
                raise ValueError("Supply --registry for private images")
            cfg["image_name"] = image.replace("<REGISTRY>", registry)

    if ({"cluster_id", "owner_principal_id", "id", "ready_replicas"} & model.keys()
            or {"owner_principal_id", "id"} & backend.keys()):
        raise ValueError("Do not copy source environment IDs or observed state")
    if any(model.get(k) for k in ("image_name", "run_command", "lora_list",
                                  "speculative_config", "extended_kv_cache")):
        raise ValueError("Unexpected model overrides")
    if not ((model["source"] == "model_scope" and model.get("model_scope_model_id"))
            or (model["source"] == "local_path" and model.get("local_path"))):
        raise ValueError("Expected a ModelScope model or a local model path")
    configure_placement(config, model, gpu_id)
    if replicas is not None:
        model["replicas"] = replicas
    if type(model["replicas"]) is not int or model["replicas"] not in (0, 1):
        raise ValueError("Expected zero or one replica")
    model["cluster_id"] = cluster_id
    maas = bundle.get("maas")
    if maas:
        entries = maas["catalog"]
        if len(entries) != 1 or next(iter(entries.values()))["upstream_model"] != model["name"]:
            raise ValueError("MaaS catalog must bind this model's route")
        if set(maas["pool"]) - {"slots_per_replica", "queue_limit", "ready_slots_per_replica",
                               "sync_percent", "hard_limit"}:
            raise ValueError("Unexpected MaaS capacity field")
    return backend, model, maas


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

    def api(path, body=None, *, method=None, stream=False):
        data = None if body is None else json.dumps(body).encode()
        req = Request(url.rstrip("/") + path, data=data, method=method, headers={
            "Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            response = opener.open(req, timeout=30)
            if stream:
                return response
            with response:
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


DEFAULT_AFFINITY = {"enabled": True, "enableOnPathSuffix": None, "sessionKeys": [
    {"header": "session-id", "bodyKey": None},
    {"header": "x-client-request-id", "bodyKey": None},
    {"header": None, "bodyKey": "prompt_cache_key"}]}


def route_state(api, rid, owner):
    route = api(f"/v2/model-routes/{rid}")
    check("route", route, {"id": rid, "owner_principal_id": owner})
    targets = list(items(api, f"model-route-targets?route_id={rid}"))
    if len(targets) != 1 or route["targets"] != 1:
        raise ValueError("Review split or fallback targets")
    t = targets[0]
    if (t["route_id"] != rid or not t.get("model_id") or t["weight"] not in (0, 100)
            or t.get("max_running_requests") is not None
            or any(t.get(k) for k in ("fallback_status_codes", "provider_id", "plugins",
                                      "overridden_model_name"))):
        raise ValueError("Review special target")
    model = api(f"/v2/models/{t['model_id']}")
    check("binding", model, {"id": t["model_id"], "name": route["name"], "owner_principal_id": owner})
    plugins = route.get("plugins") or {}
    if (route["access_policy"] not in ("authed", "allowed_principals")
            or route.get("created_model_id") not in (None, model["id"])
            or route.get("lb_mode") not in ("weighted", "scoring")
            or plugins.keys() - {"lb", "least-load", "session-affinity"}
            or plugins.get("session-affinity") not in (None, DEFAULT_AFFINITY)
            or plugins.get("least-load") not in (None, {"enabled": True})):
        raise ValueError("Review custom route policy")
    return dict(id=rid, name=route["name"], owner=owner, access=route["access_policy"],
                model_id=model["id"],
                created=route["created_at"], mode=route["lb_mode"],
                target={k: t[k] for k in ("id", "model_id", "weight")},
                plugins={"lb": (plugins.get("lb") or {}).get("config"),
                         "least-load": plugins.get("least-load"),
                         "session-affinity": plugins.get("session-affinity")})


def reconcile(api, rid, owner, *, apply=False, backups=None, expected=None, restore=None):
    before = route_state(api, rid, owner)
    if expected:
        check("release", before, expected)
    lb = before["plugins"]["lb"] or {}
    policy = {"lb": dict(lb, enabled=True, health=dict(lb.get("health") or {}, fail_open=False)),
              "least-load": {"enabled": True}, "session-affinity": None}
    target = dict(before["target"], weight=0)
    if restore:
        if before != restore["after"]:
            raise ValueError("Route changed since update")
        original = restore["before"]
        check("rollback", original, {k: before[k] for k in ("id", "created", "name", "owner", "access")})
        check("rollback target", original["target"], {k: target[k] for k in ("id", "model_id")})
        policy, target = original["plugins"], original["target"]
    elif before["mode"] == "scoring" and before["target"] == target and before["plugins"] == policy:
        return "matched"
    if not apply:
        return "pending"
    if backups is None:
        raise ValueError("Route change requires --route-backups")
    backups.mkdir(mode=0o700, parents=True, exist_ok=True)
    if backups.is_symlink() or backups.stat().st_mode & 0o077:
        raise ValueError("Use a private route backup directory")
    if route_state(api, rid, owner) != before:
        raise ValueError("Concurrent route change")
    path = backups / f"{rid}-{os.urandom(8).hex()}.json"
    with path.open("x") as f:
        json.dump({"before": before}, f)
    api(f"/v2/model-routes/{rid}", dict(name=before["name"], targets=[target],
                                      plugins=policy), method="PUT")
    after = route_state(api, rid, owner)
    if restore:
        check("rollback", after, original)
    else:
        check("readback", after, {**before, "target": target, "mode": "scoring",
                                  "plugins": dict(policy, lb=after["plugins"]["lb"])})
        current = after["plugins"]["lb"] or {}
        check("lb", current, {k: v for k, v in policy["lb"].items() if k != "health"})
        check("health", current.get("health") or {}, policy["lb"]["health"])
    with path.with_suffix(".tmp").open("x") as f:
        json.dump({"before": before, "after": after}, f)
    path.with_suffix(".tmp").replace(path)
    return "restored" if restore else "updated"


def deploy(api, backend, model, maas, *, apply=False, backups=None, verify_created=False):
    check_health_paths(backend, model)
    server = api("/version")["version"]
    if server not in ("2.2.3", "v2.2.3", "2.3.1", "v2.3.1"):
        raise ValueError("Only GPUStack 2.2.3 and 2.3.1 are supported")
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
        if b.get("owner_principal_id") not in (None, owner) or not b["enabled"]:
            raise ValueError("Existing backend scope or state differs")
        for field in ("health_check_path", "default_env", "parameter_format"):
            if (b.get(field) or None) != (backend.get(field) or None):
                raise ValueError(f"Backend mismatch: {field}")
        config = b["version_configs"].get(version) or {}
        wanted = backend["version_configs"][version]
        check("backend version", config, wanted)
        if (config.get("env") or {}) != (wanted.get("env") or {}):
            raise ValueError("Unexpected backend version environment")
        for field in ("entrypoint", "run_command"):
            default = "default_" + field
            if not wanted.get(field) and (b.get(default) or "") != (backend.get(default) or ""):
                raise ValueError(f"Backend mismatch: {default}")
    if m:
        expected = dict(model, owner_principal_id=owner)
        del expected["enable_model_route"]
        check("model", m, expected)
        if any(m.get(k) for k in ("image_name", "run_command", "lora_list",
                                  "speculative_config", "extended_kv_cache")):
            raise ValueError("Unexpected model overrides")
        check("route", r, {"access_policy": model["access_policy"], "owner_principal_id": owner,
                           "categories": model["categories"], "generic_proxy": model["generic_proxy"]})
        targets = list(items(api, f"model-route-targets?route_id={r['id']}"))
        if len(targets) != 1:
            raise ValueError("Expected one route target")
        check("target", targets[0], {"model_id": m["id"]})
        if server.endswith("2.3.1"):
            expected_route = dict(name=m["name"], access=model["access_policy"], model_id=m["id"])
            action = reconcile(api, r["id"], owner, apply=apply, backups=backups, expected=expected_route)
            if action == "pending":
                return {"action": "configure_route", "route_id": r["id"]}
            if action == "updated":
                targets = list(items(api, f"model-route-targets?route_id={r['id']}"))
        else:
            check("target", targets[0], {"weight": 100})
        result = {"action": "matched", "model": m["name"], "model_id": m["id"],
                  "route_id": r["id"], "replicas": m["replicas"],
                  "ready_replicas": m["ready_replicas"], "target_state": targets[0]["state"]}
        if maas:
            alias = next(iter(maas["catalog"]))
            result["maas_catalog_candidate"] = maas["catalog"]
            result["maas_pool_candidate"] = dict(
                maas["pool"], cluster_id=cluster["id"], owner_principal_id=owner,
                model_id=m["id"], routes={alias: r["id"]})
        return result
    if verify_created:
        raise ValueError("Creation not confirmed; inspect GPUStack")
    if not apply:
        return {"action": "create", "backend": "reuse" if b else "create",
                "backend_name": model["backend"], "backend_version": model["backend_version"],
                "model": model["name"], "cluster_id": cluster["id"],
                "replicas": model["replicas"], "access_policy": model["access_policy"]}
    if server.endswith("2.3.1") and backups is None:
        raise ValueError("Creation requires --route-backups on 2.3.1")
    if not b:
        api("/v2/inference-backends", backend)
    api("/v2/models", model)
    result = deploy(api, backend, model, maas, apply=True, backups=backups, verify_created=True)
    if result["action"] != "matched":
        raise ValueError("Creation not confirmed; inspect GPUStack")
    return dict(result, action="created")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", required=True, type=Path, help="Path to models/<name>.yaml")
    parser.add_argument("--registry", help="Private registry host[:port]")
    parser.add_argument("--replicas", type=int, choices=(0, 1), help="Target for new deployments only")
    parser.add_argument("--gpu-id", help="Approved worker-name:cuda:index for the local FL2VA cache only")
    parser.add_argument("--cluster-id", type=int, required=True)
    parser.add_argument("--url")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--route-backups", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    backend, model, maas = render(args.config, args.registry, args.cluster_id,
                                  replicas=args.replicas, gpu_id=args.gpu_id)
    if not args.url and not args.key_file and not args.apply:
        result = {"backend": backend, "model": model}
    elif args.url and args.key_file:
        result = deploy(client(args.url, args.key_file), backend, model, maas,
                        apply=args.apply, backups=args.route_backups)
    else:
        parser.error("Online preview and --apply require --url and --key-file")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, yaml.YAMLError) as exc:
        raise SystemExit(f"Stopped: {exc}. Check target state before retrying.") from None
