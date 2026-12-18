"""Prepare discovery fixtures for the isolated P1, P2 and offline test containers."""
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit


_TEST_DATABASES = {'smoke': 'maas_smoke_test', 'p2': 'maas_p2_test', 'offline002': 'maas_offline_test'}


def prepare_smoke_catalog(root, profile):
    """Build fixtures in the API's Python environment before starting either consumer."""
    if profile not in _TEST_DATABASES:
        raise ValueError('Unknown smoke profile')
    private = root / '.secrets' / profile
    subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--env-file', str(private / 'app.env'),
                    '-v', f'{root}:/work:ro', '-v', f'{private}:/work/.secrets/{profile}', '-w', '/work',
                    'python:3.11-slim', '/work/.venv/bin/python', '-B', '-m', 'scripts.maas.smoke_catalog'],
                   check=True)


def write_fixtures(settings, root):
    from maas_platform.model_ids import digest, load_catalog
    from maas_platform.model_snapshot import build_snapshot

    private = settings.catalog_file.parent
    profile = private.name
    if (profile not in _TEST_DATABASES or private != root / '.secrets' / profile
            or urlsplit(settings.database_url).path != '/' + _TEST_DATABASES[profile]):
        raise ValueError('Smoke fixtures require a dedicated test directory and database')
    catalog = settings.validate_catalog(load_catalog(settings.catalog_file))
    expected = {'mock.echo': 'mock'}
    if profile != 'smoke':
        expected['ocr.default'] = 'gpustack.ocr'
    if {k: row['driver'] for k, row in catalog.items()} != expected:
        raise ValueError('Unexpected smoke models')
    # These fixtures never enter the publisher's release history. Changing a test
    # timeout or preflight path must not imply a different OCR deployment.
    deployments = {
        key: {'fixed_sha256': digest([profile, row['revision'], row['upstream_model']]),
              'context_window_tokens': None}
        for key, row in catalog.items() if row.get('upstream_model')
    }
    snapshot = build_snapshot(catalog, settings, deployments)
    for name, data in [('model-capabilities.json', snapshot), ('model-names.json', catalog.record())]:
        fd = os.open(private / name, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, allow_nan=False)


if __name__ == '__main__':
    from maas_platform.config import Settings
    write_fixtures(Settings.from_env(), Path('/work'))
