import pytest

from scripts.maas.runtime.endurance_24h import Interrupted, Meter, lanes, require_storage


def test_nominal_cycle_and_weighted_occupancy():
    schedule = [lanes(80, index / 100, .4) for index in range(3000)]
    assert [sum(component) / len(schedule) for component in zip(*schedule)] == [4, 1.6, .8]
    compensated = [lanes(80, index / 100, 1.6) for index in range(3000)]
    assert [sum(component) / len(compensated) for component in zip(*compensated)] == pytest.approx([4.6, 2, 1], abs=.001)
    assert max(map(sum, compensated)) == 8
    meter = Meter()
    for mono, used in ((10, 6), (16, 7), (20, 7)):
        meter.push(dict(mono=mono, capacity=8, used=used, own=used))
    assert meter.result() == {'occupancy': .8, 'own': .8}
    with pytest.raises(Interrupted, match='SAMPLE_GAP'):
        meter.push(dict(mono=31, capacity=8, used=7, own=7))


def test_artifact_forecast_honors_logical_and_disk_limits():
    snapshot = dict(project_bytes=0, project_quota=2**31, bytes=0, quota=2**34, disk_reserve_bytes=2**33)
    require_storage(snapshot, 8192, 86400)
    with pytest.raises(Interrupted, match='STORAGE_FORECAST'):
        require_storage(snapshot, 65536, 86400)
    with pytest.raises(Interrupted, match='STORAGE_FORECAST'):
        require_storage({**snapshot, 'disk_reserve_bytes': 2**20}, 8192, 86400)


@pytest.fixture
def business_release(tmp_path, monkeypatch):
    import json
    from scripts.maas.runtime import endurance_24h_control as supervisor

    binding = tmp_path / 'authority.json'
    binding.write_bytes(b'original')
    alias = tmp_path / 'binding.json'
    alias.symlink_to(binding)
    target = '/run/service-binding.json'
    services = ['api', 'executor', 'capacity-observer']
    release = {'project': 'maas-core', 'project_directory': str(tmp_path),
               'services': services, 'compose_files': ['stack.yaml'], 'env_files': ['db.env', 'deployment.env'],
               'service_image_ids': {s: 'sha256:one' for s in services}}
    info = {}
    ids = {}
    config = {'name': 'maas-core', 'services': {}}
    commands = []

    def prepare():
        (tmp_path / 'ACTIVE-MAAS-RELEASE.json').write_text(json.dumps({'capacity_admission': release}))
        config['name'] = release['project']
        for service in release['services']:
            ids[service] = ['id-' + service]
            labels = {'com.docker.compose.project': release['project'], 'com.docker.compose.service': service,
                      'com.docker.compose.project.working_dir': str(tmp_path),
                      'com.docker.compose.project.config_files': ','.join(release['compose_files'])}
            mounts = {target: str(alias), '/run/secrets': str(tmp_path)}
            info[service] = {'Name': '/custom-' + service, 'Image': 'sha256:one', 'State': {'Running': True},
                             'Config': {'Image': 'business:active', 'Env': ['MAAS_BINDINGS_FILE=' + target], 'Labels': labels},
                             'Mounts': [{'Type': 'bind', 'Destination': k, 'Source': v} for k, v in mounts.items()]}
            config['services'][service] = {'image': 'business:active', 'environment': {'MAAS_BINDINGS_FILE': target},
                                           'volumes': [{'type': 'bind', 'target': k, 'source': v} for k, v in mounts.items()]}

    def docker(*args):
        commands.append(args)
        if args[:2] == ('docker', 'ps'):
            return '\n'.join(ids[args[-1].split('=')[-1]]).encode()
        if args[:2] == ('docker', 'inspect'):
            return json.dumps([info[args[2].removeprefix('id-')]]).encode()
        if args[:3] == ('docker', 'image', 'inspect'):
            return b'sha256:one\n'
        if args[:2] == ('docker', 'exec'):
            assert args[2].startswith('custom-') and args[3:] == ('cat', target)
            return binding.read_bytes()
        if args[-3:] == ('config', '--format', 'json'):
            return json.dumps(config).encode()
        assert 'up' in args
        return b''

    prepare()
    monkeypatch.setattr(supervisor, 'command', docker)
    return supervisor, release, prepare, info, ids, config, commands, binding, alias


@pytest.mark.parametrize('legacy', [False, True])
def test_control_reloads_only_live_release_roles_and_preserves_binding_symlink(business_release, tmp_path, legacy):
    control, release, prepare, _, _, _, calls, binding, alias = business_release
    if legacy:
        release.update(project='maas-control', services=['api', 'executor', 'observer'], env_file='legacy.env',
                       compose_files=['base.yaml', 'override.yaml'], image_id='sha256:one')
        del release['env_files'], release['service_image_ids']
        prepare()
    deployment = control.active_deployment(tmp_path)
    assert deployment.containers['api'] == 'custom-api'
    assert deployment.binding_file == binding
    owner = binding.stat()
    control.private_write(deployment.binding_file, b'updated', owner.st_uid, owner.st_gid)
    deployment.reload_bindings(tmp_path)
    assert alias.is_symlink() and alias.read_bytes() == b'updated'
    up, = [call for call in calls if 'up' in call]
    assert up[-3:] == tuple(release['services'])
    assert [up[i+1] for i,k in enumerate(up) if k == '--env-file'] == (['legacy.env'] if legacy else release['env_files'])
    assert [up[i+1] for i,k in enumerate(up) if k == '-f'] == release['compose_files']
    assert not any('maas-control-api-1' in call for call in calls)


@pytest.mark.parametrize('change', ['stopped', 'duplicate', 'wrong-image', 'old-files', 'wrong-binding',
                                    'extra-role', 'changed-pointer'])
def test_control_refuses_stale_targets_before_recreate(business_release, tmp_path, change):
    control, release, prepare, info, ids, config, calls, binding, _ = business_release
    before = control.active_deployment(tmp_path)
    if change == 'stopped':
        info['api']['State']['Running'] = False
    elif change == 'duplicate':
        ids['executor'].append('second-executor')
    elif change == 'wrong-image':
        info['executor']['Image'] = 'retired-image'
    elif change == 'old-files':
        info['api']['Config']['Labels']['com.docker.compose.project.config_files'] += ',newer-role-override.yaml'
    elif change == 'wrong-binding':
        other = tmp_path / 'other.json'
        other.write_bytes(binding.read_bytes())
        config['services']['api']['volumes'][0]['source'] = str(other)
    elif change == 'extra-role':
        release['services'].append('ops-https')
        prepare()
    else:
        release['project'] = 'another-deployment'
        prepare()
    with pytest.raises(RuntimeError):
        before.reload_bindings(tmp_path)
    assert all('up' not in call for call in calls)
