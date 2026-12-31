"""Exercise the customer routes without a DB, inference or a GPUStack management key."""
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from maas_platform.api import create_app
from maas_platform.auth import AuthConnector
from maas_platform.config import Settings
from maas_platform.model_ids import build_catalog, digest
from maas_platform.model_snapshot import build_snapshot
from maas_platform.responses_connector import NVFP4_MODEL, TEXT_MODEL, VISION_CHAT_MODEL

PATH = '/maas/v1/models'
PP = 'ocr.default'
HIDDEN = 'qwen4-35b-a3b-ud-iq4-xs'
LITE = 'Qwen4-35B-A3B-Lite-EDL'
NVFP4 = 'Qwen4-35B-A3B-NVFP4-EDL'
POA = 'Qwen3.5-9B-FP8-POA'
AUTH = {'Authorization': 'Bearer key-a'}


def _private(path, data):
    path.write_text(data)
    path.chmod(0o600)
    return path


@pytest.fixture
def discovery(tmp_path):
    models = {
        PP: ('gpustack.ocr', 25),
        'ocr.ovisocr3': ('gpustack.ovisocr3', 60),
        TEXT_MODEL: ('gpustack.chat', 60),
        VISION_CHAT_MODEL: ('gpustack.responses', 120),
        NVFP4_MODEL: ('gpustack.responses', 300),
        HIDDEN: ('gpustack.responses', 120),
    }
    data = {name: dict(driver=driver, max_runtime_s=limit, upstream_model='private/' + name, revision='r1')
            for name, (driver, limit) in models.items()}
    catalog = tmp_path / 'catalog.json'
    names = tmp_path / 'model-names.json'
    bindings = tmp_path / 'bindings.json'
    settings = Settings('unused', tmp_path, 'http://gpustack.test', bindings, catalog,
                        _private(tmp_path / 'pepper', 'pepper'), model_names_file=names)
    state = SimpleNamespace(settings=settings, data=data, calls=[], denied=set(), status=200, after_list=None)
    state.rows = [{'id': k, 'project': 'same-project', 'models': list(data) if k == 'a' else [PP],
                   'secret_file': str(_private(tmp_path / k, 'key-' + k))} for k in ('a', 'b')]

    def publish():
        catalog.write_text(json.dumps(data))
        verified = {k: {'fixed_sha256': digest(k), 'context_window_tokens':
                       {TEXT_MODEL: 2048, VISION_CHAT_MODEL: 33792, NVFP4_MODEL: 49152}.get(k)} for k in data}
        index = build_catalog(data)
        snapshot = build_snapshot(index, settings, verified)
        (tmp_path / 'model-capabilities.json').write_text(json.dumps(snapshot))
        names.write_text(json.dumps(index.record()))
        _private(bindings, json.dumps({'credentials': state.rows}))
        state.listing = {'object': 'list', 'data': [
            dict(id=m['upstream_model'], object='model', created=1700000000, owned_by='gpustack',
                 meta={'n_ctx': 33792, 'private': 'do-not-disclose'} if name != TEXT_MODEL else {'max_model_len': 2048})
            for name, m in data.items()]}
    state.publish = publish
    publish()

    def upstream(request):
        assert request.method == 'GET'
        route = request.headers.get('x-higress-llm-model')
        state.calls.append((request.url.raw_path, route))
        if request.url.path == '/v1/models':
            if state.after_list:
                state.after_list()
            return httpx.Response(state.status, json=state.listing)
        assert request.url.path == '/token-auth'
        return httpx.Response(403 if route in state.denied else 200)

    with httpx.Client(transport=httpx.MockTransport(upstream)) as client:
        state.auth = AuthConnector(settings, client)
        app = create_app(settings, state.auth)
        # No lifespan or DB. A call to inference, queue or usage accounting fails this test.
        state.client = TestClient(app)
        yield state
        state.client.close()


def _get(d, suffix='', headers=AUTH, **kwargs):
    r = d.client.request('GET', PATH + suffix, headers=headers, **kwargs)
    assert r.headers['cache-control'] == 'no-store'
    assert r.headers['x-request-id'].startswith('req_')
    if r.status_code != 200:
        assert r.json()['error']['request_id'] == r.headers['x-request-id']
    return r


def test_list_detail_and_alias_contract(discovery):
    d = discovery
    listed = _get(d).json()['data']
    assert d.calls[0] == (b'/v1/models', None)
    owners = {'PP-OCRv4': PP, 'OvisOCR3': 'ocr.ovisocr3', POA: TEXT_MODEL, LITE: VISION_CHAT_MODEL,
              NVFP4: NVFP4_MODEL}
    assert [item['id'] for item in listed] == sorted(owners)
    for item in listed:
        assert set(item) == {'id', 'object', 'created', 'owned_by'}
        d.calls.clear()
        detail = _get(d, '/' + item['id']).json()
        assert item.items() <= detail.items()
        assert 'private' not in str(detail) and 'do-not-disclose' not in str(detail)
        assert not {'alias', 'aliases', 'name'} & detail.keys()
        owner = owners[item['id']]
        assert d.calls == [(b'/v1/models', None), (b'/token-auth', 'private/' + owner)]
        assert _get(d, '/' + owner).json() == detail
        if owner == TEXT_MODEL:
            assert detail['limits']['context_window_tokens'] == 2048
        if owner == NVFP4_MODEL:
            assert detail['limits']['context_window_tokens'] == 49152
    assert d.client.get(PATH + '/PP-OCRv4/capabilities', headers=AUTH).status_code == 404
    assert d.client.post(PATH, headers=AUTH).status_code == 405


def test_document_detail_by_both_spellings(discovery):
    pytest.importorskip('pypdfium2')
    d = discovery
    config = Path(__file__).parents[2] / 'deploy/maas/catalog.document.example.json'
    d.data.update(json.loads(config.read_text()))
    d.rows[0]['models'] = list(d.data)
    d.publish()
    d.client.close()
    d.client = TestClient(create_app(d.settings, d.auth))
    item = next(m for m in _get(d).json()['data'] if m['id'] == 'Unlimited-OCR-2')
    detail = _get(d, '/document.unlimited-ocr-2').json()
    assert item.items() <= detail.items()
    assert detail == _get(d, '/Unlimited-OCR-2').json()


def test_non_disclosure_for_all_hidden_cases(discovery):
    d = discovery
    limited = {'Authorization': 'Bearer key-b'}
    assert [m['id'] for m in _get(d, headers=limited).json()['data']] == ['PP-OCRv4']
    for name, headers in [('unknown', AUTH), (HIDDEN, AUTH), ('pp-ocrv4', AUTH),
                          ('Qwen4-35B-A3B-Lite', AUTH), (LITE.lower(), AUTH), (POA.lower(), AUTH),
                          (LITE, limited), (POA, limited)]:
        d.calls.clear()
        r = _get(d, '/' + name, headers)
        assert r.status_code == 404 and len(d.calls) == 1
        assert r.json()['error'] == dict(code='MODEL_NOT_FOUND', message='Model not found',
                                         retryable=False, request_id=r.headers['x-request-id'])
    d.denied.add('private/' + VISION_CHAT_MODEL)
    assert _get(d, '/' + LITE).status_code == 404
    assert LITE not in {m['id'] for m in _get(d).json()['data']}
    d.listing['data'] = []
    assert _get(d, '/PP-OCRv4').status_code == 404
    assert _get(d).json()['data'] == []


def test_input_validation_and_credential_errors(discovery):
    d = discovery
    for headers in ({}, {'Authorization': 'Bearer invalid'}):
        assert _get(d, '/unknown', headers).status_code == 401
    assert not d.calls
    for suffix in ('/bad%20name', '/_leading', '/PP-OCRv4?x=1', '/' + 'a' * 129):
        assert _get(d, suffix).status_code == 422
    assert _get(d, '/PP-OCRv4', content=b'{}').status_code == 422
    d.status = 403
    assert _get(d, '/unknown').json()['error']['code'] == 'AUTH_DENIED'
    d.settings.bindings_file.write_text('{"credentials":[null]}')
    assert _get(d, '/unknown').json()['error']['code'] == 'BINDING_INVALID'


@pytest.mark.parametrize('change,code', [('key', 'AUTH_REVOKED'), ('remove', 'AUTH_REVOKED'),
                                        ('scope', 'MODEL_NOT_FOUND')])
def test_revocation_between_the_two_gets(discovery, change, code):
    d = discovery

    def revoke():
        if change == 'key':
            Path(d.rows[0]['secret_file']).write_text('replacement')
        elif change == 'remove':
            d.rows.pop(0)
        else:
            d.rows[0]['models'] = [PP]
        d.settings.bindings_file.write_text(json.dumps({'credentials': d.rows}))

    d.after_list = revoke
    r = _get(d, '/' + LITE)
    assert r.status_code == (404 if change == 'scope' else 403)
    assert r.json()['error']['code'] == code
    assert len(d.calls) == 1


@pytest.mark.parametrize('problem', ['duplicate', 'wrong_type', 'bad_list', 'upstream', 'timeout'])
def test_upstream_failure_is_not_empty_or_missing(discovery, problem):
    d = discovery
    if problem == 'duplicate':
        d.listing['data'].append(d.listing['data'][1])
    elif problem == 'wrong_type':
        d.listing['data'][0]['created'] = True
    elif problem == 'bad_list':
        d.listing = {}
    elif problem == 'upstream':
        d.status = 503
    else:
        def timeout(request):
            if request.url.path == '/token-auth':
                raise httpx.ReadTimeout('private data')
            return httpx.Response(200, json=d.listing)
        d.auth.client = httpx.Client(transport=httpx.MockTransport(timeout))
    for path in ('', '/PP-OCRv4'):
        r = _get(d, path)
        assert r.status_code == 503 and r.json()['error']['retryable']
        assert r.json()['error']['code'] == ('AUTH_UNAVAILABLE' if problem in ('upstream', 'timeout')
                                             else 'MODELS_UNAVAILABLE')


def test_live_visibility_and_route_fields_with_stable_published_capabilities(discovery):
    d = discovery
    assert _get(d, '/' + LITE).json()['limits']['context_window_tokens'] == 33792
    for model in d.listing['data']:
        model['meta'] = {'n_ctx': 33792, 'max_model_len': 2}
        model['created'] = 1800000000
        model['owned_by'] = 'new-owner'
    result = _get(d, '/' + LITE).json()
    assert result['limits']['context_window_tokens'] == 33792
    assert (result['created'], result['owned_by']) == (1800000000, 'new-owner')
    d.denied.add('private/' + VISION_CHAT_MODEL)
    assert _get(d, '/' + LITE).status_code == 404
    d.denied.clear()
    rows = d.listing['data']
    d.listing['data'] = []
    assert _get(d, '/' + LITE).status_code == 404
    d.listing['data'] = rows
    assert _get(d, '/' + LITE).json() == result
    d.status = 503
    assert _get(d, '/' + LITE).status_code == 503
    assert all(b'?' not in url for url, _ in d.calls)


def test_corrupt_release_blocks_startup_and_existing_process(discovery):
    d = discovery
    d.settings.catalog_file.write_text('{"ocr.default": {}, "ocr.default": {}}')
    with pytest.raises(ValueError, match='duplicate'):
        create_app(d.settings, d.auth)
    for path in ('', '/PP-OCRv4'):
        r = _get(d, path)
        assert r.status_code == 503 and not r.json()['error']['retryable']
        assert r.json()['error']['code'] == 'MODEL_CATALOG_INVALID'
    d.publish()
    d.settings.model_names_file.unlink()
    assert _get(d, '/PP-OCRv4').status_code == 503
    r = d.client.post('/maas/v1/chat/completions', headers=AUTH, json={'model': 'PP-OCRv4', 'messages': []})
    assert r.status_code == 503 and r.json()['error']['code'] == 'MODEL_CATALOG_INVALID'


def test_reject_ambiguous_credential_scope(discovery):
    d = discovery
    binding = json.dumps(d.rows[0]).replace('"models":', '"models": ["ocr.default"], "models":')
    d.settings.bindings_file.write_text('{"credentials": [' + binding + ']}')
    r = _get(d, '/' + LITE)
    assert r.status_code == 503 and r.json()['error']['code'] == 'BINDING_INVALID'
    assert not d.calls


def test_switch_only_takes_effect_after_restart_and_checks_visibility_first(discovery):
    d = discovery
    original = _get(d, '/PP-OCRv4').json()
    d.data[PP]['max_runtime_s'] = 17
    d.publish()
    # A running process must not combine a newly mounted catalog with its old snapshot.
    d.calls.clear()
    assert _get(d, '/PP-OCRv4').json()['error']['code'] == 'MODEL_CATALOG_INVALID'
    assert d.calls == [(b'/v1/models', None), (b'/token-auth', 'private/' + PP)]
    assert _get(d, '/' + LITE, {'Authorization': 'Bearer key-b'}).status_code == 404
    d.client.close()
    d.client = TestClient(create_app(d.settings, d.auth))
    updated = _get(d, '/PP-OCRv4').json()
    assert original['limits']['execution_timeout_seconds'] == 25
    assert updated['limits']['execution_timeout_seconds'] == 17
    assert updated['created'] == original['created']


def test_snapshot_is_mandatory_on_startup_and_not_read_per_request(discovery):
    d = discovery
    path = d.settings.catalog_file.with_name('model-capabilities.json')
    path.unlink()
    assert _get(d, '/' + LITE).json()['limits']['context_window_tokens'] == 33792
    with pytest.raises(ValueError, match='cannot read file'):
        create_app(d.settings, d.auth)
    d.publish()
    path.write_text('{}')
    with pytest.raises(ValueError, match='capability snapshot'):
        create_app(d.settings, d.auth)
