"""Exercise the fixed loader with disposable keys, including its real isolated interpreter."""
import hashlib
import json
from pathlib import Path
import shutil

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from maas_bootstrap import signed_update as update
from maas_bootstrap import worker
from maas_bootstrap.client import BootstrapError, LocalState, ReleaseVerifier, atomic_json, canonical
from test_client import Fetcher, setup
from test_handoff import diskless, Runtime
from test_image import image, inputs
from test_publisher import publisher


def keys(tmp_path):
    key = Ed25519PrivateKey.generate()
    private = tmp_path/'code-key'
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    private.chmod(0o600)
    public = tmp_path/'code.pub'
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo))
    return private, public


@pytest.fixture
def code(diskless, tmp_path):
    settings, envelope, sign = diskless
    private, public = keys(tmp_path)
    settings.data['bootstrap_update_public_key_file'] = str(public)
    source = tmp_path/'modules'
    source.mkdir()
    for name in update.MODULES:
        shutil.copyfile(Path(worker.__file__).with_name(name+'.py'), source/(name+'.py'))

    def build(sequence=1):
        m = update.sign_update(envelope['manifest'], source, private, sequence)
        result = sign(m)
        result['registration'].pop('token')
        return result
    return settings, source, build


def test_verified_import_and_no_unsigned_execution(code):
    settings, source, build = code
    envelope = build()
    ReleaseVerifier().verify(settings, envelope)
    state = LocalState(settings.data['state_dir'])
    with state.lock() as fd:
        update.launch(state, envelope['manifest']['bootstrap_update'], fd)
    assert not list(state.root.glob('.bootstrap-*'))
    assert not (state.root/'identity.json').exists()
    assert (source/'worker.py').read_bytes() == Path(worker.__file__).read_bytes()


def test_changed_code_runs_only_in_child_and_fails_closed(code):
    settings, source, build = code
    state = LocalState(settings.data['state_dir'])
    original = Path(worker.__file__).read_bytes()
    # No Docker, GPU, secrets or registration. Only the test package supplies this fake backend.
    (source/'worker.py').write_text("""
from .client import BootstrapError, atomic_json
class NativeDockerWorker:
    def guard(self): pass
def apply_verified(settings, state, runtime, metadata, **kwargs):
    atomic_json(state.root/'applied.json', dict(metadata, code='APPLIED', proof='signed-child'))
""")
    envelope = build()
    result = worker.apply(settings, backend=Runtime(), fetcher=Fetcher(envelope))
    assert result['proof'] == 'signed-child'
    atomic_json(state.root/'identity.json', {'owned':True})
    (source/'worker.py').write_text("raise ValueError('private diagnostics')")
    with pytest.raises(BootstrapError, match='BOOTSTRAP_UPDATE_START_FAILED'):
        worker.apply(settings, backend=Runtime(), fetcher=Fetcher(build(2)))
    assert state.read('identity.json') == {'owned': True}
    assert state.read('applied.json') == result
    assert not list(state.root.glob('.bootstrap-*'))
    assert Path(worker.__file__).read_bytes() == original


@pytest.mark.parametrize('kind', ['key', 'no-key', 'reuse-key', 'bytes', 'hash', 'path', 'generation', 'scope', 'signature'])
def test_config_signer_cannot_authorize_code(code, diskless, kind, tmp_path):
    settings, _, build = code
    _, _, sign = diskless
    m = build()['manifest']
    u = m['bootstrap_update']
    if kind == 'key':
        other = tmp_path/'other'
        other.mkdir()
        settings.data['bootstrap_update_public_key_file'] = str(keys(other)[1])
    if kind == 'no-key':
        del settings.data['bootstrap_update_public_key_file']
    if kind == 'reuse-key':
        settings.data['bootstrap_update_public_key_file'] = settings.data['release_public_key_file']
    if kind in ('bytes', 'hash'):
        u['modules']['worker'] += '\n# altered'
    if kind == 'hash':
        u['sha256'] = hashlib.sha256(canonical(u['modules'])).hexdigest()
    if kind == 'path':
        u['modules']['../worker'] = u['modules'].pop('worker')
    if kind == 'generation':
        u['sequence'] += 1
    if kind == 'scope':
        settings.data['image_id'] = 'other-tower'
        m['compatible_image_ids'] = ['other-tower']
    if kind == 'signature':
        u['signature'] = 'invalid'
    new = sign(m)
    new['registration'].pop('token')
    with pytest.raises(BootstrapError, match='BOOTSTRAP_UPDATE_'):
        worker.apply(settings, backend=Runtime(), fetcher=Fetcher(new))
    assert not (Path(settings.data['state_dir'])/'applied.json').exists()


def test_same_approved_code_can_accompany_a_new_worker_version(code, diskless):
    settings, _, build = code
    _, _, sign = diskless
    new = sign(dict(build()['manifest'],gpustack_version='v3.0.0',config_revision='r2'))
    new['registration'].pop('token')
    assert ReleaseVerifier().verify(settings, new)['revision'] == 'r2'


def test_sequence_is_monotone_within_one_boot(code):
    settings, _, build = code
    state = LocalState(settings.data['state_dir'])
    package = build(4)['manifest']['bootstrap_update']
    atomic_json(state.root/'bootstrap-code.json', {k:package[k] for k in ('sequence', 'sha256')})
    for stale in (None, dict(package,sequence=3), dict(package,sha256='x')):
        with pytest.raises(BootstrapError, match='BOOTSTRAP_UPDATE_DOWNGRADE'):
            update.check_sequence(state.read('bootstrap-code.json'), stale)
    update.check_sequence(state.read('bootstrap-code.json'), package)
    update.check_sequence(state.read('bootstrap-code.json'), build(5)['manifest']['bootstrap_update'])


def test_publish_update_and_check_max_response(code, setup, tmp_path):
    settings, _, build = code
    pub, _ = publisher(setup, tmp_path)
    e = build()
    image_id = settings.data['image_id']
    pub.publish(e['manifest'], e['registration'], image_id=image_id)
    pointer = pub.root/'images'/(image_id+'.json')
    old = pointer.read_bytes()
    saved = json.loads((pub.root/'releases/r1.json').read_text())
    ReleaseVerifier().verify(settings, saved)
    with pytest.raises(BootstrapError, match='CONFIG_RESPONSE_TOO_LARGE'):
        pub.publish(dict(e['manifest'],config_revision='r2'),dict(e['registration'],extra='a'*2**20), image_id=image_id)
    assert pointer.read_bytes() == old


def test_offline_template_pins_only_the_second_public_key(setup, tmp_path):
    root, cfg = inputs(setup, tmp_path)
    private, public = keys(tmp_path)
    data = json.loads(cfg.read_text())
    data.update(bootstrap_update_public_key_file=str(public),state_dir='/run/maas-bootstrap',
                worker_data_dir='/run/maas-bootstrap/gpustack-worker',worker_start_grant_file='/run/maas-start/boot-grant')
    atomic_json(cfg, data)
    result = image.build(root, cfg)
    assert (root/'etc/maas/bootstrap-update.pub').read_bytes() == public.read_bytes()
    assert json.loads((root/'etc/maas/bootstrap.json').read_text())['bootstrap_update_public_key_file'] == '/etc/maas/bootstrap-update.pub'
    assert 'opt/maas/lib/maas_bootstrap/signed_update.py' in result['hashes']
    assert all(private.read_bytes() not in (root/n).read_bytes() for n in result['hashes'])


def test_roll_back_code_only_with_new_signature_and_higher_sequence(code, setup, tmp_path):
    settings, source, build = code
    pub, _ = publisher(setup, tmp_path)
    image_id = settings.data['image_id']
    pointer = pub.root/'images'/(image_id+'.json')

    def publish(number, revision):
        e = build(number)
        pub.publish(dict(e['manifest'], config_revision=revision), e['registration'], image_id=image_id)

    publish(1, 'r1')
    original = (source/'worker.py').read_text()
    (source/'worker.py').write_text(original+'\n# next\n')
    publish(2, 'r2')
    (source/'worker.py').write_text(original)
    with pytest.raises(BootstrapError, match='BOOTSTRAP_UPDATE_DOWNGRADE'):
        pub.rollback('r1', 'bad-rollback', image_id=image_id)
    with pytest.raises(BootstrapError, match='BOOTSTRAP_UPDATE_DOWNGRADE'):
        publish(2, 'conflict')
    assert json.loads(pointer.read_text())['revision'] == 'r2'
    publish(3, 'r3')
    assert json.loads(pointer.read_text())['revision'] == 'r3'
