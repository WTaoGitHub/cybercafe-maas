"""Offline deployment acceptance, publication and rollback with a synthetic GPUStack."""
import json
from types import SimpleNamespace

import httpx
import pytest

from maas_platform.model_ids import build_catalog, digest, load_catalog, read_object
from maas_platform.model_snapshot import load_snapshot
from maas_platform.responses_connector import VISION_CHAT_MODEL as QWEN
from scripts.maas.accept_model import verify_deployment
from scripts.maas.publish_models import parse_args, run


GEN = dict(driver='gpustack.responses', upstream_model='org/test', revision='r1', max_runtime_s=120)
OCR = dict(driver='gpustack.ocr', upstream_model='org/ocr', revision='r2', max_runtime_s=25)
PP = 'ocr.default'
MB = 1024 ** 2


def record(key=QWEN, model=GEN, *, context=33792, weights='a' * 64, quantization='q4', **overrides):
    deployment = dict(name=model['upstream_model'], backend_parameters=['--vision', 'dynamic'],
                      access_policy='authed')
    deployment.update(overrides)
    calls = []

    def get(req):
        calls.append(req.url.raw_path)
        if req.url.path == '/token-auth':
            assert req.headers['x-higress-llm-model'] == model['upstream_model']
            return httpx.Response(200)
        metadata = context if isinstance(context, dict) else {'n_ctx': context}
        return httpx.Response(200, json={'object': 'list', 'data': [
            dict(id=model['upstream_model'], object='model', created=1, owned_by='gpustack',
                 meta={**metadata, 'private_field': 'do-not-store'})]})

    with httpx.Client(transport=httpx.MockTransport(get), base_url='http://upstream.test') as client:
        entry = verify_deployment(client, key, model, deployment, weights, quantization)
    assert calls == [b'/v1/models?with_meta=true', b'/token-auth']
    assert entry['verified_at'] > 0
    return entry


def write(path, data):
    path.write_text(json.dumps(data))
    return path


def publish(root, data, accepted=None, *flags):
    def command(mode, *options):
        return run(parse_args([mode, '--root', str(root), *args, *flags, *options]))

    args = []
    if data is not None:
        args += ['--catalog', str(write(root / 'candidate', data))]
    if accepted is not None:
        args += ['--acceptance', str(write(root / 'accepted', accepted))]
    plan = command('preflight')
    return command('publish', '--base', plan['base'], '--candidate', plan['candidate'])


def load(root, size=10 * MB):
    current = root / 'current'
    catalog = load_catalog(current / 'catalog.json', current / 'model-names.json')
    return load_snapshot(current / 'model-capabilities.json', catalog, SimpleNamespace(max_input_bytes=size))


@pytest.mark.parametrize('meta,expected', [
    ({'max_model_len': 2048}, 2048), ({'max_model_len': 12, 'n_ctx': 12}, 12),
    ({'max_model_len': 12, 'n_ctx': 13}, None), ({'n_ctx': True}, None), ({}, None),
])
def test_only_verified_context_survives_publication(tmp_path, meta, expected):
    published = publish(tmp_path, {QWEN: GEN}, {QWEN: record(context=meta)}, '--add', QWEN)
    snap = load(tmp_path)
    assert snap.sha256 == published['capabilities_sha256']
    assert snap.models[QWEN].limits.context_window_tokens == expected
    raw = (tmp_path / 'current/model-capabilities.json').read_text()
    assert not any(secret in raw for secret in ('org/test', 'do-not-store', 'credentials', 'created', 'owned_by'))
    assert not (tmp_path / 'current/model-capabilities.json').stat().st_mode & 0o222
    assert read_object(tmp_path / 'current/catalog.json') == {QWEN: GEN}


def test_acceptance_requires_exact_visible_authenticated_deployment():
    with pytest.raises(ValueError, match='authenticated'):
        record(name='test')
    with pytest.raises(ValueError, match='authenticated'):
        record(access_policy='public')
    row = dict(id='org/test', object='model', created=1, owned_by='gpustack')
    for routes, status in [([], 200), ([row, row], 200), ([row], 403)]:
        def reply(req):
            if req.url.path == '/token-auth':
                return httpx.Response(status)
            return httpx.Response(200, json={'object': 'list', 'data': routes})

        with httpx.Client(base_url='http://upstream.test', transport=httpx.MockTransport(reply)) as client:
            with pytest.raises(ValueError, match='not visible|authorization'):
                verify_deployment(client, QWEN, GEN, dict(name='org/test', access_policy='authed',
                                  backend_parameters=[]), 'b' * 64, 'q4')


@pytest.mark.parametrize('change', [dict(context=65536), dict(weights='1' * 40),
                                    dict(quantization='fp8'), dict(backend_parameters=['--no-vision'])])
def test_upgrades_and_restore_cannot_change_model_identity(tmp_path, change):
    old = publish(tmp_path, {QWEN: GEN}, {QWEN: record()}, '--add', QWEN)
    altered = {**GEN, 'revision': 'r2'}
    with pytest.raises(ValueError, match='stale deployment'):
        publish(tmp_path, {QWEN: altered}, None, '--upgrade', QWEN)
    with pytest.raises(ValueError, match='new logical key'):
        publish(tmp_path, {QWEN: altered}, {QWEN: record(model=altered, **change)}, '--upgrade', QWEN)
    assert load(tmp_path).sha256 == old['capabilities_sha256']
    publish(tmp_path, {}, None, '--retire', QWEN)
    with pytest.raises(ValueError, match='new logical key'):
        publish(tmp_path, {QWEN: GEN}, {QWEN: record(**change)}, '--restore', QWEN)
    assert not load(tmp_path).models


def test_new_deployment_requires_verification_and_shared_route_agreement(tmp_path):
    with pytest.raises(ValueError, match='missing or stale'):
        publish(tmp_path, {PP: OCR}, None, '--add', PP)
    assert not (tmp_path / 'current').exists()
    publish(tmp_path, {PP: OCR}, {PP: record(PP, OCR)}, '--add', PP)
    shared = {PP: OCR, 'another': OCR}
    with pytest.raises(ValueError, match='shared deployment'):
        publish(tmp_path, shared, {'another': record('another', OCR, weights='c' * 64)}, '--add', 'another')
    publish(tmp_path, shared, {'another': record('another', OCR)}, '--add', 'another')
    assert set(load(tmp_path).models) == {PP, 'another'}


def test_offline_platform_upgrade_restart_and_rollback(tmp_path, monkeypatch):
    initial = publish(tmp_path, {PP: OCR}, {PP: record(PP, OCR)}, '--add', PP)
    old = load(tmp_path)
    monkeypatch.setattr(httpx.Client, 'send', lambda *a: pytest.fail('unexpected network access'))
    current = publish(tmp_path, {PP: OCR}, None, '--max-input-bytes', str(MB))
    assert current['catalog_sha256'] == initial['catalog_sha256']
    assert current['capabilities_sha256'] != initial['capabilities_sha256']
    assert load(tmp_path, MB).models[PP].limits.max_total_image_bytes == MB
    with pytest.raises(ValueError, match='platform'):
        load(tmp_path)
    with pytest.raises(ValueError, match='rollback requires'):
        publish(tmp_path, None, None, '--rollback', initial['candidate'], '--max-input-bytes', str(MB))
    publish(tmp_path, None, None, '--rollback', initial['candidate'])
    assert load(tmp_path) == old
    publish(tmp_path, {PP: {**OCR, 'max_runtime_s': 18}}, None, '--upgrade', PP)
    assert load(tmp_path).models[PP].limits.execution_timeout_seconds == 18


def test_reverification_excludes_placement_and_cannot_erase_context(tmp_path):
    publish(tmp_path, {QWEN: GEN}, {QWEN: record(context={})}, '--add', QWEN)
    assert load(tmp_path).models[QWEN].limits.context_window_tokens is None
    publish(tmp_path, {QWEN: GEN}, {QWEN: record(replicas=3, worker_selector={'class': 'other'})})
    with pytest.raises(ValueError, match='cannot discard'):
        publish(tmp_path, {QWEN: GEN}, {QWEN: record(context={'n_ctx': -1})})
    assert load(tmp_path).models[QWEN].limits.context_window_tokens == 33792


@pytest.mark.parametrize('fault', ['missing', 'extra', 'id', 'code', 'private', 'tamper', 'schema'])
def test_reject_damaged_or_mixed_snapshot(tmp_path, fault):
    publish(tmp_path, {QWEN: GEN}, {QWEN: record()}, '--add', QWEN)
    snapshot = read_object(tmp_path / 'current/model-capabilities.json')
    catalog = build_catalog({QWEN: GEN})
    original = digest(snapshot)
    models = snapshot['models']
    if fault == 'missing':
        del models[QWEN]
    elif fault == 'extra':
        models['extra'] = models[QWEN]
    elif fault == 'id':
        models[QWEN]['id'] = 'wrong'
    elif fault == 'code':
        snapshot['platform']['protocol_sha256'] = '0' * 64
    elif fault == 'private':
        models[QWEN]['capabilities']['limits']['meta'] = {}
    elif fault == 'schema':
        models[QWEN]['capabilities']['endpoints'] = []
    else:
        models[QWEN]['capabilities']['limits']['context_window_tokens'] = 100
    catalog.capabilities_sha256 = original if fault == 'tamper' else digest(snapshot)
    with pytest.raises(ValueError, match='capabilit'):
        load_snapshot(write(tmp_path / 'broken', snapshot), catalog, SimpleNamespace(max_input_bytes=10 * MB))


@pytest.mark.parametrize('params', [['--max-context', '2048'], ['--max-model-len=2048']])
def test_context_in_deployment_manifest_cannot_override_upstream_evidence(params):
    with pytest.raises(ValueError, match='does not match GPUStack'):
        record(backend_parameters=params)
    assert record(backend_parameters=params, context={})['context_window_tokens'] is None


def test_acceptance_cli_uses_inference_key_and_writes_only_summary(tmp_path, monkeypatch):
    from scripts.maas import accept_model

    catalog = write(tmp_path / 'catalog.json', {QWEN: GEN})
    config = write(tmp_path / 'deployment.yaml', {'model': {
        'name': GEN['upstream_model'], 'access_policy': 'authed', 'backend_parameters': [],
        'env': {'TOKEN': 'private-engine-value'}}})
    secret = tmp_path / 'key'
    secret.write_text('test-inference-key')
    secret.chmod(0o600)
    out = tmp_path / 'acceptance.json'

    def handle(req):
        assert req.headers['authorization'] == 'Bearer test-inference-key'
        assert req.url.host == '127.0.0.1' and req.method == 'GET'
        if req.url.path == '/token-auth':
            return httpx.Response(200)
        assert req.url.raw_path == b'/v1/models?with_meta=true'
        return httpx.Response(200, json={'object': 'list', 'data': [
            dict(id=GEN['upstream_model'], object='model', created=100,
                 owned_by='example', meta={'n_ctx': 33792, 'raw': 'secret-value'})]})

    factory = httpx.Client
    monkeypatch.setattr(accept_model.httpx, 'Client', lambda **kw: factory(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr('sys.argv', ['accept_model', '--name', QWEN, '--catalog', str(catalog),
        '--deployment', str(config), '--key-file', str(secret), '--weights', 'd' * 64,
        '--quantization', 'q4', '--url', 'http://127.0.0.1:8020', '--output', str(out)])
    accept_model.main()
    assert not out.stat().st_mode & 0o077
    assert not any(v in out.read_text() for v in (secret.read_text(), 'private-engine-value', 'secret-value', 'org/'))
    accepted = read_object(out)
    assert accepted[QWEN]['context_window_tokens'] == 33792
    publish(tmp_path, {QWEN: GEN}, accepted, '--add', QWEN)
    assert load(tmp_path).models[QWEN].limits.context_window_tokens == 33792
    with pytest.raises(FileExistsError):
        accept_model.main()


def test_rollback_restores_original_response_and_remembers_verified_parameters(tmp_path):
    old = publish(tmp_path, {QWEN: GEN}, {QWEN: record(context={})}, '--add', QWEN)
    publish(tmp_path, {QWEN: GEN}, {QWEN: record()})
    restored = publish(tmp_path, None, None, '--rollback', old['candidate'])
    assert restored['capabilities_sha256'] == old['capabilities_sha256']
    assert load(tmp_path).models[QWEN].limits.context_window_tokens is None
    with pytest.raises(ValueError, match='new logical key'):
        publish(tmp_path, {QWEN: GEN}, {QWEN: record(context=65536)})
    publish(tmp_path, {QWEN: GEN})
    assert load(tmp_path).models[QWEN].limits.context_window_tokens == 33792


def test_local_driver_cannot_take_over_an_active_or_retired_gpu_identity(tmp_path):
    publish(tmp_path, {PP: OCR}, {PP: record(PP, OCR)}, '--add', PP)
    local = {PP: {'driver': 'mock', 'revision': 'r3', 'max_runtime_s': 25}}
    with pytest.raises(ValueError, match='local adapter'):
        publish(tmp_path, local, None, '--upgrade', PP)
    publish(tmp_path, {}, None, '--retire', PP)
    with pytest.raises(ValueError, match='local adapter'):
        publish(tmp_path, local, None, '--restore', PP)


def test_timeout_upgrade_reuses_verified_deployment_and_rebuilds_details(tmp_path):
    publish(tmp_path, {QWEN: GEN}, {QWEN: record()}, '--add', QWEN)
    original = load(tmp_path)
    assert original.models[QWEN].limits.execution_timeout_seconds == 120
    upgraded = dict(GEN, max_runtime_s=300, streaming=dict(first_output_timeout_s=120, idle_timeout_s=90))
    publish(tmp_path, {QWEN: upgraded}, None, '--upgrade', QWEN)
    current = load(tmp_path)
    detail = current.models[QWEN]
    assert current.sha256 != original.sha256 and detail.limits.context_window_tokens == 33792
    assert detail.limits.execution_timeout_seconds == 300
    for endpoint in detail.endpoints.values():
        assert endpoint.streaming_timeouts.model_dump() == {'first_output_seconds': 120, 'idle_seconds': 90}


def test_replace_in_place_and_independent_add_then_rollback(tmp_path):
    old = publish(tmp_path, {QWEN: GEN}, {QWEN: record()}, '--add', QWEN)
    updated = dict(GEN, revision='p6')
    proof = record(model=updated, context=49152, weights='b' * 64, quantization='q4-k-xl',
                   backend_parameters=['--max-context', '49152', '--prefill', '7680'])
    current = publish(tmp_path, {QWEN: updated, PP: OCR}, {QWEN: proof, PP: record(PP, OCR)},
                      '--replace', QWEN, '--add', PP)
    assert current['changes']['replace'] == [QWEN] and current['changes']['add'] == [PP]
    assert not current['changes']['upgrade']
    assert all(current['names'][n] == claim for n, claim in old['names'].items()
               if claim['owner'] == QWEN)
    assert load(tmp_path).models[QWEN].limits.context_window_tokens == 49152
    assert read_object(tmp_path / 'current/release.json')['deployments'][QWEN] == proof
    with pytest.raises(ValueError, match='new logical key'):
        publish(tmp_path, {QWEN: GEN, PP: OCR}, {QWEN: record()}, '--upgrade', QWEN)
    restored = publish(tmp_path, None, None, '--rollback', old['candidate'])
    assert restored['capabilities_sha256'] == old['capabilities_sha256']
    assert load(tmp_path).models[QWEN].limits.context_window_tokens == 33792
    assert PP in read_object(tmp_path / 'current/release.json')['deployments']
    publish(tmp_path, None, None, '--rollback', current['candidate'])
    assert load(tmp_path).models[QWEN].limits.context_window_tokens == 49152


def test_replace_requires_current_service_revision_and_matching_evidence(tmp_path):
    updated = dict(GEN, revision='p6')
    proof = record(model=updated, context=49152)
    with pytest.raises(ValueError, match='active verified'):
        publish(tmp_path, {QWEN: updated}, {QWEN: proof}, '--replace', QWEN)
    initial = publish(tmp_path, {QWEN: GEN}, {QWEN: record()}, '--add', QWEN)
    for model, evidence, message in (
        (GEN, proof, 'new revision'), (updated, None, 'new deployment evidence'),
        (updated, record(), 'stale deployment'),
        (updated, record(model=updated, context={}), 'reduce or discard'),
        (updated, record(model=updated, context=2048), 'reduce or discard'),
    ):
        with pytest.raises(ValueError, match=message):
            publish(tmp_path, {QWEN: model}, {QWEN: evidence} if evidence else None, '--replace', QWEN)
    with pytest.raises(ValueError, match='operation mismatch'):
        publish(tmp_path, {QWEN: updated}, {QWEN: proof}, '--replace', QWEN, '--upgrade', QWEN)
    assert (tmp_path / 'current').resolve().name == initial['candidate']
    publish(tmp_path, {}, None, '--retire', QWEN)
    with pytest.raises(ValueError, match='active verified'):
        publish(tmp_path, {QWEN: updated}, {QWEN: proof}, '--replace', QWEN)
