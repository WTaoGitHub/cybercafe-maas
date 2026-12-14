"""Offline GPUStack replay. Run with python3 -B tests/test_qwen_deployment.py."""
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path
import runpy
import unittest
from urllib.parse import urlsplit

if find_spec("yaml") is None:
    raise unittest.SkipTest("Qwen deployment tests require PyYAML")

package = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy/qwen3.5-9b-fp8/apply.py"))
deploy, render = package["deploy"], package["render"]


class DeploymentTest(unittest.TestCase):
    def setUp(self):
        self.backend, self.model = render("registry.example:5000", 47)
        self.posts = []
        self.rows = {k: [] for k in ("inference-backends", "models", "model-routes",
                                    "model-route-targets")}
        self.version = "v2.2.3"

    def api(self, path, body=None):
        if path == "/version":
            return {"version": self.version}
        if path == "/v2/clusters/47":
            return {"id": 47, "provider": "Docker", "owner_principal_id": 9}
        if body is None:
            if "model-route-targets" in path:
                self.assertIn("route_id=201&", path)
            key = urlsplit(path).path.split("/")[-1]
            return {"items": self.rows[key], "pagination": {"totalPage": 1}}
        self.posts.append(path)
        if path == "/v2/inference-backends":
            self.rows["inference-backends"].append(dict(deepcopy(body), enabled=True))
        else:
            self.assertEqual(path, "/v2/models")
            model = deepcopy(body)
            self.assertTrue(model.pop("enable_model_route"))
            self.assertEqual(model["access_policy"], "authed")
            self.assertEqual(model["cluster_id"], 47)
            self.assertNotIn("owner_principal_id", model)
            self.rows["models"].append(dict(model, id=101, owner_principal_id=9, ready_replicas=0))
            self.rows["model-routes"].append(dict(id=201, owner_principal_id=9, name=model["name"],
                                                 access_policy="authed", categories=["llm"],
                                                 generic_proxy=False))
            self.rows["model-route-targets"].append(dict(model_id=101, weight=100, state="unavailable"))

    def apply(self):
        return deploy(self.api, self.backend, self.model, apply=True)

    def test_preview_create_and_repeat(self):
        self.assertEqual(deploy(self.api, self.backend, self.model)["action"], "create")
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
        self.assertEqual(self.apply()["action"], "matched")
        self.assertEqual(self.posts, ["/v2/inference-backends", "/v2/models"])

    def test_reuse_pinned_version_despite_other_default(self):
        self.api("/v2/inference-backends", self.backend)
        self.rows["inference-backends"][0]["default_version"] = "0.22.1-r1"
        self.posts.clear()
        self.apply()
        self.assertEqual(self.posts, ["/v2/models"])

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
        self.version = "v2.3.1"
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(self.posts)
        for registry in ("https://registry.example", "user:pass@host", "host/path", "host:99999"):
            with self.assertRaises(ValueError):
                render(registry, 42)
        with self.assertRaises(ValueError):
            package["client"]("http://remote.example", None)


if __name__ == "__main__":
    unittest.main()
