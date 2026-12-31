"""Offline GPUStack replay. Run with python3 -B tests/test_gpustack_deployment.py."""
from copy import deepcopy
from importlib.util import find_spec
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

if find_spec("yaml") is None:
    raise unittest.SkipTest("GPUStack deployment tests require PyYAML")

ROOT = Path(__file__).resolve().parents[1] / "deploy/gpustack-models"
QWEN = ROOT / "models/qwen3.5-9b-fp8.yaml"
LOCAL = ROOT / "models/minimax-h3-fl2va-int4.yaml"
package = runpy.run_path(str(ROOT / "apply.py"))
deploy, render = package["deploy"], package["render"]


class DeploymentTest(unittest.TestCase):
    def setUp(self):
        self.backend, self.model, self.maas = render(QWEN, "registry.example:5000", 47)
        self.posts = []
        self.rows = {k: [] for k in ("inference-backends", "models", "model-routes",
                                    "model-route-targets")}
        self.version = "v2.2.3"

    def api(self, path, body=None, *, method=None):
        if path == "/version":
            return {"version": self.version}
        if path == "/v2/clusters/47":
            return {"id": 47, "provider": "Docker", "owner_principal_id": 9}
        if path == "/v2/models/101":
            return self.rows["models"][0]
        if path == "/v2/model-routes/201":
            route = self.rows["model-routes"][0]
            if body:
                self.assertEqual(method, "PUT")
                self.posts.append(path)
                self.rows["model-route-targets"][0].update(body["targets"][0])
                route["lb_mode"] = "weighted" if body["targets"][0]["weight"] else "scoring"
                p = body["plugins"]
                route["plugins"] = dict(p, lb={"config": p["lb"]})
            return route
        if body is None:
            key = urlsplit(path).path.split("/")[-1]
            items = self.rows[key]
            if key == "model-route-targets":
                items = [t for t in items if f"route_id={t['route_id']}&" in path]
            return {"items": items, "pagination": {"totalPage": 1}}
        self.posts.append(path)
        if path == "/v2/inference-backends":
            self.rows["inference-backends"].append(dict(deepcopy(body), enabled=True))
        else:
            self.assertEqual(path, "/v2/models")
            model = deepcopy(body)
            self.assertTrue(model.pop("enable_model_route"))
            self.assertIn(model["access_policy"], ("authed", "allowed_principals"))
            self.assertEqual(model["cluster_id"], 47)
            self.assertNotIn("owner_principal_id", model)
            self.assertNotIn("maas", model)
            ident = 101 + len(self.rows["models"])
            self.rows["models"].append(dict(model, id=ident, owner_principal_id=9, ready_replicas=0))
            route = {k: model[k] for k in ("name", "access_policy", "categories", "generic_proxy")}
            self.rows["model-routes"].append(dict(route, id=ident + 100, owner_principal_id=9,
                                                  lb_mode="weighted", targets=1, created_at="test"))
            self.rows["model-route-targets"].append(dict(id=23, model_id=ident, route_id=ident + 100,
                                                         weight=100, state="unavailable"))

    def apply(self):
        return deploy(self.api, self.backend, self.model, self.maas, apply=True)

    def test_maas_generation_budgets_stay_out_of_gpustack(self):
        for name, total, stage in (("qwen3.5-9b-fp8", 60, 30), ("qwen4-35b-a3b-ud-q4-k-xl", 300, 120)):
            _, upstream, maas = render(ROOT / f"models/{name}.yaml", "registry.example", 47)
            entry, = maas["catalog"].values()
            self.assertEqual(entry["upstream_model"], name)
            self.assertEqual(entry["max_runtime_s"], total)
            self.assertEqual(entry["streaming"], {"first_output_timeout_s": stage, "idle_timeout_s": stage})
            self.assertNotIn("streaming", upstream)
            self.assertNotIn("max_runtime_s", upstream)

    def test_ud35_isolated_p6(self):
        old = "qwen4-35b-a3b-ud-q4-k-xl"
        new = "qwen4-35b-a3b-ud35-q4-k-xl"
        backend, original, _ = render(ROOT / f"models/{old}.yaml", "registry.example", 47)
        self.backend, self.model, self.maas = render(ROOT / f"models/{new}.yaml", "registry.example", 47)
        self.assertIsNone(self.maas)
        self.assertEqual(self.backend, backend)
        self.assertEqual(self.model, dict(original, name=new,
                                         local_path=f"/srv/maas/models/{new}/{new}.basalt"))
        self.assertEqual(self.model["access_policy"], "authed")
        self.assertIsNone(self.model["gpu_selector"])
        self.assertEqual(self.model["worker_selector"], {"gpu-model": "4080-super"})
        self.rows["inference-backends"].append(dict(deepcopy(backend), enabled=True))
        self.assertEqual(self.apply()["action"], "created")
        self.assertEqual(self.posts, ["/v2/models"])
        self.assertEqual(self.apply()["action"], "matched")
        self.assertEqual(self.posts, ["/v2/models"])

    def test_preview_create_and_repeat(self):
        self.assertEqual(deploy(self.api, self.backend, self.model, self.maas)["action"], "create")
        self.assertFalse(self.posts)
        result = self.apply()
        self.assertEqual(result["action"], "created")
        self.assertEqual(result["ready_replicas"], 0)
        self.assertEqual(result["target_state"], "unavailable")
        pool = result["maas_pool_candidate"]
        self.assertEqual(pool["routes"], {"qwen3.5-9b-fp8": 201})
        self.assertEqual((pool["model_id"], pool["owner_principal_id"]), (101, 9))
        self.assertEqual(pool["ready_slots_per_replica"], 20)
        self.assertIn("--max-num-seqs=20", self.model["backend_parameters"])
        args = self.rows["models"][0]["backend_parameters"]
        self.assertEqual(args.count("--default-chat-template-kwargs"), 1)
        self.assertEqual(json.loads(args[args.index("--default-chat-template-kwargs") + 1]),
                         {"enable_thinking": False})
        self.assertEqual(self.apply()["action"], "matched")
        self.assertEqual(self.posts, ["/v2/inference-backends", "/v2/models"])

    def test_reuse_pinned_version_despite_other_default(self):
        self.api("/v2/inference-backends", self.backend)
        existing = self.rows["inference-backends"][0]
        self.assertNotEqual(existing["default_version"], self.model["backend_version"])
        self.posts.clear()
        self.apply()
        existing["default_version"] = self.model["backend_version"]
        small = render(ROOT / "models/qwen3.5-4b.yaml", "registry.example:5000", 47)
        deploy(self.api, *small, apply=True)
        self.assertEqual([m["backend_version"] for m in self.rows["models"]],
                         ["0.34.0-r2", "0.22.1-r1"])
        self.assertEqual(self.posts, ["/v2/models", "/v2/models"])

    def test_no_overwrites(self):
        self.apply()
        self.posts.clear()
        for key, field, bad in [("models", "replicas", 0), ("models", "cluster_id", 3),
                                ("model-routes", "access_policy", "public"),
                                ("model-route-targets", "model_id", 99),
                                ("inference-backends", "version_configs", {})]:
            with self.subTest(key=key, field=field):
                row = self.rows[key][0]
                saved = row[field]
                row[field] = bad
                with self.assertRaises(ValueError):
                    self.apply()
                row[field] = saved
        self.rows["models"].clear()
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(self.posts)

    def test_wrong_version_and_invalid_target(self):
        self.version = "v2.3.0"
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(self.posts)
        for registry in ("https://registry.example", "user:pass@host", "host/path", "host:99999"):
            with self.assertRaises(ValueError):
                render(QWEN, registry, 42)
        with self.assertRaises(ValueError):
            package["client"]("http://remote.example", None)

    def test_231_release_readback_restore_and_conflicts(self):
        self.version = "v2.3.1"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            def publish():
                return deploy(self.api, self.backend, self.model, self.maas, apply=True, backups=directory)
            self.assertIn("maas_catalog_candidate", publish())
            self.assertEqual(publish()["action"], "matched")
            self.assertEqual(len(self.posts), 3)
            restore = json.loads(next(directory.glob("*.json")).read_text())
            self.assertEqual(restore["after"]["target"]["weight"], 0)
            route = self.rows["model-routes"][0]
            route["access_policy"] = "allowed_principals"
            with self.assertRaisesRegex(ValueError, "changed"):
                package["reconcile"](self.api, 201, 9, apply=True, backups=directory, restore=restore)
            route["access_policy"] = "authed"
            package["reconcile"](self.api, 201, 9, apply=True, backups=directory, restore=restore)
            self.assertEqual(deploy(self.api, self.backend, self.model, self.maas)["action"], "configure_route")
            route["plugins"] = {"lb": {"config": {"health": {"cooldown_ms": 6000}}},
                                "session-affinity": package["DEFAULT_AFFINITY"]}
            publish()
            self.assertEqual(route["plugins"]["lb"]["config"]["health"], {"cooldown_ms": 6000, "fail_open": False})
            self.assertIsNone(route["plugins"]["session-affinity"])
            for field, value in (("provider_id", 1), ("fallback_status_codes", ["5xx"]), ("weight", 50)):
                with patch.dict(self.rows["model-route-targets"][0], {field: value}), self.assertRaises(ValueError):
                    publish()
            for plugin in ("session-affinity", "custom-score"):
                with patch.dict(route["plugins"], {plugin: {"custom": True}}), self.assertRaises(ValueError):
                    publish()
            self.assertEqual(len(self.posts), 5)

    def test_all_manifests_share_backends_and_preserve_routes(self):
        configs = sorted((ROOT / "models").glob("*.yaml"))
        self.assertEqual(len(configs), 22)
        for action in ("created", "matched"):
            for config in configs:
                with self.subTest(config=config.stem, action=action):
                    gpu = "new-worker:cuda:1" if config == LOCAL else None
                    args = render(config, "registry.example", 47, gpu_id=gpu)
                    result = deploy(self.api, *args, apply=True)
                    self.assertEqual(result["action"], action)
                    self.assertEqual(result["model"], config.stem)
                    if args[2]:
                        alias, = args[2]["catalog"]
                        pool = result["maas_pool_candidate"]
                        self.assertEqual(pool["model_id"], result["model_id"])
                        self.assertEqual(pool["routes"], {alias: result["route_id"]})
                        if args[2]["catalog"][alias]["driver"] == "gpustack.responses":
                            expected = 1 if alias == "qwen4-35b-a3b-nvfp4-5070" else 2
                            self.assertEqual(pool["ready_slots_per_replica"], expected)
                            params = args[1]["backend_parameters"]
                            self.assertEqual(int(params[params.index("--max-running") + 1]),
                                             pool["ready_slots_per_replica"])
                        elif alias != "qwen3.5-9b-fp8":
                            self.assertNotIn("ready_slots_per_replica", pool)
                    else:
                        self.assertNotIn("maas_pool_candidate", result)
        self.assertEqual(self.posts.count("/v2/inference-backends"), 11)
        self.assertEqual(self.posts.count("/v2/models"), len(configs))
        self.assertEqual(sum(m["replicas"] for m in self.rows["models"]), 10)
        self.assertEqual(sum(r["generic_proxy"] for r in self.rows["model-routes"]), 7)
        for r in self.rows["model-routes"]:
            policy = "allowed_principals" if r["name"].startswith("phai-") else "authed"
            self.assertEqual(r["access_policy"], policy)

    def test_pp_ocr_health_check_and_existing_backend(self):
        args = render(ROOT / "models/maas-ocr.yaml", "registry.example", 47)
        deploy(self.api, *args, apply=True)
        backend = self.rows["inference-backends"][0]
        self.assertEqual(backend["health_check_path"], "/health")
        backend["health_check_path"] = None
        with self.assertRaisesRegex(ValueError, "Backend mismatch: health_check_path"):
            deploy(self.api, *args, apply=True)
        self.assertEqual(len(self.posts), 2)

    def test_custom_backend_requires_health_path_before_preview_or_write(self):
        override = "GPUSTACK_MODEL_HEALTH_CHECK_PATH"
        bundle = package["yaml"].safe_load(QWEN.read_text())
        path = ROOT / "backends" / (bundle["model"]["backend"] + ".yaml")
        manifest = package["yaml"].safe_load(path.read_text())
        for field in ("health_check_path", override):
            for invalid in (None, "", "  ", False, "health", "/bad path"):
                with self.subTest(field=field, value=invalid):
                    backend, model = deepcopy(manifest), deepcopy(bundle["model"])
                    model["env"] = {override: "/readyz"}
                    if field == override:
                        model["env"][override] = invalid
                    else:
                        backend[field] = invalid
                    with patch.object(package["yaml"], "safe_load", side_effect=[{"model": model}, backend]):
                        with self.assertRaisesRegex(ValueError, field):
                            render(QWEN, "registry.example", 47)
                    with self.assertRaisesRegex(ValueError, field):
                        deploy(self.api, backend, model, self.maas, apply=True)
        self.assertFalse(self.posts)
        del self.backend["health_check_path"]
        with self.assertRaisesRegex(ValueError, "health_check_path"):
            self.apply()
        self.backend["health_check_path"] = "/v1/models"
        self.model["env"] = {override: "/readyz"}
        self.assertEqual(self.apply()["action"], "created")
        self.assertEqual(self.rows["models"][0]["env"][override], "/readyz")

    def test_4080_super_p6_runs_two_48k_slots_on_one_replica(self):
        name = "qwen4-35b-a3b-ud-q4-k-xl"
        backend, model, maas = render(ROOT / f"models/{name}.yaml", "registry.example", 47)
        version = "v0.11.0-ada.4"
        self.assertEqual(model["backend"], "basalt-ada-0114-custom")
        self.assertEqual(model["backend_version"], version + "-cu130")
        config = backend["version_configs"][model["backend_version"]]
        self.assertEqual(config["entrypoint"],
                         f"/srv/maas/models/basalt-ada-{version}-linux-x64/bin/basalt serve")
        self.assertEqual(model["replicas"], 1)
        self.assertEqual(model["worker_selector"], {"gpu-model": "4080-super"})
        self.assertIsNone(model["gpu_selector"])
        self.assertEqual(model["access_policy"], "authed")
        candidate = maas["catalog"][name]
        self.assertEqual(candidate["upstream_model"], name)
        self.assertEqual(candidate["revision"], f"{name}-basalt-{version}")
        params = model["backend_parameters"]
        for flag, value in (("--max-running", "2"), ("--max-context", "49152"),
                            ("--kv", "int8"), ("--ple-io", "ram"), ("--prefill", "7680"),
                            ("--ram-reserve-mib", "320"), ("--vram-reserve-mib", "448")):
            self.assertEqual(params.count(flag), 1)
            self.assertEqual(params[params.index(flag) + 1], value)

    def test_qwen35_5070_uses_independent_text_routes(self):
        for variant, revision in (("nyamkhuu-fp8", "c31ae574"), ("redhat-nvfp4", "b75c54aa")):
            name = f"qwen3.5-9b-{variant}"
            config = ROOT / f"models/{name}-5070.yaml"
            _, model, maas = render(config, "registry.example", 47)
            self.assertEqual(model["local_path"], f"/srv/maas/models/{name}-{revision}")
            self.assertEqual(model["worker_selector"], {"gpu-model": "5070"})
            self.assertIsNone(model["gpu_selector"])
            self.assertIsNone(maas)
            self.assertEqual(model["backend_version"], "0.34.0-r2")
            self.assertIn("--max-model-len=2048", model["backend_parameters"])

    def test_5070_shares_only_the_q4_pack_with_the_ada_deployment(self):
        name = "qwen4-35b-a3b-ud-q4-k-xl"
        _, ada, _ = render(ROOT / f"models/{name}.yaml", "registry.example", 47)
        backend, model, maas = render(ROOT / f"models/{name}-5070.yaml", "registry.example", 47)
        self.assertEqual(model["local_path"], ada["local_path"])
        self.assertEqual(model["name"], name + "-5070")
        self.assertTrue(model["enable_model_route"])
        self.assertIsNone(maas)
        self.assertEqual(backend["backend_name"], "basalt-blackwell-custom")
        self.assertEqual(model["worker_selector"], {"gpu-model": "5070"})
        self.assertIsNone(model["gpu_selector"])
        self.assertEqual(model["access_policy"], "authed")
        self.assertEqual(model["env"]["GPUSTACK_MODEL_VRAM_CLAIM"], str(11776 * 2**20))
        self.assertEqual(model["env"]["GPUSTACK_MODEL_RAM_CLAIM"], str(28 * 2**30))
        args = model["backend_parameters"]
        self.assertNotIn("--ple-row-cache", args)
        self.assertNotIn("--media-cache", args)
        for flag, value in (("--max-running", "1"), ("--max-context", "33792"),
                            ("--prefill", "2048"), ("--ram-reserve-mib", "512"),
                            ("--vram-reserve-mib", "192"), ("--vision", "dynamic"),
                            ("--kv", "nvfp4"), ("--kv-pool", "full"),
                            ("--drafter", "dflash2"), ("--spec", "8"),
                            ("--ple-io", "ram"), ("--adapt-swaps", "0"),
                            ("--vision-cache-mib", "0"), ("--prompt-cache", "0")):
            self.assertEqual(args.count(flag), 1)
            self.assertEqual(args[args.index(flag) + 1], value)

    def test_5070_nvfp4_g48_s3_uses_one_slot_and_segmented_vram(self):
        models = ROOT / "models"
        baseline = models / "qwen4-35b-a3b-ud-q4-k-xl-5070.yaml"
        target = models / "qwen4-35b-a3b-nvfp4-5070.yaml"
        backend, model, _ = render(baseline, "registry.example", 47)
        model.update(name=target.stem, local_path=(
            "/srv/maas/models/qwen4-35b-a3b-nvfp4/Qwen4-35B-A3B-NVFP4.basalt"))
        model["env"]["GPUSTACK_MODEL_VRAM_CLAIM"] = str(11 * 2**30)
        args = model["backend_parameters"]
        for flag, value in (("--max-context", "49152"), ("--max-running", "1"), ("--kv-pool", "full"),
                            ("--adapt-swaps", "16"), ("--vram-reserve-mib", "544"), ("--prefill", "9216")):
            args[args.index(flag) + 1] = value
        start = args.index("--vision-cache-mib")
        del args[start:start + 2]
        args.extend(["--vram-elastic", "--vram-segment-mib", "128"])
        actual_backend, actual_model, maas = render(target, "registry.example", 47)
        self.assertEqual((actual_backend, actual_model), (backend, model))
        entry = maas["catalog"][target.stem]
        self.assertEqual(entry["upstream_model"], model["name"])
        self.assertEqual(entry["driver"], "gpustack.responses")
        self.assertEqual(entry["revision"], target.stem + "-basalt-v0.11.0-cu130-g48-s3")
        self.assertEqual(maas["pool"]["ready_slots_per_replica"], int(args[args.index("--max-running") + 1]))

    def test_iq4_uses_independent_backend_and_two_slots_on_one_replica(self):
        iq = ROOT / "models/qwen4-35b-a3b-ud-iq4-xs.yaml"
        xl = ROOT / "models/qwen4-35b-a3b-ud-q4-k-xl.yaml"
        backend, model, _ = render(iq, "registry.example", 47)
        _, previous, _ = render(xl, "registry.example", 47)
        self.assertNotEqual(model["backend"], previous["backend"])
        self.assertEqual(model["backend_version"], "v0.7.3-ada.5-cu130")
        self.assertEqual(backend["default_version"], model["backend_version"])
        args = model["backend_parameters"]
        for flag, expected in (("--max-running", "2"), ("--prefill", "5120"),
                               ("--ram-reserve-mib", "768"), ("--vram-reserve-mib", "700"),
                               ("--vram-segment-mib", "128"), ("--max-context", "33792")):
            self.assertEqual(args.count(flag), 1)
            self.assertEqual(args[args.index(flag) + 1], expected)
        self.assertEqual(args.count("--vram-elastic"), 1)
        self.assertEqual(model["replicas"], 1)
        self.assertIsNone(model["gpu_selector"])
        self.assertEqual(Path(model["local_path"]).name, iq.stem + ".basalt")

    def test_compact_uses_main_engine_and_separate_files(self):
        compact = ROOT / "models/qwen4-35b-a3b-compact-v3-strata.yaml"
        old = ROOT / "models/qwen4-35b-a3b-ud-q4-k-xl-strata.yaml"
        _, model, _ = render(compact, "registry.example", 47)
        _, previous, _ = render(old, "registry.example", 47)
        self.assertEqual((model["replicas"], previous["replicas"]), (0, 0))
        self.assertEqual(model["backend"], previous["backend"])
        base = Path(model["local_path"]).parent
        self.assertEqual(base.name, compact.stem)
        config = json.loads((ROOT / "strata/compact-v3.json").read_text())
        self.assertEqual(config["exe"], "/opt/engine/strata")
        args = config["args"]
        for flag, relative in (("--native", "main/compact/Compact.gguf"),
                               ("--pack", "main/compact/pack"),
                               ("--ple-gguf", "Qwen4-35B-A3B-PLE-Q4.gguf"),
                               ("--draft-model", "df2.pack")):
            self.assertEqual(args[args.index(flag) + 1], str(base / relative))
        self.assertEqual(config["vision"]["model"], args[args.index("--native") + 1])
        self.assertIn("--vision", args)
        self.assertIn("--kv-grow", args)
        self.assertEqual(args.count("--spec"), 1)

    def test_local_gpu_and_parked_deployment(self):
        with self.assertRaises(ValueError):
            render(LOCAL, "registry.example", 47)
        _, m, _ = render(LOCAL, "registry.example", 47, gpu_id="new-worker:cuda:1")
        self.assertEqual(m["worker_selector"], {"worker-name": "new-worker"})
        self.assertEqual(m["gpu_selector"]["gpu_ids"], ["new-worker:cuda:1"])
        with self.assertRaises(ValueError):
            render(QWEN, "registry.example", 47, gpu_id="new-worker:cuda:1")
        config = ROOT / "models/ovisocr3.yaml"
        self.assertEqual(render(config, "registry.example", 47)[1]["replicas"], 0)
        args = render(config, "registry.example", 47, replicas=1)
        self.assertEqual(deploy(self.api, *args, apply=True)["replicas"], 1)
        backend = self.rows["inference-backends"][0]
        self.assertEqual(backend["health_check_path"], "/health")
        with self.assertRaises(ValueError):
            deploy(self.api, *render(config, "registry.example", 47), apply=True)
        backend["health_check_path"] = None
        with self.assertRaisesRegex(ValueError, "Backend mismatch: health_check_path"):
            deploy(self.api, *args, apply=True)
        self.assertEqual(len(self.posts), 2)

    def test_group_labels_and_gpu_counts_leave_device_choice_to_gpustack(self):
        for selector in (None, {}, {"gpu_ids": []}, {"gpu_ids": [], "gpus_per_replica": 1},
                         {"gpus_per_replica": 2}, {"gpu_ids": None, "gpus_per_replica": 1}):
            with self.subTest(selector=selector):
                model = dict(self.model, worker_selector={"group": "ocr"}, gpu_selector=selector)
                expected = deepcopy(model)
                if selector is not None:
                    expected["gpu_selector"]["gpu_ids"] = []
                    expected["gpu_selector"].setdefault("gpus_per_replica", None)
                package["configure_placement"](QWEN, model, None)
                self.assertEqual(model, expected)

    def test_reject_pinning_and_malformed_selectors(self):
        for fields in ({"worker_selector": {"group": "ocr", "worker-name": "one"}},
                       {"gpu_selector": {"gpu_ids": ["one:cuda:0"]}},
                       {"gpu_selector": {"gpu_ids": ""}},
                       {"worker_selector": {"group": 1}},
                       {"gpu_selector": []},
                       {"gpu_selector": {"unknown": "one"}},
                       *({"gpu_selector": {"gpus_per_replica": x}} for x in (0, -1, 1.5, True, "1"))):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                package["configure_placement"](QWEN, dict(self.model, **fields), None)

    def test_worker_local_placeholders_do_not_grant_an_exception(self):
        local = package["yaml"].safe_load(LOCAL.read_text())["model"]
        for path, model in ((QWEN, local), (LOCAL, dict(local, local_path="/shared/weights")),
                            (LOCAL, dict(local, name="another-model"))):
            with self.subTest(path=path, name=model["name"]), self.assertRaises(ValueError):
                package["configure_placement"](path, model, "one:cuda:0")

    def test_community_defaults_and_environment_drift(self):
        config = ROOT / "models/minicpm5-15b-a2.5b-q4-k-m.yaml"
        args = render(config, None, 47)
        deploy(self.api, *args, apply=True)
        self.rows["inference-backends"][0]["default_run_command"] = "changed"
        with self.assertRaises(ValueError):
            deploy(self.api, *args, apply=True)
        args = render(ROOT / "models/unlimited-ocr-2-nfs.yaml", "registry.example", 47)
        deploy(self.api, *args, apply=True)
        self.rows["inference-backends"][1]["default_env"].clear()
        with self.assertRaises(ValueError):
            deploy(self.api, *args, apply=True)
        self.assertEqual(len(self.posts), 4)


if __name__ == "__main__":
    unittest.main()
