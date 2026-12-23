"""Test-only timing for the isolated E18 recovery benchmark. No application imports this module."""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import json
import time

import anyio.to_thread
import psycopg

clock = time.monotonic
current = ContextVar("e18_request", default=None)


def install_writer(root, role, mode):
    """Keep collection and validation identical. Always preserve readiness and loss reporting."""
    from maas_platform import diagnostics as diag

    init, output, stop = diag._Writer.__init__, diag._Writer.output, diag.stop
    encode, write = diag._encode, diag._write
    stamps, events = deque(), []
    parts = [0., 0.]

    def measure(fn, index):
        def timed(*args):
            start = clock()
            result = fn(*args)
            parts[index] = clock() - start
            return result
        return timed

    def initialize(self, *args):
        init(self, *args)
        enqueue = self.queue.put_nowait

        def put(item):
            # Called under the existing producer lock. No fields retained.
            start = clock()
            if mode == "noqueue" and item[1] != "executor_started":
                events.append((start, 0., 0., 0., 0., 0.))
                return
            stamps.append(start)
            try:
                enqueue(item)
            except Exception:
                stamps.pop()
                raise

        self.queue.put_nowait = put

    def consume(self, at, event, fields):
        if event in ("executor_started", "log_dropped"):
            if event == "executor_started":
                stamps.popleft()
            return output(self, at, event, fields)
        start = clock()
        cpu = time.thread_time()
        enqueued = stamps.popleft()
        parts[0] = parts[1] = 0.
        result = output(self, at, event, fields) if mode == "full" else None
        events.append((start, start-enqueued, *parts, clock()-start, time.thread_time()-cpu))
        return result

    def finish():
        stop()
        if stamps or diag._writer.thread.is_alive() or diag._writer.losses:
            raise RuntimeError("Incomplete writer profile")
        (root / (role + "-writer.json")).write_text(json.dumps(events))

    diag._Writer.__init__, diag._Writer.output, diag.stop = initialize, consume, finish
    diag._encode, diag._write = measure(encode, 0), measure(write, 1)


def install_api(root, candidate):
    """Join worker-side durations to a request across AnyIO's copied context."""
    from maas_platform.db import Database
    if candidate:
        from maas_platform import api_entry as entry
        name = "create_deployed_app"
    else:
        from maas_platform import api as entry
        name = "create_app"

    factory, connect, execute = getattr(entry, name), psycopg.connect, psycopg.Connection.execute
    transaction, run = Database.transaction, anyio.to_thread.run_sync
    rows = {}

    def timed_connect(*args, **kwargs):
        start = clock()
        conn = connect(*args, **kwargs)
        row = current.get()
        if row is not None:
            row["connect"] += clock() - start
            row["connections"] += 1
        return conn

    def timed_execute(self, query, *args, **kwargs):
        row = current.get()
        if row is None:
            return execute(self, query, *args, **kwargs)
        start = clock()
        result = execute(self, query, *args, **kwargs)
        elapsed = clock() - start
        row["sql"] += elapsed
        if isinstance(query, str) and "FROM maintenance" in query and "FOR UPDATE" in query:
            row["maintenance"] += elapsed
        return result

    @contextmanager
    def timed_transaction(*args, **kwargs):
        row = current.get()
        if row is None:
            with transaction(*args, **kwargs) as conn:
                yield conn
            return
        start = clock()
        with transaction(*args, **kwargs) as conn:
            yield conn
            before_exit = clock()
        end = clock()
        row["transaction"] += end - start
        row["exit"] += end - before_exit

    async def dispatch(fn, *args, **kwargs):
        row = current.get()
        if row is None:
            return await run(fn, *args, **kwargs)
        submitted = clock()

        def worker(*values):
            row["dispatch"] += clock() - submitted
            row["workers"] += 1
            try:
                return fn(*values)
            finally:
                row["returned"] = clock()

        value = await run(worker, *args, **kwargs)
        row["resume"] += clock() - row.pop("returned")
        return value

    def profiled():
        app = factory()

        async def wrapper(scope, receive, send):
            if scope["type"] == "lifespan":
                try:
                    await app(scope, receive, send)
                finally:
                    (root / "server.json").write_text(json.dumps(rows))
                return
            path = scope.get("path", "")
            if not (path == "/maas/v1/tasks" or
                    (path.startswith("/maas/v1/tasks/") and path.count("/") == 4)):
                return await app(scope, receive, send)
            row = dict(start=clock(), connections=0, connect=0., transaction=0., exit=0.,
                       sql=0., maintenance=0., workers=0, dispatch=0., resume=0.)
            token = current.set(row)
            try:
                await app(scope, receive, send)
                row["end"] = clock()
                rows[scope["state"]["request_id"]] = row
            finally:
                current.reset(token)

        return wrapper

    setattr(entry, name, profiled)
    psycopg.connect, psycopg.Connection.execute = timed_connect, timed_execute
    Database.transaction, anyio.to_thread.run_sync = timed_transaction, dispatch


def join(root, client_rows):
    """Keep only numeric timings and endpoint category after matching on synthetic IDs."""
    path = root / "server.json"
    server = json.loads(path.read_text())
    merged = []
    for rid, endpoint, start, elapsed in client_rows:
        row = server.pop(rid)
        if row["connections"] != 1 or not row["workers"]:
            raise RuntimeError("Missing worker or database measurement")
        merged.append(dict(row, endpoint=endpoint, client_start=start, elapsed=elapsed))
    if server:
        raise RuntimeError("Unmatched request timing")
    (root / "requests.json").write_text(json.dumps(merged))
    path.unlink()
