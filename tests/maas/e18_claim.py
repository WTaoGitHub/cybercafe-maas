"""Explicit pytest target for the two E18 images. Use only a disposable *_test database."""
from contextlib import contextmanager
import inspect
import json
import logging
import time

import pytest

from maas_platform.worker import Worker
from test_integration import env, submit
from test_chat_integration import apply_ready_capacity
from benchmark_e18_baseline import distribution

clock = time.monotonic


@pytest.mark.parametrize('pairs', [6, 33])
def test_claim_batch(env, tmp_path, pairs, monkeypatch, caplog):
    client, service, cfg, _, _ = env
    candidate = 'decisions' in inspect.signature(service.claim).parameters
    cfg.max_queued = 200
    cfg.capacity_policy_file = tmp_path/'policy'
    cfg.capacity_policy_file.touch(mode=0o600)
    models = ['mock.echo', 'mock.wait']
    cfg.catalog_file.write_text(json.dumps({
        key: dict(driver='mock', revision='1', max_runtime_s=30, upstream_model='route-'+str(i))
        for i,key in enumerate(models)}))
    cfg.capacity_policy_file.write_text(json.dumps(dict(replica_source='gpustack_ready', pools={
        key: dict(cluster_id=1, owner_principal_id=1, model_id=i, routes={key:i}, queue_limit=150)
        for i,key in enumerate(models, 1)})))
    bindings = json.loads(cfg.bindings_file.read_text())
    for i in range(pairs-1):
        name = f'test_agent_e18_p{i}'
        key = tmp_path/name
        key.touch(mode=0o600)
        key.write_text('gpustack_registered_'+name)
        bindings['credentials'].append(dict(id=name, project=name, secret_file=str(key), models=models))
    cfg.bindings_file.write_text(json.dumps(bindings))
    apply_ready_capacity(service, {i: dict(cluster_id=1, owner_principal_id=1,
                         ready_replicas=4 if i==1 else 0) for i in (1, 2)})
    service.pause(False)
    for i in range(pairs-1):
        assert submit(client, 'waiting', key=f'test_agent_e18_p{i}', model=models[1]).status_code==202
    for i in range(40):
        assert submit(client, f'ready_{i}').status_code==202

    worker = Worker(service)
    tx, claim, ctx = service.db.transaction, service.claim, worker._context
    marks = {}

    @contextmanager
    def transaction():
        with tx() as connection:
            execute = connection.execute
            def timed(sql, *args, **kwargs):
                result = execute(sql, *args, **kwargs)
                if sql == 'SELECT * FROM maintenance WHERE id=1 FOR UPDATE':
                    marks['locked'] = clock()
                return result
            connection.execute = timed
            yield connection
        if 'locked' in marks and 'commit' not in marks:
            marks['commit'] = clock()

    class Active(dict):
        def __setitem__(self, key, task):
            super().__setitem__(key, task)
            marks['active'] = clock()

    def timed_claim(*args, **kwargs):
        marks.clear()
        task = claim(*args, **kwargs)
        if candidate:
            marks['batch'] = len(kwargs['decisions'].entries)
        return task

    def context(task, start):
        marks['context'] = clock()
        return ctx(task, start)

    worker.active = Active()
    monkeypatch.setattr(service.db, 'transaction', transaction)
    monkeypatch.setattr(service, 'claim', timed_claim)
    monkeypatch.setattr(worker, '_context', context)
    if not candidate:
        logger = logging.getLogger('uvicorn.error.capacity_admission')
        caplog.set_level(logging.INFO, logger=logger.name)
        assert logger.isEnabledFor(logging.INFO)
    # Alternate writable and full. Keep the same competition in the reference image.
    groups = {'writable': [], 'full': []}
    for i in range(40):
        full = bool(i%2)
        if candidate:
            from maas_platform import diagnostics as d
            writer = d._Writer('executor', models, models)
            if full:
                for _ in range(writer.queue.maxsize):
                    writer.queue.put_nowait(None)
            monkeypatch.setattr(d, '_writer', writer)
        assert worker.run_once()
        assert not worker.active
        if candidate:
            assert marks['batch']==pairs
            assert writer.losses == ({'full':pairs+2} if full else {})
        groups['full' if full else 'writable'].append(
            [marks[b]-marks[a] for a,b in [('locked','commit'),('commit','active'),('active','context')]])
    with service.db.transaction() as c:
        assert c.execute("SELECT count(*) AS n FROM tasks WHERE state='SUCCEEDED'").fetchone()['n']==40
        assert c.execute("SELECT count(*) AS n FROM tasks WHERE state='QUEUED'").fetchone()['n']==pairs-1
    print('E18CLAIM', json.dumps(dict(pairs=pairs, candidate=candidate,
          groups={k:[distribution(v) for v in zip(*rows)] for k,rows in groups.items()})))
