"""Offline release-record and isolated smoke fixtures. No database or Docker required."""
import asyncio
import json

import pytest

from maas_platform import capacity_admission, capacity_observe, gpu_daily_watch, worker
from maas_platform.config import Settings
from maas_platform.errors import ServiceError
from maas_platform.model_ids import build_catalog, digest, load_catalog, verify_record
from maas_platform.model_snapshot import load_snapshot
from scripts.maas.smoke_catalog import write_fixtures


def test_snapshot_record_preserves_old_reservations_and_catalog_fingerprint(tmp_path):
    data = {'ocr.default': {'revision': 'original'}}
    prior = build_catalog({**data, 'former': {}})
    legacy = prior.record()
    assert legacy['version'] == 1 and 'capabilities_sha256' not in legacy
    old_names = verify_record(legacy, 'old release', prior)
    current = build_catalog(data, history=[('old release', old_names)])
    current.capabilities_sha256 = digest({'models': {}})
    record = current.record()
    assert record['version'] == 2
    assert record['catalog_sha256'] == current.digest == digest(data)
    path, names = tmp_path / 'catalog.json', tmp_path / 'model-names.json'
    path.write_text(json.dumps(data))
    names.write_text(json.dumps(record))
    loaded = load_catalog(path, names)
    assert loaded.record() == record
    assert loaded.capabilities_sha256 == current.capabilities_sha256
    assert 'former' not in loaded.exact and loaded.historical['former'] == 'former'
    with pytest.raises(ValueError, match='conflict'):
        build_catalog({'FORMER': {}}, history=[(names, loaded.names)])
    # A different snapshot must also change the release's name checksum.
    loaded.capabilities_sha256 = digest({'models': {'ocr.default': {}}})
    assert loaded.record()['sha256'] != record['sha256']
    assert loaded.digest == current.digest
    with pytest.raises(ValueError, match='digest'):
        verify_record({**record, 'capabilities_sha256': loaded.capabilities_sha256}, 'mixed')


@pytest.mark.parametrize('changes', [
    {'version': True}, {'version': 2}, {'version': 3}, {'capabilities_sha256': '1' * 64},
    {'version': 2, 'capabilities_sha256': None}, {'version': 2, 'capabilities_sha256': 'Z' * 64},
    {'version': 2, 'capabilities_sha256': '0' * 63}, {'version': 2, 'capabilities_sha256': 42},
])
def test_name_record_version_defines_digest_requirements(changes):
    record = {**build_catalog({}).record(), **changes}
    record.pop('sha256')
    with pytest.raises(ValueError, match='version or digest'):
        verify_record({**record, 'sha256': digest(record)}, 'invalid')


def test_historical_record_requires_all_active_owners():
    data = {'new': {}}
    record = build_catalog(data).record()
    record['names'].pop('new')
    record.pop('sha256')
    with pytest.raises(ValueError, match='active model owners'):
        verify_record({**record, 'sha256': digest(record)}, 'history', data)


def test_release_consumers_reject_bad_names_before_opening_a_connection(tmp_path, monkeypatch):
    model_file = tmp_path / 'catalog.json'
    names_file = tmp_path / 'custom-names.json'
    policy_file = tmp_path / 'policy.json'
    model_file.write_text(json.dumps({'ocr.default': {
        'driver': 'gpustack.ocr', 'revision': 'r1', 'upstream_model': 'ocr', 'max_runtime_s': 30}}))
    catalog = load_catalog(model_file)
    catalog.capabilities_sha256 = digest('sample')
    names_file.write_text(json.dumps(catalog.record()))
    policy_file.write_text(json.dumps({'pools': {'pool': {
        'cluster_id': 1, 'model_id': 1, 'owner_principal_id': 1, 'routes': {'ocr.default': 1}, 'queue_limit': 1}}}))
    policy_file.chmod(0o600)
    settings = Settings('postgresql://example.invalid/test', tmp_path, '', tmp_path, model_file, tmp_path,
                        capacity_policy_file=policy_file, model_names_file=names_file)
    assert capacity_admission.configuration(settings)[1] == {'ocr.default': 'pool'}
    names_file.write_text('{"version":1,"version":2}')
    monkeypatch.setenv('MAAS_MODEL_NAMES_FILE', str(names_file))
    monkeypatch.setattr(Settings, 'from_env', lambda: settings)
    with pytest.raises(ServiceError) as err:
        capacity_admission.configuration(settings)
    assert err.value.code == 'CAPACITY_UNAVAILABLE'
    with pytest.raises(ValueError, match='duplicate JSON key'):
        asyncio.run(capacity_observe.observe(settings, policy_file, None, None))
    with pytest.raises(ValueError, match='duplicate JSON key'):
        asyncio.run(gpu_daily_watch.observe(None, None, model_file))
    with pytest.raises(ValueError, match='duplicate JSON key'):
        worker._serve()


@pytest.mark.parametrize('profile,database', [
    ('smoke', 'maas_smoke_test'), ('p2', 'maas_p2_test'), ('offline002', 'maas_offline_test'),
])
def test_smoke_catalog_generates_consistent_release_for_each_harness(tmp_path, profile, database):
    private = tmp_path / '.secrets' / profile
    private.mkdir(parents=True)
    model_file = private / 'catalog.json'
    models = {'mock.echo': {'driver': 'mock', 'revision': '1', 'max_runtime_s': 10}}
    if profile != 'smoke':
        models['ocr.default'] = {'driver': 'gpustack.ocr', 'revision': '1', 'max_runtime_s': 25,
                                 'upstream_model': 'test-ocr'}
    model_file.write_text(json.dumps(models))
    settings = Settings('postgresql://example.invalid/' + database, tmp_path, '', tmp_path, model_file, tmp_path,
                        model_names_file=private / 'model-names.json')
    snapshot_path = private / 'model-capabilities.json'
    write_fixtures(settings, tmp_path)
    catalog = settings.catalog()
    snapshot = load_snapshot(snapshot_path, catalog, settings)
    assert set(snapshot.models) == (set(models) - {'mock.echo'})
    if profile == 'p2':
        assert snapshot.models['ocr.default'].limits.execution_timeout_seconds == 25
        models['ocr.default']['max_runtime_s'] = 3
        model_file.write_text(json.dumps(models))
        write_fixtures(settings, tmp_path)
        updated = load_snapshot(snapshot_path, settings.catalog(), settings)
        assert updated.sha256 != snapshot.sha256
        assert updated.models['ocr.default'].limits.execution_timeout_seconds == 3
    settings.database_url = 'postgresql://example.invalid/other'
    with pytest.raises(ValueError, match='dedicated'):
        write_fixtures(settings, tmp_path)
