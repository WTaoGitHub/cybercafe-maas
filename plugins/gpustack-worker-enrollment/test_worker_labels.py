"""Offline checks for the cluster 2 label policy. Run with python -B -m unittest test_worker_labels."""

from types import SimpleNamespace
import unittest

from maas_worker_labels import update_gpu_labels


GPU = "GPU-aabbccdd-1111-2222-3333-444444444444"


def device(name="NVIDIA GeForce RTX 5070", mib=12227, **fields):
    data = dict(name=name, uuid=GPU.upper(), vendor="NVIDIA",
                memory=SimpleNamespace(total=mib << 20, used=100 << 20))
    return SimpleNamespace(**{**data, **fields})


class WorkerLabelsTest(unittest.TestCase):
    def setUp(self):
        self.original = {"worker-name": GPU, "pool": "video", "arch": "amd64"}
        self.worker = SimpleNamespace(cluster_id=2, external_id=GPU, labels=self.original)

    def report(self, *devices):
        update_gpu_labels(self.worker, SimpleNamespace(gpu_devices=list(devices)))

    def test_first_valid_report_and_repeated_status(self):
        self.report()
        self.assertIs(self.worker.labels, self.original)
        card = device()
        self.report(card)
        labels = self.worker.labels
        self.assertIsNot(labels, self.original)
        self.assertEqual(labels, {**self.original, "gpu-vendor": "nvidia",
                                  "gpu-model": "5070", "gpu-memory": "12g"})
        card.memory.used += 5 << 30
        self.report(card)
        self.assertIs(self.worker.labels, labels)
        self.report(device(memory=None))
        self.assertIs(self.worker.labels, labels)

    def test_refresh_hardware_keys_only(self):
        for name, mib, model, memory in (
            ("RTX 4070", 12288, "4070", "12g"),
            ("NVIDIA GeForce RTX 4080", 16376, "4080", "16g"),
            ("NVIDIA GeForce RTX 4080 SUPER", 16376, "4080-super", "16g"),
            ("GeForce RTX 5070Ti", 16376, "5070-ti", "16g"),
            ("  NVIDIA  RTX 4070 Ti Super ", 16376, "4070-ti-super", "16g"),
        ):
            with self.subTest(name=name):
                self.worker.labels = {**self.original, "gpu-model": "old", "gpu-memory": "8g"}
                self.report(device(name, mib))
                self.assertEqual(self.worker.labels, {**self.original, "gpu-vendor": "nvidia",
                                                      "gpu-model": model, "gpu-memory": memory})

    def test_other_clusters_and_unbound_workers(self):
        for cluster, binding in ((1, GPU), (3, GPU), (2, None), (2, "GPU-different")):
            self.worker.cluster_id, self.worker.external_id = cluster, binding
            self.report(device())
            self.assertIs(self.worker.labels, self.original)

    def test_incomplete_unknown_or_ambiguous_report_keeps_existing_labels(self):
        self.report(device("RTX 4080", 16376))
        labels = self.worker.labels
        update_gpu_labels(self.worker, None)
        update_gpu_labels(self.worker, SimpleNamespace(gpu_devices=None))
        self.report(device(), device("RTX 4080"))
        self.assertIs(self.worker.labels, labels)
        for card in (device(uuid=None), device(vendor="amd"), device(vendor=""), device(""),
                     device("RTX 5070 Laptop GPU"), device("Unknown"), device(memory=None),
                     device(memory=SimpleNamespace(total=None)), device(mib=0), device(mib=-1)):
            with self.subTest(card=card):
                self.report(card)
                self.assertIs(self.worker.labels, labels)
