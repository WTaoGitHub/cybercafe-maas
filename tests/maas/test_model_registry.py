"""No services or credentials required. Run python -m pytest tests/maas/test_model_registry.py."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import pytest

from maas_platform.model_ids import (
    EXTERNAL_MODEL_IDS, PUBLIC_MODEL_IDS, UNLISTED_MODELS, build_catalog, digest,
    external_model_id, external_record, input_model_id, load_catalog, merge_catalogs, valid_model_id,
)
from scripts.maas.accept_model import source_digest
from scripts.maas.publish_models import parse_args, run


MODEL = {'driver': 'gpustack.ocr', 'upstream_model': 'private/route', 'revision': 'r1', 'max_runtime_s': 20}


def write(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


def command(mode, root, *flags):
    # Fixtures here exercise the namespace and the publication lock. Provide a
    # pre-accepted, shared OCR deployment for these tests, never for rollback.
    if '--catalog' in flags:
        raw = Path(flags[flags.index('--catalog') + 1])
        try:
            models = json.loads(raw.read_text())
        except ValueError:
            models = {}
        evidence = {key: {'source_sha256': source_digest(key, model),
                          'fixed_sha256': digest('same verified weights'),
                          'context_window_tokens': None, 'verified_at': 1}
                    for key, model in models.items()}
        path = root / ('accepted-' + digest(evidence)[:12])
        if not path.exists():
            write(path, evidence)
        flags += ('--acceptance', path)
    return run(parse_args([mode, '--root', str(root), *map(str, flags)]))


def publish(root, *flags):
    plan = command('preflight', root, *flags)
    return command('publish', root, '--base', plan['base'], '--candidate', plan['candidate'], *flags)


def load(root):
    return load_catalog(root / 'current/catalog.json', root / 'current/model-names.json')


def test_complete_static_declarations_and_precise_inputs(tmp_path):
    keys = [*PUBLIC_MODEL_IDS, *UNLISTED_MODELS]
    data = dict.fromkeys(keys, MODEL)
    catalog = load_catalog(write(tmp_path / 'catalog', data))
    assert len(catalog) == 7 and len(catalog.exact) == len(catalog.names) == 13
    for key, external in EXTERNAL_MODEL_IDS.items():
        assert catalog.exact[external] == catalog.exact[key] == input_model_id(external) == key
        assert catalog.public[key] == external_model_id(key) == external
        row = {'model': key, 'revision': key, 'message': {'model': key}}
        assert external_record(row) == {**row, 'model': external}
        assert row['model'] == key
    assert external_model_id('ocr.default') == 'ocr.default'
    assert catalog.exact['PP-OCRv4'] == catalog.exact['ocr.default'] == 'ocr.default'
    assert 'pp-ocrv4' not in catalog.exact and 'private/route' not in catalog.exact
    assert all(catalog.exact[catalog.public[key]] == key for key in keys)
    assert catalog == data and digest(catalog) == digest(data)
    assert not build_catalog({}).exact
    custom = build_catalog({'internal': MODEL}, declarations=[('internal', 'external', False)], aliases=[])
    assert custom.exact == {'external': 'internal'}


def test_nvfp4_external_id_is_reserved_until_catalog_entry_exists():
    key = 'qwen4-35b-a3b-nvfp4-5070'
    external = 'Qwen4-35B-A3B-NVFP4-EDL'
    q4 = 'qwen4-35b-a3b-ud-q4-k-xl'
    catalog = build_catalog({q4: MODEL})
    assert catalog.public == {q4: 'Qwen4-35B-A3B-Lite-EDL'}
    for name in (key, external):
        assert catalog.names[name]['status'] == 'reserved'
        assert name not in catalog.exact
    active = build_catalog({q4: MODEL, key: MODEL}, history=[('previous', catalog.names)])
    assert active.public[key] == external
    assert active.exact[external] == active.exact[key] == key
    assert input_model_id(external) == key
    assert external_record({'model': key}) == {'model': external}


@pytest.mark.parametrize('bad', ['a b', ' a', 'a\n', 'x/y', '..', '-a', '中文', 'x' * 129, '', None])
def test_names_are_ascii_path_segments(bad):
    assert not valid_model_id(bad)
    with pytest.raises(ValueError):
        build_catalog({bad: MODEL})
    assert valid_model_id('0' + '-._' + 'a' * 124)


@pytest.mark.parametrize('bad', ['PP-OCRv4', 'pp-ocrv4', 'OCR.default', *EXTERNAL_MODEL_IDS.values(),
                                 next(iter(UNLISTED_MODELS)).upper()])
def test_unavailable_static_models_still_reserve_their_names(bad):
    with pytest.raises(ValueError, match='conflict'):
        build_catalog({bad: MODEL})


@pytest.mark.parametrize('mapping', [
    {'a': 'Same', 'b': 'Same'}, {'a': 'Same', 'b': 'SAME'}, {'a': 'B'},
    {'a': 'PP-OCRv4'}, {'unknown': 'Typo'}, {'a': ''}, {'a': ['many']},
])
def test_external_ids_are_unambiguous(mapping):
    with pytest.raises(ValueError):
        build_catalog({'a': MODEL, 'b': MODEL}, mappings=mapping)


def test_rename_and_rollback_do_not_reassign_or_accept_old_names(tmp_path):
    key = 'qwen4-35b-a3b-ud-q4-k-xl'
    lite = 'Qwen4-35B-A3B-Lite'
    data = {key: MODEL}
    old = build_catalog(data, mappings={}, aliases=[(lite, key)])
    current = build_catalog(data, history=[('before', old.names)])
    loaded = load_catalog(write(tmp_path / 'catalog', data), write(tmp_path / 'names', current.record()))
    assert loaded.public[key] == EXTERNAL_MODEL_IDS[key]
    assert lite not in loaded.exact and lite not in loaded.historical
    assert loaded.names[lite]['status'] == 'retired'
    retired = build_catalog({}, history=[('removed', loaded.names)])
    assert lite not in retired.historical
    assert lite not in build_catalog(data, history=[('restored', retired.names)]).exact
    assert loaded.digest == old.digest
    new = build_catalog(data, mappings={key: 'Next'}, history=[('current', loaded.names)])
    assert new.exact == {key: key, 'Next': key}
    restored = build_catalog(data, history=[('new', new.names), ('current', loaded.names)])
    assert restored.public == loaded.public and restored.exact == loaded.exact
    assert restored.names['Next']['status'] == 'retired'
    with pytest.raises(ValueError, match='conflict'):
        build_catalog(data, mappings={'qwen3.5-9b-fp8': 'Next'}, history=[('rollback', restored.names)])


@pytest.mark.parametrize('raw', ['{"m":{},"m":{}}', '{"m":{"driver":"x","driver":"y"}}',
                                 '{"m":{"nested":[{"a":1,"a":2}]}}'])
def test_reject_duplicate_keys_at_every_depth(tmp_path, raw):
    path = tmp_path / 'first'
    path.write_text(raw)
    with pytest.raises(ValueError, match='first: duplicate JSON key'):
        load_catalog(path)
    other = write(tmp_path / 'second', {'k': MODEL})
    with pytest.raises(ValueError, match='first.*second'):
        merge_catalogs([write(path, {'k': MODEL}), other])


@pytest.mark.parametrize('declarations,aliases', [
    ([('a', 'id', False), ('b', 'id', False)], []),
    ([('a', 'id', False), ('a', 'other', False)], []),
    ([('a', 'A', False)], []),
    ([('a', 'id', False)], [('ID', 'a')]),
    ([('a', 'id', True)], [('a', 'a')]),
    ([('a', 'id', False)], [('x', 'a'), ('x', 'a')]),
    ([('a', 'id', False)], [('x', 'a'), ('y', 'x')]),
    ([], [('x', 'y'), ('y', 'x')]),
    ([], [('x', 'unknown')]),
])
def test_check_raw_declarations_before_creating_maps(declarations, aliases):
    with pytest.raises(ValueError):
        build_catalog({}, declarations=declarations, aliases=aliases)


def test_release_activation_retirement_restore_and_upgrade(tmp_path):
    candidate = write(tmp_path / 'candidate', {'ocr.default': MODEL, 'shared': MODEL})
    assert command('preflight', tmp_path, '--catalog', candidate)['base'] == 'initial'
    assert not (tmp_path / 'current').exists() and not any(tmp_path.glob('.publish-*'))
    with pytest.raises(ValueError, match='operation mismatch'):
        publish(tmp_path, '--catalog', candidate, '--add', 'shared')
    initial = publish(tmp_path, '--catalog', candidate, '--add', 'ocr.default', '--add', 'shared')
    assert load(tmp_path).exact['PP-OCRv4'] == 'ocr.default'
    runtime = tmp_path / 'current/model-names.json'
    assert not runtime.stat().st_mode & 0o222
    if os.geteuid() == 0:
        assert runtime.stat().st_gid == 10001 and runtime.stat().st_mode & 0o040
    write(candidate, {'shared': {**MODEL, 'revision': 'r2'}})
    with pytest.raises(ValueError, match='operation mismatch'):
        publish(tmp_path, '--catalog', candidate, '--retire', 'ocr.default')
    assert os.readlink(tmp_path / 'current') == initial['candidate']
    publish(tmp_path, '--catalog', candidate, '--retire', 'ocr.default', '--upgrade', 'shared')
    assert load(tmp_path).exact == {'shared': 'shared'}
    assert load(tmp_path).historical['PP-OCRv4'] == 'ocr.default'
    write(candidate, {'ocr.default': MODEL})
    with pytest.raises(ValueError, match='operation mismatch'):
        publish(tmp_path, '--catalog', candidate, '--add', 'ocr.default', '--retire', 'shared')
    publish(tmp_path, '--catalog', candidate, '--restore', 'ocr.default', '--retire', 'shared')
    assert load(tmp_path).exact['PP-OCRv4'] == 'ocr.default'
    assert 'PP-OCRv4' not in load(tmp_path).historical


def test_bootstrap_history_and_rollback_keep_union(tmp_path):
    candidate = write(tmp_path / 'models', {'a': MODEL})
    old = write(tmp_path / 'retired', {'retired': {'id': 'Old', 'aliases': ['Legacy']}})
    baseline = publish(tmp_path, '--retired', old, '--catalog', candidate, '--add', 'a')
    assert load(tmp_path).historical['Legacy'] == 'retired'
    write(candidate, {'a': MODEL, 'b': MODEL})
    newer = publish(tmp_path, '--catalog', candidate, '--add', 'b')
    publish(tmp_path, '--rollback', baseline['candidate'])
    rolled_back = load(tmp_path)
    assert rolled_back.exact == {'a': 'a'} and rolled_back.historical['b'] == 'b'
    for name in ('B', 'legacy', 'Old', 'RETIRED'):
        with pytest.raises(ValueError, match='conflict'):
            command('preflight', tmp_path, '--catalog', write(candidate, {name: MODEL}))
    archived = tmp_path / newer['candidate'] / 'release.json'
    fresh = tmp_path / 'fresh'
    fresh.mkdir()
    write(candidate, {'a': MODEL})
    publish(fresh, '--history', archived, '--catalog', candidate, '--restore', 'a')
    assert load(fresh).historical['b'] == 'b'
    assert load(fresh).historical['Old'] == 'retired'


def test_same_base_only_one_publisher_can_win(tmp_path):
    path = write(tmp_path / 'models', {'shared': MODEL})
    flags = ['--catalog', path, '--add', 'shared']
    plan = command('preflight', tmp_path, *flags)

    def submit(_):
        try:
            command('publish', tmp_path, '--base', 'initial', '--candidate', plan['candidate'], *flags)
            return 'published'
        except ValueError as exc:
            assert 'stale release base' in str(exc)
            return 'rejected'

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == ['published', 'rejected']
    assert load(tmp_path) == {'shared': MODEL}


def test_changed_or_damaged_candidate_preserves_active_release(tmp_path):
    path = write(tmp_path / 'models', {'a': MODEL})
    publish(tmp_path, '--catalog', path, '--add', 'a')
    write(path, {'a': {**MODEL, 'revision': 'r2'}})
    plan = command('preflight', tmp_path, '--catalog', path)
    write(path, {'a': {**MODEL, 'revision': 'r3'}})
    with pytest.raises(ValueError, match='candidate changed'):
        command('publish', tmp_path, '--catalog', path, '--base', plan['base'],
                '--candidate', plan['candidate'], '--upgrade', 'a')
    path.write_text('{')
    with pytest.raises(ValueError, match='malformed JSON'):
        publish(tmp_path, '--catalog', path)
    assert load(tmp_path) == {'a': MODEL}


def test_corrupt_or_inconsistent_record_cannot_load(tmp_path):
    path = write(tmp_path / 'models', {'m': MODEL})
    names = tmp_path / 'names'
    with pytest.raises(ValueError):
        load_catalog(path, names)
    record = load_catalog(path).record()
    for field, value in [('version', 2), ('catalog_sha256', '0' * 64), ('sha256', 'bad'), ('names', {})]:
        with pytest.raises(ValueError):
            load_catalog(path, write(names, {**record, field: value}))
    record['names'].pop('PP-OCRv4')
    record['sha256'] = digest({k: v for k, v in record.items() if k != 'sha256'})
    with pytest.raises(ValueError, match='inconsistent'):
        load_catalog(path, write(names, record))
    write(names, load_catalog(path).record())
    write(path, {'m': {**MODEL, 'revision': 'r2'}})
    with pytest.raises(ValueError, match='digest'):
        load_catalog(path, names)


def test_preflight_verifies_binding_capacity_and_protocol_without_route_disclosure(tmp_path):
    candidate = write(tmp_path / 'models', {'ocr.default': MODEL})
    bindings = write(tmp_path / 'bindings', {'credentials': [{'models': ['PP-OCRv4'], 'secret_file': 'sensitive'}]})
    with pytest.raises(ValueError, match='unknown logical key') as error:
        command('preflight', tmp_path, '--catalog', candidate, '--bindings', bindings)
    assert 'sensitive' not in str(error.value)
    write(bindings, {'credentials': [{'models': ['ocr.default']}]})
    pool = {'model_id': 1, 'cluster_id': 1, 'owner_principal_id': 1, 'queue_limit': 1, 'routes': {'bad': 1}}
    policy = write(tmp_path / 'policy', {'pools': {'example': pool}})
    with pytest.raises(ValueError, match='coverage mismatch'):
        command('preflight', tmp_path, '--catalog', candidate, '--capacity-policy', policy)
    pool['routes'] = {'ocr.default': 1}
    write(policy, {'pools': {'example': pool}})
    result = command('preflight', tmp_path, '--catalog', candidate, '--bindings', bindings, '--capacity-policy', policy)
    assert 'private/route' not in json.dumps(result)
    for driver in ('mock', 'not.registered', 'gpustack.responses'):
        write(candidate, {'bad': {**MODEL, 'driver': driver}})
        with pytest.raises(ValueError, match='protocol') as error:
            command('preflight', tmp_path, '--catalog', candidate)
        assert 'private/route' not in str(error.value)


def test_publish_is_bound_to_reviewed_inputs(tmp_path):
    candidate = write(tmp_path / 'models', {'k': MODEL})
    pool = {'model_id': 1, 'cluster_id': 1, 'owner_principal_id': 1, 'queue_limit': 1, 'routes': {'k': 1}}
    policy = write(tmp_path / 'policy', {'pools': {'pool': pool}})
    binding = write(tmp_path / 'bindings', {'credentials': [{'models': ['k'], 'project': 'one'}]})
    options = ['--catalog', candidate, '--add', 'k']
    with_policy = ['--capacity-policy', policy]
    with_binding = ['--bindings', binding]
    plan = command('preflight', tmp_path, *options, *with_policy, *with_binding)
    reviewed = ['--base', plan['base'], '--candidate', plan['candidate'], *options]
    for flags in (with_policy, with_binding, []):
        with pytest.raises(ValueError, match='candidate changed'):
            command('publish', tmp_path, *reviewed, *flags)
    write(binding, {'credentials': [{'models': ['k'], 'project': 'two'}]})
    with pytest.raises(ValueError, match='candidate changed'):
        command('publish', tmp_path, *reviewed, *with_binding, *with_policy)
    write(binding, {'credentials': [{'models': ['k'], 'project': 'one'}]})
    write(policy, {'pools': {'pool': {**pool, 'queue_limit': 2}}})
    with pytest.raises(ValueError, match='candidate changed'):
        command('publish', tmp_path, *reviewed, *with_binding, *with_policy)
    recovery_plan = command('preflight', tmp_path, *options, '--require-recovery')
    with pytest.raises(ValueError, match='candidate changed'):
        command('publish', tmp_path, '--base', 'initial', '--candidate', recovery_plan['candidate'], *options)
    assert not (tmp_path / 'current').exists()


def test_input_resolver_excludes_internal_keys(monkeypatch):
    from maas_platform import model_ids
    assert model_ids.input_model_id('PP-OCRv4') == 'ocr.default'
    assert model_ids.input_model_id('my.runtime.key') == 'my.runtime.key'
    monkeypatch.setattr(model_ids, '_static', build_catalog({'private': MODEL},
                        declarations=[('private', 'public', False)], aliases=[]))
    assert model_ids.input_model_id('private') is None


def test_initial_pointer_switch_error_is_retryable(tmp_path, monkeypatch):
    candidate = write(tmp_path / 'model', {'k': MODEL})

    def fail_switch(*_):
        raise OSError('pointer replacement failed')

    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', fail_switch)
        with pytest.raises(OSError, match='pointer replacement'):
            publish(tmp_path, '--catalog', candidate, '--add', 'k')
    assert not (tmp_path / 'current').exists() and not any(tmp_path.glob('.publish-*'))
    publish(tmp_path, '--catalog', candidate, '--add', 'k')
    assert load(tmp_path).exact == {'k': 'k'}
