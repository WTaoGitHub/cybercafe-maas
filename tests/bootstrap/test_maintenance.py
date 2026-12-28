from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from maas_bootstrap import maintenance as op
from maas_bootstrap.client import BootstrapError, LocalState, atomic_json
from test_handoff import GPU, permit


def page(*items):
    return {'pagination': {'total': len(items)}, 'items': list(items)}


@pytest.mark.parametrize('bad', [None, 'busy', 'partial', 'other', 'stale', 'primary', 'secondary',
                                 'cache', 'operation', 'allocated', 'uuid', 'workloads'])
def test_drain_is_scoped_and_fails_closed(bad):
    w = dict(me=True, id=41, cluster_id=2, hostname='sample', name=GPU, external_id=GPU,
             worker_version='v2.2.3', state='maintenance', unreachable=False,
             maintenance={'enabled': True, 'message': 'op'},
             heartbeat_time=datetime.now(timezone.utc).isoformat(),
             status={'gpu_devices': [{'uuid': GPU, 'memory': {'allocated': 0}}]})
    instance = {'worker_id': 5, 'distributed_servers': {}}
    cache = page()
    if bad == 'busy':
        w['state'] = 'ready'
    if bad == 'partial':
        cache['pagination']['total'] = 1
    if bad == 'other':
        w['id'] = 42
    if bad == 'stale':
        w['heartbeat_time'] = '2000-01-01T00:00:00Z'
    if bad == 'primary':
        instance['worker_id'] = 41
    if bad == 'secondary':
        instance['distributed_servers']['subordinate_workers'] = [{'worker_id': 41}]
    if bad == 'workloads':
        instance['distributed_servers']['workloads'] = [{'role': 'unverified'}]
    if bad == 'cache':
        cache = page({'worker_id': 41})
    if bad == 'operation':
        w['maintenance']['message'] = 'another maintenance'
    if bad == 'allocated':
        w['status']['gpu_devices'][0]['memory']['allocated'] = 1
    if bad == 'uuid':
        w['status']['gpu_devices'][0]['uuid'] = 'different'
    pages = {'workers?me=true': page(w), 'model-instances?perPage=100': page(instance),
             'cache-service-instances?perPage=100': cache}
    args = (pages.__getitem__, 41, GPU, 'sample', 'v2.2.3', 'op')
    if bad:
        with pytest.raises(BootstrapError):
            op.check_drained(*args)
    else:
        assert op.check_drained(*args) == w['heartbeat_time']


@pytest.mark.parametrize('key', ['server_url', 'worker_data_dir', 'bootstrap_update', 'worker_runtime', 'cluster_id'])
def test_only_image_and_version_may_change(key):
    old = dict(manifest=dict(worker_name_policy='gpu-external-id', cluster_id=2,
                             worker_image_digest='old', gpustack_version='v2.2.3'), registration={})
    new = dict(old, manifest=dict(old['manifest'], worker_image_digest='new', gpustack_version='v2.3.1'))
    op.compatible(old, new)
    new['manifest'][key] = 'different'
    with pytest.raises(BootstrapError, match='UPGRADE_SCOPE_CHANGED'):
        op.compatible(old, new)


@pytest.mark.parametrize('fault', ['boot', 'container', 'no-grant', 'wrong-worker', 'create', 'ok'])
def test_start_requires_stopped_bound_worker_and_manual_permit(tmp_path, monkeypatch, fault):
    state = LocalState(tmp_path)
    folder = tmp_path/'upgrade-unit'
    prev, session = str(uuid4()), str(uuid4())
    identity = dict(session_id=prev, worker_name=GPU, worker_id=41, gpu_uuid=GPU, cluster_id=2)
    atomic_json(tmp_path/'identity.json', identity)
    atomic_json(folder/'identity.json', identity)
    atomic_json(folder/'operation.json', dict(phase='stopped', boot='boot', fingerprint='new',
                                            worker_id=41, old_id='old', gpu=GPU, old_image='source',
                                            previous_session=prev))
    args = SimpleNamespace(operation='unit', boot_id='other' if fault == 'boot' else 'boot',
                           worker_id=41, gpu=GPU, container_id='old')
    runtime = Mock()
    runtime.check_environment.return_value = GPU
    runtime.validate_layout.return_value = {}
    runtime.registered.return_value = {'cluster_id': 2, 'worker_id': 41}
    runtime.inspect.side_effect = [None, dict(id='new', status='created', session_id=session, fingerprint='new')]
    if fault == 'create':
        runtime.create.side_effect = BootstrapError('CREATE_FAILED')
    calls = []
    monkeypatch.setattr(op, 'run', lambda argv, optional=False: None if optional else calls.append(argv))
    monkeypatch.setattr(op, 'inspect_owned', Mock(side_effect=[
        'other' if fault == 'container' else op.NAME, op.NAME + '-before-unit', op.NAME]))
    monkeypatch.setattr(op.shutdown_events, 'prepare', lambda *a: {'code': 'prepared'})
    monkeypatch.setattr(op.sys, 'stdin', SimpleNamespace(buffer=SimpleNamespace(
        readline=lambda n: b'' if fault == 'no-grant' else (session + '.' + 'a'*64).encode())))
    fetcher = Mock(return_value=permit(session, worker_id=42 if fault == 'wrong-worker' else 41, cluster_id=2))
    monkeypatch.setattr(op.handoff.WorkerStartFetcher, 'fetch', fetcher)
    settings = SimpleNamespace(data={})
    target = dict(manifest=dict(server_url='https://example.invalid', worker_image_digest='target'))
    def launch():
        return op.start(runtime, state, settings, target, {'fingerprint': 'new', 'cluster_id': 2}, args)
    if fault == 'ok':
        assert launch() == 'REGISTERED_VERIFY_CONTROL_PLANE'
        assert state.read('applied.json')['session_id'] == session
        with pytest.raises(BootstrapError, match='UPGRADE_JOURNAL_MISMATCH'):
            launch()
        assert calls == [['docker', 'rename', 'old', op.NAME + '-before-unit'], ['docker', 'start', 'new']]
    else:
        with pytest.raises(BootstrapError):
            launch()
        assert not any('start' in c for c in calls)
        assert state.read('identity.json') == identity
    assert not list(tmp_path.rglob('worker.env')) and not (folder/'manual-grant').exists()
    assert fetcher.call_count == int(fault in ('wrong-worker', 'create', 'ok'))


@pytest.mark.parametrize('profile', ['base', 'base-maintenance-231', 'sibling-maintenance-231'])
def test_source_must_match_original_template_or_its_maintenance_profile(profile, monkeypatch):
    settings = SimpleNamespace(data={'image_id': 'base'})
    old = {'manifest': {'compatible_image_ids': [profile]}}
    verifier = Mock(return_value={'fingerprint': 'applied'})
    monkeypatch.setattr(op.ReleaseVerifier, 'verify', verifier)
    if profile.startswith('sibling'):
        with pytest.raises(BootstrapError, match='UPGRADE_SOURCE_CHANGED'):
            op.verify_source(settings, old, 'applied')
        verifier.assert_not_called()
    else:
        op.verify_source(settings, old, 'applied')
        assert settings.data['image_id'] == profile
        with pytest.raises(BootstrapError, match='UPGRADE_SOURCE_CHANGED'):
            op.verify_source(settings, old, 'different')


@pytest.mark.parametrize('case', ['check', 'drift', 'stop'])
def test_stop_rechecks_container_id_and_preserves_original(tmp_path, monkeypatch, case):
    state = LocalState(tmp_path)
    session = str(uuid4())
    identity = dict(worker_id=41, gpu_uuid=GPU, worker_name=GPU, session_id=session, cluster_id=2, fingerprint='old')
    for name in ('identity.json', 'applied.json'):
        atomic_json(tmp_path/name, identity)
    old = dict(worker_name_policy='gpu-external-id', cluster_id=2, server_url='https://example.invalid',
               gpustack_version='v2.2.3', worker_image_digest='source')
    target = dict(manifest=dict(old, gpustack_version='v2.3.1', worker_image_digest='target'), registration={})
    atomic_json(tmp_path/'generations/old/config.json', dict(manifest=old, registration={}))
    args = SimpleNamespace(worker_id=41, operation='op', container_id='old-id', boot_id='boot',
                           gpu=GPU, hostname='sample', maintenance_message='maintenance')
    settings = SimpleNamespace(data={'worker_data_dir': str(tmp_path)})
    for name, value in [('external_id', GPU), ('worker_name', GPU), ('worker_token', 'fixture')]:
        (tmp_path/name).write_text(value)
        (tmp_path/name).chmod(0o600)
    current = dict(id='old-id', running=True, layout={'mounts': []}, session_id=session, fingerprint='old')
    runtime = Mock()
    runtime.inspect.side_effect = [current, dict(current, id='changed') if case == 'drift' else current]
    runtime.check_environment.return_value = GPU
    runtime.desired_layout.return_value = current['layout']
    monkeypatch.setattr(op, 'LocalSettings', lambda _: settings)
    monkeypatch.setattr(op, 'verify_source', Mock())
    monkeypatch.setattr(op, 'https_opener', Mock())
    monkeypatch.setattr(op, 'check_drained', Mock(return_value='heartbeat'))
    monkeypatch.setattr(op, 'inspect_owned', Mock(return_value=op.NAME))
    calls = []
    monkeypatch.setattr(op, 'run', lambda argv, optional=False: None if optional else calls.append(argv))
    def stop():
        return op.stop(runtime, state, settings, target, {'fingerprint': 'new'}, args, case != 'check')
    if case == 'drift':
        with pytest.raises(BootstrapError, match='UPGRADE_CONTAINER_CHANGED'):
            stop()
    elif case == 'check':
        assert stop() == 'PREFLIGHT_OK'
        assert not (tmp_path/'upgrade-op').exists()
    else:
        assert stop() == 'STOPPED_WAIT_FOR_OFFLINE'
        assert state.read('upgrade-op/operation.json')['phase'] == 'stopped'
    assert calls == ([['docker', 'stop', '--timeout', '15', 'old-id']] if case == 'stop' else [])
    assert state.read('identity.json') == identity
