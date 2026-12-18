import asyncio
import json
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from maas_platform import gpu_daily_watch, replica_regulator
from maas_platform.replica_contract import ControlPolicyFile
from test_replica_reconcile import model, worker


def test_regulator_observe_projects_apply_policy_and_leaves_state_untouched(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[2] / 'deploy/maas/replica-policy-v2.example.json'
    raw = json.loads(example.read_text())
    raw['execution']['mode'] = 'apply'
    raw['reconcile']['stability_s'] = 0
    policy = tmp_path / 'policy.json'
    policy.write_text(json.dumps(raw))
    policy.chmod(0o600)
    key = tmp_path / 'reader.key'
    key.write_text('synthetic-read-key')
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    monkeypatch.delenv('MAAS_DATABASE_URL', raising=False)
    monkeypatch.setenv('MAAS_GPUSTACK_URL', 'http://gpustack.test')
    monkeypatch.setenv('E17_GPUSTACK_KEY_FILE', str(key))
    monkeypatch.setenv('MAAS_REPLICA_OBSERVE_POLICY_PATH', str(policy))
    monkeypatch.setenv('MAAS_REPLICA_STATE_DIR', str(state))
    monkeypatch.setenv('MAAS_REPLICA_ENABLE_APPLY', '1')
    monkeypatch.setenv('MAAS_REPLICA_MANAGEMENT_KEY_FILE', str(tmp_path / 'absent'))

    class Client:
        def __init__(self, **kwargs):
            assert kwargs['headers']['Authorization'] == 'Bearer synthetic-read-key'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    async def listing(client, kind):
        return {'workers': {4: worker()}, 'models': {1: model()}, 'model-instances': {}}[kind]

    async def connected(client, signals):
        signals.session = 'test-subscription'
        signals.changed.set()
        await asyncio.Event().wait()

    async def exercise():
        plans = asyncio.Queue()
        monkeypatch.setattr(replica_regulator.httpx, 'AsyncClient', Client)
        monkeypatch.setattr(replica_regulator, 'listing', listing)
        monkeypatch.setattr(replica_regulator, 'subscriptions', connected)
        monkeypatch.setattr(replica_regulator.replica_observe.LOG, 'info',
                            lambda _, plan: plans.put_nowait(plan))
        task = asyncio.create_task(replica_regulator.run(False))
        try:
            plan = await asyncio.wait_for(plans.get(), 5)
            assert plan['state'] == 'observe_ready'
            assert plan['execution_state'] == 'observe'
            assert not plan['writes_enabled']
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(exercise())
    assert not list(state.iterdir())
    assert json.loads(policy.read_text()) == raw
    assert ControlPolicyFile(policy, allow_apply=True).refresh().execution['mode'] == 'apply'


def test_apply_lock_is_shared_until_release(tmp_path):
    journal = tmp_path / 'write.json'
    with replica_regulator.writer_lock(journal):
        with pytest.raises(RuntimeError, match='already owns'):
            with replica_regulator.writer_lock(journal):
                pytest.fail('second Apply process acquired writer lock')
    with replica_regulator.writer_lock(journal):
        assert not journal.exists()


def test_subscription_requires_both_streams_and_clears_session_on_stop(monkeypatch):
    async def exercise():
        permit = {'workers': asyncio.Event(), 'model-instances': asyncio.Event()}
        waiting = asyncio.Queue()
        closed = set()
        signals = SimpleNamespace(session=None, changed=asyncio.Event())

        async def stream(client, kind, queue, session):
            waiting.put_nowait(kind)
            try:
                await permit[kind].wait()
                queue.put_nowait((kind, None))
                await asyncio.Event().wait()
            finally:
                closed.add(kind)

        monkeypatch.setattr(replica_regulator, 'watch', stream)
        task = asyncio.create_task(replica_regulator.subscriptions(None, signals))
        try:
            assert {await waiting.get(), await waiting.get()} == set(permit)
            permit['workers'].set()
            await asyncio.sleep(0)
            assert signals.session is None
            permit['model-instances'].set()
            await asyncio.wait_for(signals.changed.wait(), 1)
            assert signals.session is not None
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        assert signals.session is None
        assert closed == set(permit)

    asyncio.run(exercise())


def test_daily_only_never_opens_replica_policy_or_control_credentials(tmp_path, monkeypatch):
    key = tmp_path / 'key'
    key.write_text('synthetic')
    monkeypatch.setenv('E17_GPUSTACK_KEY_FILE', str(key))
    monkeypatch.setenv('MAAS_DATABASE_URL', 'postgresql://daily-test')
    from maas_platform.model_ids import build_catalog
    (tmp_path / 'catalog').write_text('{}')
    (tmp_path / 'model-names.json').write_text(json.dumps(build_catalog({}).record()))
    monkeypatch.setenv('MAAS_CATALOG_FILE', str(tmp_path / 'catalog'))
    monkeypatch.setenv('MAAS_GPUSTACK_URL', 'http://gpustack.test')
    monkeypatch.setenv('MAAS_REPLICA_OBSERVE_POLICY_PATH', str(tmp_path / 'absent-policy'))
    monkeypatch.setenv('MAAS_REPLICA_ENABLE_APPLY', '1')
    monkeypatch.setattr(gpu_daily_watch.psycopg, 'connect', MagicMock())
    monkeypatch.setattr(gpu_daily_watch.httpx, 'AsyncClient', MagicMock())
    monkeypatch.setattr(gpu_daily_watch, 'seal_pending', lambda *args: None)

    async def observe(db, client, catalog, signals, *, names_file):
        assert names_file == tmp_path / 'model-names.json'
        assert signals is None

    monkeypatch.setattr(gpu_daily_watch, 'observe', observe)
    asyncio.run(gpu_daily_watch.run(daily_only=True))
