"""Isolated E18 paired runs. See results/e18-phase1/README.md. Never takes a live DSN or URL."""
import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import io
import json
import math
import os
from pathlib import Path
import resource
import secrets
import shutil
import socket
import subprocess
import sys
import time

import httpx
import psycopg
import uvicorn
from fastapi import FastAPI, Request, Response
from PIL import Image

from maas_bench.arrivals import drive
from maas_bench.sync_load import sync_ocr_body
from maas_platform.auth import AuthConnector
from maas_platform.config import Settings
from maas_platform.service import TaskService

API, MOCK, PG = 49721, 49722, 49723
HOST = "127.0.0.1"
MODELS = ["ocr.e18a", "ocr.e18b"]
LATENCY = 0.30
clock = time.monotonic


def gateway():
    app = FastAPI()

    @app.get("/v2/models")
    async def listing(request: Request):
        if "watch" in request.query_params:
            return Response(status_code=503)
        rows = [dict(id=i, cluster_id=1, owner_principal_id=7, replicas=4, ready_replicas=4)
                for i in (1, 2)]
        return {"items": rows, "pagination": {"totalPage": 1, "total": 2}}

    @app.get("/v1/models")
    @app.get("/token-auth")
    async def auth():
        return {"data": []}

    @app.post("/v1/chat/completions")
    async def infer(request: Request):
        await request.body()
        await asyncio.sleep(LATENCY)
        lines = [{"text": "ok", "score": 0.9, "box": [[0, 0], [2, 0], [2, 2], [0, 2]]}]
        return {"choices": [{"message": {"content": json.dumps(dict(lines=lines, text="ok", elapsed_ms=300, node="mock"))}}]}

    return app


def configure(root):
    creds, pools, models = [], {}, {}
    for i, model in enumerate(MODELS, 1):
        name = f"test_agent_e18_{i}"
        key = root / name
        key.write_text(secrets.token_hex(24))
        creds.append(dict(id=name, project=name, secret_file=str(key), models=MODELS))
        pools[model] = dict(cluster_id=1, owner_principal_id=7, model_id=i,
                            routes={model: i}, queue_limit=200, sync_percent=25)
        models[model] = dict(driver="gpustack.ocr", revision="e18", max_runtime_s=30,
                             upstream_model=f"route-{i}")
    (root / "bindings").write_text(json.dumps(dict(credentials=creds)))
    (root / "catalog").write_text(json.dumps(models))
    (root / "policy").write_text(json.dumps(dict(replica_source="gpustack_ready", pools=pools)))
    (root / "pepper").write_text(secrets.token_hex(24))


def settings(root, isolated_socket=False):
    # Only the socket in our new, mode 0700 directory is reachable.
    dsn = psycopg.conninfo.make_conninfo(host="/pg-socket" if isolated_socket else str(root), port=PG, dbname="e18_test", user="e18")
    return Settings(dsn, root / "artifacts", f"http://{HOST}:{MOCK}", root / "bindings",
                    root / "catalog", root / "pepper", capacity_policy_file=root / "policy",
                    max_running=8, max_project_running=8, executor_slots=8)


def select_output(mode):
    """Test-only controls after dequeue. No per-event clocks or request instrumentation."""
    from maas_platform import diagnostics as diag

    if mode == "full":
        return
    output = diag._Writer.output

    def consume(self, at, event, fields):
        # Keep the readiness handshake and loss alarms visible in both controls.
        if event in ("executor_started", "log_dropped"):
            return output(self, at, event, fields)
        if mode == "encode":
            try:
                data = diag._encode(self.role, at, event, fields)
                if len(data) > (diag.PUBLISHED_LIMIT if event == diag.PUBLISHED else diag.LIMIT):
                    return "oversize"
            except Exception:
                return "encode"
        return None

    diag._Writer.output = consume


def child(role, root, args):
    if role == "gateway":
        uvicorn.run(gateway(), host=HOST, port=MOCK, access_log=False)
        return
    if args.isolated_socket:
        # Fix both roles at eight slots despite changing host memory.
        resource.setrlimit(resource.RLIMIT_NOFILE, (96, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    if args.output_mode:
        select_output(args.output_mode)
    if args.recovery_probe:
        import e18_recovery_probe as recovery
        if args.candidate:
            recovery.install_writer(root, role, args.recovery_probe)
        if role == "api":
            recovery.install_api(root, args.candidate)
    if args.bypass_events:
        from e18_attribution import bypass_events
        bypass_events()
    cfg = settings(root, args.isolated_socket)
    Settings.from_env = classmethod(lambda cls: cfg)
    if role == "api":
        if args.profile_api:
            from e18_api_probe import install
            install(root)
        if args.candidate:
            uvicorn.run("maas_platform.api_entry:create_deployed_app", factory=True,
                        host=HOST, port=API, access_log=False)
        else:
            uvicorn.run("maas_platform.api:create_app", factory=True, host=HOST, port=API)
    elif role == "observer":
        from maas_platform import observe
        os.environ["MAAS_CAPACITY_POLICY_FILE"] = str(cfg.capacity_policy_file)
        os.environ["MAAS_CAPACITY_GPUSTACK_KEY_FILE"] = str(root / "test_agent_e18_1")
        sys.argv = ["observe", "--loop", "--output", str(root / "monitor")]
        observe.main()
    elif role == "executor":
        from maas_platform import worker
        worker.main()


def wait_ready(procs, ready):
    for _ in range(150):
        if any(p.poll() is not None for p in procs.values()):
            raise RuntimeError("Service exited during startup")
        try:
            if ready():
                return
        except httpx.ConnectError:
            pass
        time.sleep(.1)
    raise TimeoutError("Service startup")


def run(args):
    root = args.directory.resolve()
    root.mkdir(mode=0o700)
    print("driver", os.getpid(), flush=True)
    for port in [API, MOCK]:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((HOST, port))
            sock.listen(1)
    configure(root)
    cfg = settings(root, args.isolated_socket)
    pg = str(root / "pg")
    procs = {}
    with ExitStack() as stack:
        log = stack.enter_context((root / "pg.log").open("wb"))

        def command(*cmd):
            subprocess.run(cmd, stdout=log, stderr=log, check=True)

        if args.isolated_socket:
            if not Path('/.dockerenv').exists() or not Path('/pg-socket/.s.PGSQL.49723').is_socket():
                raise RuntimeError("Requires isolated test container")
            with psycopg.connect(cfg.database_url) as check:
                if check.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0]:
                    raise RuntimeError("Test DB must be empty")
        else:
            command("initdb", "-D", pg, "-U", "e18", "-A", "trust", "--locale=C", "-E", "UTF8")
            command("pg_ctl", "-D", pg, "-l", str(root / "postgres.log"), "-o",
                    f"-h '' -k '{root}' -p {PG}", "-w", "start")
            stack.callback(command, "pg_ctl", "-D", pg, "-m", "fast", "-w", "stop")
            print("postgres", (root / "pg/postmaster.pid").read_text().splitlines()[0], flush=True)
            command("createdb", "-h", str(root), "-p", str(PG), "-U", "e18", "e18_test")
        svc = TaskService(cfg, AuthConnector(cfg))
        stack.callback(svc.auth.client.close)
        svc.db.migrate()
        svc.pause(True)
        db = stack.enter_context(psycopg.connect(cfg.database_url, autocommit=True))
        client = stack.enter_context(httpx.Client(base_url=f"http://{HOST}:{API}",
                                                   timeout=15, trust_env=False))

        def stop(proc):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=45)

        def launch(role):
            out = stack.enter_context((root / (role + ".log")).open("wb"))
            proc = subprocess.Popen([sys.executable, "-B", __file__, str(root), "--child", role,
                                     *(["--isolated-socket"] if args.isolated_socket else []),
                                     *(["--candidate"] if args.candidate else []),
                                     *(["--bypass-events"] if args.bypass_events else []),
                                     *(["--profile-api"] if args.profile_api else []),
                                     *(["--output-mode", args.output_mode] if args.output_mode else []),
                                     *(["--recovery-probe", args.recovery_probe] if args.recovery_probe else [])],
                                    stdout=out, stderr=out)
            procs[role] = proc
            stack.callback(stop, proc)
            print(role, proc.pid, flush=True)

        launch("gateway")
        wait_ready(procs, lambda: httpx.get(cfg.gpustack_url + "/v1/models", trust_env=False).is_success)
        launch("observer")
        wait_ready(procs, lambda: db.execute("SELECT generation FROM capacity_snapshot").fetchone())
        budget = db.execute("SELECT budget FROM capacity_snapshot").fetchone()[0]
        if budget["global"]["total"] != 8 or budget["global"]["async_limit"] != 6:
            raise RuntimeError("Unexpected capacity")
        svc.set_capacity_mode(True)
        svc.pause(False)
        launch("api")
        wait_ready(procs, lambda: client.get("/healthz").is_success)
        launch("executor")
        wait_ready(procs, lambda: b"executor_started" in (root / "executor.log").read_bytes())
        client_rows = measure(args, root, client, db, procs, cfg)
    if args.recovery_probe:
        from e18_recovery_probe import join
        join(root, client_rows)
    summary = json.loads((root / "summary.json").read_text())
    summary["candidate"] = args.candidate
    if args.output_mode:
        summary["output_mode"] = args.output_mode
    if args.recovery_probe:
        summary["probe"] = args.recovery_probe
    summary["bypass_events"] = args.bypass_events
    if args.profile_api and not (root/"timing.json").is_file():
        raise RuntimeError("Missing API timing sample")
    summary["exit"] = {k:p.returncode for k,p in procs.items()}
    if args.candidate:
        for role in ("api", "observer", "executor"):
            rows = [json.loads(line) for line in (root / (role+".log")).read_bytes().splitlines()
                    if line.startswith(b'{')]
            if args.bypass_events or args.output_mode in ("encode", "drain"):
                expected = ["executor_started"] if role == "executor" else []
                if [r["event"] for r in rows] != expected:
                    raise RuntimeError("Unexpected events in negative control")
            summary["log_counts"][role] = dict(Counter(r["event"] for r in rows))
            summary["log_counts"][role]["lost"] = sum(
                r["count"] for r in rows if r["event"] == "log_dropped")
    (root / "summary.json").write_text(json.dumps(summary, indent=2)+"\n")
    # Remove only assets generated under the new private test directory.
    for filename in ("pepper", "test_agent_e18_1", "test_agent_e18_2", "bindings", "catalog", "policy",
                     "pg.log", "postgres.log", *(f"{role}.log" for role in procs)):
        (root / filename).unlink(missing_ok=True)
    for name in ("artifacts", "monitor", "pg"):
        if (root / name).exists():
            shutil.rmtree(root / name)


def distribution(values):
    ms = sorted(v * 1000 for v in values)
    if not ms:
        return {}
    return {k: round(ms[math.ceil(len(ms) * p) - 1], 2)
            for k, p in (("p50", .50), ("p95", .95), ("p99", .99), ("max", 1))}


def measure(args, root, client, db, procs, cfg):
    from maas_platform.controller_capacity import local_slots
    from maas_platform.document_ocr import MAX_RENDERED_REQUEST_BYTES
    from maas_platform.capacity_admission import follows_ready_capacity
    if not follows_ready_capacity(cfg):
        raise RuntimeError("Ready capacity required")
    limit = 2 * (max(cfg.max_input_bytes, MAX_RENDERED_REQUEST_BYTES) + cfg.max_output_bytes)
    if args.isolated_socket:
        resource.setrlimit(resource.RLIMIT_NOFILE, (96, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    summary = dict(python=sys.version.split()[0], uvicorn=uvicorn.__version__,
                   nofile=resource.getrlimit(resource.RLIMIT_NOFILE),
                   slots=[local_slots(4*cfg.max_input_bytes + 2*cfg.max_output_bytes, 8),
                          local_slots(limit, 8)], phases={})
    if args.isolated_socket:
        resource.setrlimit(resource.RLIMIT_NOFILE, (1024, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    image = io.BytesIO()
    Image.new("RGB", (4, 3), "white").save(image, format="PNG")
    auth, assets = [], []
    for i in (1, 2):
        headers = {"Authorization": "Bearer " + (root / f"test_agent_e18_{i}").read_text()}
        auth.append(headers)
        upload = client.post("/maas/v1/artifacts", headers={**headers, "Content-Type": "image/png"},
                             content=image.getvalue())
        assets.append(upload.raise_for_status().json()["id"])
    bodies = [sync_ocr_body(model, image.getvalue()) for model in MODELS]
    calls, polls, completions, pending = [], [], [], []
    client_rows = []
    # Single isolated database per run. Take one consistent snapshot for both projects.
    def snapshot():
        t = clock()
        a, s, ready, pools, generation, fresh = db.execute("""
          SELECT ARRAY(SELECT id FROM tasks WHERE state='SUCCEEDED'),
            (SELECT count(*) FROM sync_activity WHERE outcome='SUCCEEDED'),
            count(*) FILTER (WHERE state='QUEUED' AND next_run<=now() AND deadline>now()),
            count(DISTINCT model) FILTER (WHERE state='QUEUED' AND next_run<=now() AND deadline>now()),
            (SELECT generation FROM capacity_snapshot),
            (SELECT expires_at>clock_timestamp() FROM capacity_snapshot) FROM tasks
        """).fetchone()
        return dict(start=t, end=clock(), ids=set(a), sync=s, ready=ready, pools=pools,
                    generation=generation, fresh=fresh)

    def observe(task, project, row):
        path = "/maas/v1/tasks/" + task
        until = clock() + 120
        while clock() < until:
            time.sleep(.5)
            t = clock()
            result = client.get(path + "?include_result=false", headers=auth[project])
            elapsed = clock() - t
            polls.append((t, elapsed))
            if args.recovery_probe:
                client_rows.append((result.headers["x-request-id"], "poll", t, elapsed))
            data = result.raise_for_status().json()
            if data["status"] in ("CANCELLED", "FAILED"):
                raise RuntimeError((data["status"], data["error"]["code"]))
            if data["status"] == "SUCCEEDED":
                row["observed"] = clock() - row["start"]
                for label, url in (("download", "/maas/v1/artifacts/" + data["result_artifact_id"]),
                                   ("usage", path + "/usage")):
                    t = clock()
                    value = client.get(url, headers=auth[project]).raise_for_status().json()
                    if label == "download" and value["outputs"]["lines"][0]["text"] != "ok":
                        raise RuntimeError("Wrong output")
                    if label == "usage" and value["source_id"] != task:
                        raise RuntimeError("Wrong usage")
                    row[label] = clock() - t
                return
        raise TimeoutError("Unfinished task")

    def phase(name, rate, duration, at):
        def invoke(i):
            project, model = i // 4 % 2, i // 2 % 2
            row = dict(phase=name, kind="async" if i % 2 else "sync", start=clock())
            calls.append(row)
            if i % 2:
                resp = client.post("/maas/v1/tasks", headers={**auth[project],
                                   "Idempotency-Key": f"test_agent_e18_{name}_{i}"},
                                   json={"model": MODELS[model], "timeout_seconds": 120, "max_attempts": 1,
                                         "input": {"image": {"artifact_id": assets[project]}}})
            else:
                resp = client.post("/maas/v1/chat/completions", headers=auth[project], json=bodies[model])
            row.update(status=resp.status_code, elapsed=clock()-row["start"])
            if resp.status_code == 202 and i % 2:
                if args.recovery_probe:
                    client_rows.append((resp.headers["x-request-id"], "submit", row["start"], row["elapsed"]))
                pending.append(readers.submit(observe, resp.json()["id"], project, row))
            elif resp.status_code == 200 and not i % 2:
                if not resp.headers.get("X-Usage-ID"):
                    raise RuntimeError("Missing usage")
                completions.append(clock())
            elif resp.status_code == 429:
                row["error"] = resp.json()["error"]["code"]
            else:
                raise RuntimeError(f"{name} unexpected HTTP {resp.status_code}")
        time.sleep(max(0, at-clock()))
        start = clock()
        result = drive(invoke, clients=16, seconds=duration, rate=rate)
        if result["state"] != "COMPLETE":
            raise RuntimeError((name, result["state"], len(result["unsent"]), result["late_sent_calls"]))
        return dict(rate=rate, seconds=duration, count=result["actual_completed_calls"],
                    offset_ms=round((start-at)*1000, 2),
                    late_ms=distribution(r["lateness_seconds"] for r in result["records"]))

    with ThreadPoolExecutor(32) as readers, ThreadPoolExecutor(4) as senders:
        phase("warm", 8, 2, clock())
        for future in pending:
            future.result()
        print("warmup passed", flush=True)
        # Separate clocks keep response times from shifting the next scheduled arrival.
        start = clock() + .2
        if args.profile_api or args.recovery_probe:
            summary["profile_start"] = start
        burst = start + args.seconds
        recovery = burst + 10
        phases = [("steady", args.rate, args.seconds, start), ("burst", args.burst, 10, burst),
                  ("recovery", args.rate, 30, recovery)]
        futures = {p[0]: senders.submit(phase, *p) for p in phases}
        samples = []
        resources = {k: dict(peak_rss_kib=0, cpu_time="") for k in procs}
        for n in range((args.seconds + 40)*5 + 1):
            target = start + n/5
            time.sleep(max(0, target-clock()))
            item = snapshot()
            if n in ((args.seconds+4)*5, (args.seconds+9)*5):
                item["next"] = len(snapshot()["ids"] - item["ids"])
            item["target"] = target
            samples.append(item)
            if n % 5 == 0:
                if args.isolated_socket:
                    result = ""
                    for proc in procs.values():
                        fields = Path(f"/proc/{proc.pid}/stat").read_text().split()
                        used = (int(fields[13]) + int(fields[14])) / os.sysconf("SC_CLK_TCK")
                        rss = int(fields[23]) * os.sysconf("SC_PAGE_SIZE") // 1024
                        result += f"{proc.pid} {rss} {used}\n"
                else:
                    result = subprocess.check_output(["ps", "-o", "pid=,rss=,time=", "-p",
                        ",".join(str(p.pid) for p in procs.values())], text=True)
                for line in result.splitlines():
                    pid, rss, used = line.split()
                    key = next(k for k,p in procs.items() if p.pid == int(pid))
                    stats = resources[key]
                    stats.update(peak_rss_kib=max(stats["peak_rss_kib"], int(rss)), cpu_time=used)
                    if n % 150 == 0 or n == (args.seconds + 40)*5:
                        stats.setdefault("rss_kib", []).append(int(rss))
            if n % 25 == 0:
                print("elapsed", n//5, "sync", item["sync"], "async", len(item["ids"]),
                      "ready", item["ready"], flush=True)
        for name, future in futures.items():
            summary["phases"][name] = future.result()
        for future in pending:
            future.result()
    for name, values in summary["phases"].items():
        for kind in ("sync", "async"):
            rows = [x for x in calls if x["phase"] == name and x["kind"] == kind]
            good = [x for x in rows if x["status"] < 300]
            values[kind] = dict(status=dict(Counter(x["status"] for x in rows)),
                                errors=dict(Counter(x["error"] for x in rows if "error" in x)),
                                **{k: distribution(r[k] for r in good if k in r)
                                   for k in ("elapsed", "observed", "download", "usage")})
    def window(first, last):
        a, b = samples[first*5], samples[last*5]
        span = samples[first*5:last*5+1]
        async_n = len(b["ids"] - a["ids"])
        sync_n = sum(a["target"] <= t < b["target"] for t in completions)
        return dict(sync=sync_n, db_sync=b["sync"]-a["sync"], async_count=async_n,
                    success_rps=round((sync_n+async_n)/(last-first), 3),
                    ready_min=min(r["ready"] for r in span), ready_max=max(r["ready"] for r in span),
                    ready_end=b["ready"], both_pools=sum(r["pools"]==2 for r in span),
                    adjacent_async=[r.get("next") for r in (a,b)], samples=len(span), boundary_ms=[round(1000*(r["end"]-r["target"]), 2) for r in (a,b)])
    final = snapshot()
    # These are differences between existing DB timestamps, not transaction commit times.
    queues = db.execute("""SELECT split_part(t.idempotency_key, '_', 4),
        extract(epoch FROM a.started_at - t.created_at)::float8
        FROM tasks t JOIN task_attempts a ON a.task_id=t.id AND a.attempt=1""").fetchall()
    for name, phase_stats in summary["phases"].items():
        phase_stats["queue_ms"] = distribution(x for phase, x in queues if phase == name)
    summary["max_sample_offset_ms"] = round(max((r["end"]-r["target"])*1000 for r in samples), 2)
    if args.output_mode:
        # Reuse client timestamps only after all requests have completed.
        summary["recovery_latency"] = {}
        submits = [(r["start"], r["elapsed"]) for r in calls if r["kind"] == "async"]
        empty = next((r["target"] for r in samples if r["target"] >= recovery and not r["ready"]),
                     recovery + 30)
        for key, left, right in (("all", recovery, recovery + 30),
                                 ("first10", recovery, recovery + 10),
                                 ("last20", recovery + 10, recovery + 30),
                                 ("backlog", recovery, empty),
                                 ("after", empty, recovery + 30)):
            row = {}
            for kind, readings in (("submit", submits), ("poll", polls)):
                values = [v for at, v in readings if left <= at < right]
                row[kind] = dict(n=len(values), **distribution(values))
            summary["recovery_latency"][key] = row
    summary["input"] = dict(mock_ms=LATENCY*1000, models=len(MODELS), projects=len(auth),
                            image_bytes=len(image.getvalue()), poll_delay_ms=500)
    summary.update(resources=resources, steady_window=window(2, args.seconds),
                   drain_ready_s=next((round(r["target"]-recovery,1) for r in samples if r["target"]>=recovery and not r["ready"]),None),
                   burst_window=window(args.seconds+4, args.seconds+9),
                   recovery_window=window(args.seconds+10, args.seconds+40),
                   polling_ms=distribution(t for _, t in polls), polls=len(polls),
                   polling_by_start={name: distribution(t for at, t in polls if left <= at < right)
                                     for name, left, right in (('steady', start, burst),
                                                               ('burst', burst, recovery),
                                                               ('recovery', recovery, recovery+30))},
                   all_fresh=all(r["fresh"] for r in samples), generations=final["generation"],
                   total_sync=final["sync"], total_async=len(final["ids"]),
                   usage=db.execute("SELECT count(*) FROM ocr_usage_records").fetchone()[0],
                   unknown=db.execute("""SELECT (SELECT count(*) FROM sync_activity WHERE state='UNKNOWN')
                        + (SELECT count(*) FROM backend_activity WHERE state='UNKNOWN')""").fetchone()[0],
                   logs={name:(root/(name+".log")).stat().st_size for name in procs})
    if (not summary["all_fresh"] or summary["unknown"] or
            final["sync"] + len(final["ids"]) != summary["usage"] or
            summary["usage"] != sum(r["status"] < 300 for r in calls) or
            any(proc.poll() is not None for proc in procs.values())):
        raise RuntimeError("Inconsistent totals, freshness or service failure")
    summary["log_counts"] = {}
    for role in ("api", "observer", "executor"):
        data = (root / (role + ".log")).read_bytes()
        summary["log_counts"][role] = {key: data.count(key.encode()) for key in
            ("capacity_published {", "capacity_transport {", "capacity_admission {", 'HTTP/1.1" ')}
    (root / "summary.json").write_text(json.dumps(summary, indent=2)+"\n")
    print(summary["steady_window"], summary["burst_window"], flush=True)
    return client_rows


if __name__ == "__main__":
    os.umask(0o077)
    for name in list(os.environ):
        if name.startswith(("PG", "MAAS_", "E17_")):
            del os.environ[name]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--child", choices=["gateway", "observer", "api", "executor"], help=argparse.SUPPRESS)
    parser.add_argument("--isolated-socket", action="store_true",
                        help="use a disposable, empty e18_test in an isolated Linux container")
    parser.add_argument("--candidate", action="store_true")
    parser.add_argument("--rate", type=float, default=9.6)
    parser.add_argument("--seconds", type=int, default=50)
    parser.add_argument("--burst", type=int, default=26)
    probe = parser.add_mutually_exclusive_group()
    probe.add_argument("--profile-api", action="store_true", help="instrument a separate candidate pass")
    probe.add_argument("--bypass-events", action="store_true", help="candidate negative control only")
    probe.add_argument("--recovery-probe", choices=("base", "full", "drain", "noqueue"),
                       help="match client, API and writer timing for the recovery experiment")
    probe.add_argument("--output-mode", choices=("full", "encode", "drain"),
                       help="candidate output comparison without API or writer timing hooks")
    args = parser.parse_args()
    if args.recovery_probe and args.candidate == (args.recovery_probe == "base"):
        parser.error("use base with the original, other recovery probes with --candidate")
    if (args.bypass_events or args.profile_api or args.output_mode) and not args.candidate:
        parser.error("attribution requires --candidate")
    if args.child:
        child(args.child, args.directory, args)
    else:
        if not (2 <= args.rate <= 40 and 5 <= args.seconds <= 300 and 10 <= args.burst <= 80):
            parser.error("Out of bounds")
        if not all(c.isalnum() or c in "/._-" for c in str(args.directory.resolve())):
            parser.error("Use a simple short directory path")
        run(args)
