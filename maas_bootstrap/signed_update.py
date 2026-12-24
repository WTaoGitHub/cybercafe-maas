"""Fixed trust boundary for signed, per-boot diskless Worker modules."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .client import BootstrapError, DISKLESS_POLICY, MAX_BYTES, canonical, read_file

# The supervisor, trust store, CLI, networking fence and systemd units stay local.
MODULES = ('__init__', 'client', 'execution', 'handoff', 'nfs', 'registry',
           'shutdown_auth', 'shutdown_events', 'storage', 'worker', 'worker_limits')
DOMAIN = b'cybercafe-maas/bootstrap-code/v1\0'


def update_key(settings):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    path = settings.data.get('bootstrap_update_public_key_file')
    if not path or not Path(path).is_absolute():
        raise BootstrapError('BOOTSTRAP_UPDATE_DISABLED')
    try:
        key = serialization.load_pem_public_key(read_file(path))
        release = serialization.load_pem_public_key(read_file(settings.data['release_public_key_file']))
        if not isinstance(key, Ed25519PublicKey) or key.public_bytes_raw() == release.public_bytes_raw():
            raise ValueError()
        return key
    except (ValueError, TypeError, AttributeError):
        raise BootstrapError('BOOTSTRAP_UPDATE_KEY_INVALID') from None


def signed_bytes(manifest, update):
    # The operator can change the approved Worker version without re-signing code.
    scope = {name: manifest[name] for name in
             ('site_id', 'batch_id', 'cluster_id', 'architecture', 'compatible_image_ids')}
    return DOMAIN + canonical([scope, update['sequence'], update['sha256']])


def verify_update(settings, manifest):
    key = update_key(settings)
    try:
        package = manifest['bootstrap_update']
        if (manifest['worker_name_policy'] != DISKLESS_POLICY or 'worker_runtime' in manifest
                or manifest['compatible_image_ids'] != [settings.data['image_id']]
                or set(package) != {'sequence', 'sha256', 'modules', 'signature'}
                or type(package['sequence']) is not int or not 0 < package['sequence'] < 2**63):
            raise ValueError()
        sources = package['modules']
        if (not isinstance(sources, dict) or set(sources) != set(MODULES)
                or hashlib.sha256(canonical(sources)).hexdigest() != package['sha256']):
            raise ValueError()
        key.verify(base64.b64decode(package['signature'], validate=True), signed_bytes(manifest, package))
        for name, source in sources.items():
            if not isinstance(source, str):
                raise ValueError()
            compile(source, name+'.py', 'exec', dont_inherit=True)
    except Exception:
        raise BootstrapError('BOOTSTRAP_UPDATE_INVALID') from None


def sign_update(manifest, source, signing_key, sequence):
    """Build the code section off-host. Only the explicit Worker modules enter it."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = serialization.load_pem_private_key(read_file(signing_key, secret=True), password=None)
    if not isinstance(key, Ed25519PrivateKey) or type(sequence) is not int or not 0 < sequence < 2**63:
        raise BootstrapError('BOOTSTRAP_UPDATE_SIGNING_INVALID')
    sources = {name: read_file(Path(source)/(name+'.py')).decode() for name in MODULES}
    package = dict(sequence=sequence, modules=sources, sha256=hashlib.sha256(canonical(sources)).hexdigest())
    package['signature'] = base64.b64encode(key.sign(signed_bytes(manifest, package))).decode()
    result = dict(manifest, bootstrap_update=package)
    if len(canonical(result)) >= MAX_BYTES:
        raise BootstrapError('CONFIG_RESPONSE_TOO_LARGE')
    return result


def check_sequence(previous, package):
    if previous is not None and (package is None or package['sequence'] < previous['sequence']
            or (package['sequence'] == previous['sequence'] and package['sha256'] != previous['sha256'])):
        raise BootstrapError('BOOTSTRAP_UPDATE_DOWNGRADE')


# Run a fresh interpreter so imports never mix the built-in and updated modules.
# Credentials and config travel only on stdin. The parent holds the apply lock.
_ENTRY = """
import json, sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from maas_bootstrap.client import BootstrapError, LocalState
from maas_bootstrap.worker import NativeDockerWorker, apply_verified
job = json.load(sys.stdin)
if job is not None:
    settings = SimpleNamespace(**job.pop('settings'))
    state = LocalState(settings.data['state_dir'])
    runtime = NativeDockerWorker()
    try:
        runtime.guard()
        apply_verified(settings, state, runtime, **job)
    except BootstrapError as exc:
        print(exc.code)
        sys.exit(1)
print('OK')
"""


def launch(state, package, lock_fd, job=None):
    """Run only a previously verified package. A null job tests imports without starting a Worker."""
    with tempfile.TemporaryDirectory(prefix='.bootstrap-', dir=state.root) as root:
        directory = Path(root)/'maas_bootstrap'
        directory.mkdir(mode=0o700)
        for name in MODULES:
            (directory/(name+'.py')).write_text(package['modules'][name], encoding='utf-8')
        try:
            child = subprocess.run([sys.executable, '-I', '-B', '-c', _ENTRY, root],
                                   input=canonical(job), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   pass_fds=(lock_fd,), timeout=530 if job else 15)
        except (OSError, subprocess.TimeoutExpired):
            raise BootstrapError('BOOTSTRAP_UPDATE_START_FAILED') from None
        if child.returncode or child.stdout != b'OK\n':
            if child.returncode == 1 and re.fullmatch(rb'[A-Z][A-Z0-9_]{0,95}\n', child.stdout):
                raise BootstrapError(child.stdout.decode().strip())
            raise BootstrapError('BOOTSTRAP_UPDATE_START_FAILED')


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Sign Worker bootstrap code for one image scope')
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--modules', required=True)
    parser.add_argument('--signing-key', required=True)
    parser.add_argument('--sequence', type=int, required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    try:
        result = sign_update(json.loads(read_file(args.manifest)), args.modules, args.signing_key, args.sequence)
        with Path(args.output).open('xb') as out:
            out.write(canonical(result)+b'\n')
        print(result['bootstrap_update']['sha256'])
    except Exception:
        print('BOOTSTRAP_UPDATE_SIGNING_FAILED', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
