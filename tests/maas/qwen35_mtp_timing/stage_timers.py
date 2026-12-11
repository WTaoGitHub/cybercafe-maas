"""Qwen stage timers for vLLM 0.34.0 in eager mode, installed as sitecustomize.

Start the test instance with this file named sitecustomize.py on PYTHONPATH.
The QTIME log contains timing and token counts only. Take cumulative GPU
counter differences across an idle boundary, and slice completed requests at
the same boundary. CUDA event durations measure current-stream elapsed time.
"""
import functools
import importlib.machinery
import json
import sys
import threading
import time
from collections import defaultdict, deque


def emit(kind, values):
    print("QTIME_" + kind, json.dumps(values, separators=(",", ":")), flush=True)


def install_requests(module):
    cls = module.IterationStats
    original = cls.update_from_finished_request

    @functools.wraps(original)
    def observed(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        req = kwargs["req_stats"] if "req_stats" in kwargs else args[4]
        f = self.finished_requests[-1]
        emit("REQ", [f.num_prompt_tokens, f.num_generation_tokens, f.queued_time,
                     req.first_token_latency, f.prefill_time, f.decode_time,
                     f.mean_time_per_output_token, f.num_preemptions])
        return result

    cls.update_from_finished_request = observed


def install_gpu(module):
    import torch

    cls = module.GPUModelRunner
    original = cls.execute_model
    pending = deque()
    totals = defaultdict(lambda: [0, 0.0])
    stop_lock = threading.Lock()

    def report():
        while True:
            time.sleep(1)
            changed = False
            while pending:
                key, start, end = pending[0]
                if not end.query():
                    break
                pending.popleft()
                totals[key][0] += 1
                totals[key][1] += start.elapsed_time(end)
                changed = True
            if changed:
                emit("GPU", dict(totals))

    def observe(obj, name, label, runner):
        function = getattr(obj, name)

        @functools.wraps(function)
        def measured(*args, **kwargs):
            start = torch.cuda.Event(enable_timing=True)
            end = torch.cuda.Event(enable_timing=True)
            start.record()
            value = function(*args, **kwargs)
            end.record()
            pending.append((label + "_" + runner.qtime_batch, start, end))
            return value

        setattr(obj, name, measured)

    @functools.wraps(original)
    def execute(self, scheduler_output, *args, **kwargs):
        tokens = scheduler_output.num_scheduled_tokens
        dummy = kwargs.get("dummy_run", args[1] if len(args) > 1 else False)
        if tokens and not dummy:
            if not hasattr(self, "qtime_batch"):
                observe(self.model, "forward", "target", self)
                observe(self, "sample", "sampling", self)
                if self.speculator is not None:
                    observe(self.speculator, "propose", "draft", self)
                    if hasattr(self.speculator, "prepare_propose"):
                        observe(self.speculator, "prepare_propose", "draftprep", self)
                if stop_lock.acquire(blocking=False):
                    threading.Thread(target=report, daemon=True).start()
            drafts = scheduler_output.scheduled_spec_decode_tokens
            long_prefill = any(n > 1 + len(drafts.get(r, ())) for r, n in tokens.items())
            self.qtime_batch = "mixed" if long_prefill else "decode"
        return original(self, scheduler_output, *args, **kwargs)

    cls.execute_model = execute


INSTALLERS = {"vllm.v1.metrics.stats": install_requests,
              "vllm.v1.worker.gpu.model_runner": install_gpu}


class TimingFinder:
    def find_spec(self, fullname, path=None, target=None):
        if fullname not in INSTALLERS:
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None:
            return None
        execute = spec.loader.exec_module

        def load(module):
            execute(module)
            INSTALLERS[fullname](module)

        spec.loader.exec_module = load
        return spec


sys.meta_path.insert(0, TimingFinder())
