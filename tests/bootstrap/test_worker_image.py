import io
import json
import subprocess
from unittest.mock import Mock
from uuid import uuid4

import pytest

from maas_bootstrap import registry, worker
from maas_bootstrap.client import BootstrapError, ReleaseVerifier
from test_client import Fetcher, setup
from test_handoff import GPU, PermitFetcher, permit
from test_publisher import publisher
from test_registry import access


@pytest.fixture
def release(access, tmp_path):
    settings, base, sign = access
    url = 'https://native.example.invalid:443'
    settings.data.update(allowed_server_urls=[url], worker_start_grant_file=str(tmp_path/'grant'))
    endpoint = base['manifest']['registry_access']['endpoint']
    manifest = dict(base['manifest'], worker_name_policy='gpu-external-id', server_url=url,
                    gpustack_version='v2.3.2', worker_image_pull_policy='IfNotPresent',
                    worker_image_digest=endpoint + '/maas/gpustack-worker@sha256:' + 'b'*64)

    def signed(**changes):
        envelope = sign({**manifest, **changes})
        envelope['registration'] = dict(base['registration'])
        envelope['registration'].pop('token')
        return envelope
    return settings, signed


@pytest.mark.parametrize('change', [
    {'worker_image_pull_policy': 'Always'},
    {'worker_image_digest': 'quay.io/gpustack/gpustack@sha256:' + 'b'*64},
    {'worker_image_digest': 'other/image@sha256:' + 'b'*64},
    {'worker_image_digest': 'maas/gpustack-worker:latest'},
    {'worker_runtime': {}},
])
def test_pull_scope_is_verified_before_any_docker_action(release, change):
    settings, signed = release
    if 'worker_image_digest' in change and not change['worker_image_digest'].startswith('quay.io/'):
        change = {'worker_image_digest': settings.data['allowed_registry_endpoints'][0] + '/' + change['worker_image_digest']}
    with pytest.raises(BootstrapError):
        ReleaseVerifier().verify(settings, signed(**change))


def test_unsigned_pull_or_unapproved_registry_is_rejected(release):
    settings, signed = release
    envelope = signed()
    del envelope['manifest']['worker_image_pull_policy']
    with pytest.raises(BootstrapError, match='RELEASE_VERIFICATION_FAILED'):
        ReleaseVerifier().verify(settings, envelope)
    settings.data['allowed_registry_endpoints'] = []
    with pytest.raises(BootstrapError, match='REGISTRY_ENDPOINT_NOT_ALLOWED'):
        ReleaseVerifier().verify(settings, signed())


def test_legacy_client_policy_remains_cache_only(setup, monkeypatch):
    settings, sign = setup
    with pytest.raises(BootstrapError, match='CONFIG_INCOMPATIBLE'):
        ReleaseVerifier().verify(settings, sign(dict(sign()['manifest'], gpustack_version='v2.3.2')))
    monkeypatch.setattr(worker, 'run', lambda *a, **kw: None)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('unexpected pull'))
    with pytest.raises(BootstrapError, match='PINNED_WORKER_IMAGE_UNAVAILABLE'):
        worker.ensure_worker_image(settings, sign())


@pytest.mark.parametrize('case,error', [
    ('cold', None), ('warm', None), ('server', 'NATIVE_VERSION_MISMATCH'),
    ('timeout', 'WORKER_IMAGE_PULL_TIMEOUT'), ('denied', 'WORKER_IMAGE_PULL_FAILED'),
    ('missing', 'PINNED_WORKER_IMAGE_UNAVAILABLE'), ('digest', 'WORKER_IMAGE_DIGEST_MISMATCH'),
    ('arch', 'WORKER_IMAGE_PLATFORM_MISMATCH'), ('existing', 'NEEDS_MAINTENANCE'),
])
def test_native_boot_pull_precedes_layout_and_permit(release, tmp_path, monkeypatch, case, error):
    settings, signed = release
    envelope = signed()
    image = envelope['manifest']['worker_image_digest']
    runtime = worker.NativeDockerWorker()
    monkeypatch.setattr(runtime, 'guard', lambda: None)
    monkeypatch.setattr(runtime, 'inspect', lambda: (
        {'fingerprint': 'old', 'running': True} if case == 'existing' else None))
    monkeypatch.setattr(runtime, 'check_diskless_storage', lambda *_: None)
    monkeypatch.setattr(worker.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(worker.socket, 'create_connection', lambda *a, **kw: io.BytesIO())
    opener = Mock()
    version = 'v2.3.1' if case == 'server' else 'v2.3.2'
    opener.open.return_value = io.BytesIO(json.dumps({'version': version}).encode())
    monkeypatch.setattr(worker, 'https_opener', lambda *_: opener)
    prepare = registry.prepare
    monkeypatch.setattr(registry, 'prepare', lambda s, e: prepare(s, e, tmp_path/'trust'))
    pulls = Mock(return_value=subprocess.CompletedProcess([], int(case == 'denied')))
    if case == 'timeout':
        pulls.side_effect = subprocess.TimeoutExpired('pull', 420)
    monkeypatch.setattr(subprocess, 'run', pulls)

    def docker(args, optional=False):
        if args[:2] == ['docker', 'info']:
            return '{"Runtimes":{"nvidia":{}}}'
        if args[0] == 'nvidia-smi':
            return GPU + ',550'
        if args[0] == 'nvidia-container-cli' or args[:2] == ['docker', 'ps']:
            return ''
        assert args == ['docker', 'image', 'inspect', image]
        if case == 'missing' or (case != 'warm' and not pulls.called):
            assert optional
            return None
        return json.dumps([{'RepoDigests': [] if case == 'digest' else [image],
                            'Os': 'linux', 'Architecture': 'arm64' if case == 'arch' else 'amd64',
                            'Config': {}}])

    monkeypatch.setattr(worker, 'run', docker)
    runtime.create = Mock()
    runtime.start = Mock()
    runtime.registered = Mock(return_value={'worker_id': 41})
    permission = PermitFetcher(permit(str(uuid4())))

    def boot():
        return worker.apply(settings, fetcher=Fetcher(envelope), backend=runtime, permit_fetcher=permission)

    if error:
        with pytest.raises(BootstrapError, match=error):
            boot()
        assert permission.calls == runtime.create.call_count == runtime.start.call_count == 0
    else:
        assert boot()['code'] == 'APPLIED'
        assert permission.calls == runtime.create.call_count == runtime.start.call_count == 1
    if case in ('warm', 'server', 'existing'):
        pulls.assert_not_called()
    else:
        spec = registry.validate(settings, envelope)
        pulls.assert_called_once_with(
            ['docker', '--config', spec['auth_dir'], 'pull', '--quiet', '--platform=linux/amd64', image],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=420)


def test_one_template_can_publish_patch_and_roll_back(release, setup, tmp_path):
    settings, signed = release
    candidate = signed(config_revision='r2')
    previous = signed(gpustack_version='v2.3.1', worker_image_digest='quay.io/gpustack/gpustack@sha256:'+'a'*64)
    del previous['manifest']['worker_image_pull_policy']
    pub, _ = publisher(setup, tmp_path)
    image_id = settings.data['image_id']
    with pytest.raises(BootstrapError, match='PUBLISH_IMAGE_SCOPE_INVALID'):
        pub.publish(candidate['manifest'], candidate['registration'])
    for e in (previous, candidate):
        pub.publish(e['manifest'], e['registration'], image_id=image_id)
    pub.rollback('r1', 'r3', image_id=image_id)
    restored = json.loads((pub.root/'releases/r3.json').read_text())
    ReleaseVerifier().verify(settings, restored)
    assert restored['manifest'] == dict(previous['manifest'], config_revision='r3')
    assert not (pub.root/'active.json').exists()


@pytest.mark.parametrize('version', ['v2.4.0', 'v3.0.0'])
def test_new_worker_requires_exact_operator_approval(release, setup, tmp_path, version):
    settings, signed = release
    candidate = signed(gpustack_version=version)
    pub, _ = publisher(setup, tmp_path)
    image = settings.data['image_id']
    args = candidate['manifest'], candidate['registration']
    approval = dict(image_id=image, gpustack_version=version,
                    worker_image_digest=candidate['manifest']['worker_image_digest'])
    for wrong in (None, dict(approval, image_id='different'), dict(approval, gpustack_version='*'),
                  dict(approval, worker_image_digest='wrong')):
        with pytest.raises(BootstrapError, match='WORKER_APPROVAL_REQUIRED'):
            pub.publish(*args, image_id=image, approval=wrong)
        assert not (pub.root/'images').exists()
    pub.publish(*args, image_id=image, approval=approval)
    ReleaseVerifier().verify(settings, json.loads((pub.root/'releases/r1.json').read_text()))
    pub.rollback('r1', 'r2', image_id=image)
    assert json.loads((pub.root/'releases/r2.json').read_text())['manifest']['gpustack_version'] == version
