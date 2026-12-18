from datetime import datetime, timezone
import pytest
from maas_platform.errors import ServiceError
from maas_platform.metering import (
    decode_usage_cursor,
    document_tokens_from_response,
    encode_usage_cursor,
    receipt,
    single_image_ocr,
    tokens_from_response,
    usage_filter_fingerprint,
)


@pytest.mark.parametrize('usage',[None,{}, {'prompt_tokens':1}, {'prompt_tokens':True,'completion_tokens':1}, {'prompt_tokens':-1,'completion_tokens':1}, {'prompt_tokens':1.2,'completion_tokens':2}, {'prompt_tokens':1,'completion_tokens':2,'total_tokens':4}])
def test_no_estimated_tokens(usage):
    tokens=tokens_from_response({'usage':usage})
    assert tokens['status']=='unavailable' and tokens['input_tokens'] is tokens['output_tokens'] is None


@pytest.mark.parametrize('a,b',[(0,0),(10,20)])
def test_actual_usage_and_stable_id(a,b):
    tokens=tokens_from_response({'usage':{'prompt_tokens':a,'completion_tokens':b,'total_tokens':a+b}})
    assert tokens['status']=='available' and tokens['input_tokens']==a and tokens['output_tokens']==b
    r=receipt('task','task_x','ocr.default','r1',tokens)
    assert r['id']=='usage_task_task_x' and r['successful_images']==1
    assert r['id']==receipt('task','task_x','ocr.default','r1')['id']


@pytest.mark.parametrize('inputs,outputs', [(3621, 185), (0, 2**63 - 1)])
def test_document_reads_only_the_task_token_pair(inputs, outputs):
    envelope = {'usage': {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 31,
                         'logical_prompt_tokens': 9,
                         'document_tokens': {'input_tokens': inputs, 'output_tokens': outputs}},
                'metadata': {'doc_split_batch_completion_tokens': [999]}}
    assert document_tokens_from_response(envelope) == {
        'status': 'available', 'input_tokens': inputs, 'output_tokens': outputs,
        'source': 'upstream_reported', 'reason': None,
    }


@pytest.mark.parametrize('usage,reason', [
    (None, 'UPSTREAM_USAGE_ABSENT'),
    ({'prompt_tokens': 10, 'completion_tokens': 20, 'logical_prompt_tokens': 9}, 'UPSTREAM_USAGE_ABSENT'),
    ([], 'UPSTREAM_USAGE_INVALID'),
    *[({'document_tokens': counts}, 'UPSTREAM_USAGE_INVALID') for counts in (
        None, [1, 2], {'input_tokens': 1}, {'output_tokens': 2},
        {'input_tokens': True, 'output_tokens': 2}, {'input_tokens': 1, 'output_tokens': -2},
        {'input_tokens': 1, 'output_tokens': 2.0}, {'input_tokens': '1', 'output_tokens': 2},
        {'input_tokens': 2**63, 'output_tokens': 2},
    )],
])
def test_document_missing_or_invalid_pair_is_unavailable(usage, reason):
    assert document_tokens_from_response({'usage': usage}) == {
        'status': 'unavailable', 'input_tokens': None, 'output_tokens': None,
        'source': None, 'reason': reason,
    }


def test_unverified_chat_is_not_a_successful_image():
    assert not single_image_ocr({'messages':[]},{'choices':[]})



@pytest.mark.parametrize('path', [
    '/maas/v1/usages/usage_task_task_x', '/maas/v1/tasks/task_x/usage', '/maas/v1/tasks/task_x',
])
@pytest.mark.parametrize('reported', [None, {'prompt_tokens': 0, 'completion_tokens': 22}])
def test_usage_type_api(path, reported, monkeypatch, tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    from fastapi.testclient import TestClient
    from maas_platform.api import create_app
    from maas_platform.config import Settings

    value = receipt('task', 'task_x', 'ocr.default', 'r1', tokens_from_response({'usage': reported}))
    auth = Mock()
    auth.authenticate.return_value = SimpleNamespace(project='project')
    catalog = tmp_path / 'catalog.json'
    catalog.write_text('{}')  # Historical receipts do not depend on an active model.
    app = create_app(Settings("unused", tmp_path, "http://localhost", tmp_path, catalog, tmp_path), auth)
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = {'id': 'task_x', 'receipt': value}
    monkeypatch.setattr(app.state.service.db, 'transaction', lambda: nullcontext(connection))
    detail = path == '/maas/v1/tasks/task_x'
    task = {
        'id': 'task_x', 'model': 'ocr.default', 'revision': 'r1', 'attempts': 1,
        'state': 'SUCCEEDED', 'error_code': None, 'result_artifact_id': 'art_x',
        'input_artifact_id': None, 'input_expires_at': None, 'input_deleted_at': None,
        'result_expires_at': None, 'result_deleted_at': None,
        **dict.fromkeys(('deadline', 'created_at', 'updated_at'), value['recorded_at']),
        'usage': value, 'execution_state': None,
    }
    connection.execute.return_value.fetchone.return_value.update(task)
    monkeypatch.setattr(app.state.service, 'artifact', lambda *_: (b'{"outputs":{"text":"OCR"}}', None))
    client = TestClient(app)
    resp = client.get(path)
    assert resp.status_code == 200
    original = resp.json()
    assert original == ({**original, 'usage': value} if detail else value)
    if not detail:
        assert resp.headers['cache-control'] == 'no-store'

    if detail:
        images = client.get(path, params={'usage_type': 'images'})
        assert images.status_code == 200 and images.json() == {**original, 'usage': {'successful_images': 1}}
        assert images.json()['status'] == 'SUCCEEDED'
        assert images.json()['result'] == {'text': 'OCR'}

        tokens = client.get(path, params={'usage_type': 'tokens'})
        if reported is None:
            assert tokens.status_code == 422
            assert tokens.json()['error']['code'] == 'USAGE_TYPE_UNSUPPORTED'
        else:
            assert tokens.status_code == 200
            assert tokens.json() == {**original, 'usage': {'input_tokens': 0, 'output_tokens': 22}}

        invalid = client.get(path, params={'usage_type': 'other'})
        assert invalid.status_code == 422
        assert invalid.json()['error']['code'] == 'INPUT_INVALID'

        connection.execute.return_value.fetchone.return_value.update(state='QUEUED', usage=None)
        pending = client.get(path, params={'usage_type': 'tokens'})
        assert pending.status_code == 200
        assert pending.json()['status'] == 'QUEUED' and pending.json()['usage'] is None
    else:
        for param in ('images', 'tokens', 'other'):
            rejected = client.get(path, params={'usage_type': param})
            assert rejected.status_code == 422
            assert rejected.json()['error']['code'] == 'INPUT_INVALID'
        assert client.get('/maas/v1/usage/usage_task_task_x').status_code == 404


def test_document_task_detail_default_returns_full_receipt(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    from fastapi.testclient import TestClient
    from maas_platform.api import create_app
    from maas_platform.config import Settings

    tokens = document_tokens_from_response({'usage': {'document_tokens': {'input_tokens': 120, 'output_tokens': 34}}})
    value = receipt('task', 'task_doc', 'document.unlimited-ocr-2', 'r1', tokens, pages=2)
    auth = Mock()
    auth.authenticate.return_value = SimpleNamespace(project='project')
    catalog = tmp_path / 'catalog.json'
    catalog.write_text('{}')  # Historical receipts do not depend on an active model.
    app = create_app(Settings("unused", tmp_path, "http://localhost", tmp_path, catalog, tmp_path), auth)
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = {
        'id': 'task_doc', 'model': 'document.unlimited-ocr-2', 'revision': 'r1', 'attempts': 1,
        'state': 'SUCCEEDED', 'error_code': None, 'result_artifact_id': 'art_doc',
        'input_artifact_id': None, 'input_expires_at': None, 'input_deleted_at': None,
        'result_expires_at': None, 'result_deleted_at': None,
        **dict.fromkeys(('deadline', 'created_at', 'updated_at'), value['recorded_at']),
        'usage': value, 'execution_state': None,
    }
    monkeypatch.setattr(app.state.service.db, 'transaction', lambda: nullcontext(connection))
    monkeypatch.setattr(app.state.service, 'artifact', lambda *_: (b'{"outputs":{"page_count":2,"pages":[]}}', None))
    client = TestClient(app)

    default_resp = client.get('/maas/v1/tasks/task_doc')
    assert default_resp.status_code == 200
    assert default_resp.json()['usage'] == value
    assert default_resp.json()['usage']['successful_pages'] == 2
    assert default_resp.json()['usage']['tokens']['input_tokens'] == 120
    assert default_resp.json()['usage']['tokens']['output_tokens'] == 34

    pages_resp = client.get('/maas/v1/tasks/task_doc', params={'usage_type': 'pages'})
    assert pages_resp.status_code == 200 and pages_resp.json()['usage'] == {'successful_pages': 2}

    tokens_resp = client.get('/maas/v1/tasks/task_doc', params={'usage_type': 'tokens'})
    assert tokens_resp.status_code == 200 and tokens_resp.json()['usage'] == {'input_tokens': 120, 'output_tokens': 34}

    images_resp = client.get('/maas/v1/tasks/task_doc', params={'usage_type': 'images'})
    assert images_resp.status_code == 422 and images_resp.json()['error']['code'] == 'USAGE_TYPE_UNSUPPORTED'


def test_usage_cursor_round_trip_and_validation():
    ts = datetime(2026, 12, 8, 7, 15, 30, 123456, tzinfo=timezone.utc)
    fp = usage_filter_fingerprint(ts, None, 'sync', 'ocr.default')
    cursor = encode_usage_cursor(ts, 'usage_sync_1', fp)
    assert decode_usage_cursor(cursor, fp) == (ts, 'usage_sync_1')

    wrong_fp = usage_filter_fingerprint(ts, None, 'task', 'ocr.default')
    for bad in ('', 'not-base64!!!', 'abc'):
        with pytest.raises(ServiceError) as exc:
            decode_usage_cursor(bad, fp)
        assert exc.value.code == 'INPUT_INVALID' and exc.value.status == 422
    with pytest.raises(ServiceError) as exc:
        decode_usage_cursor(cursor, wrong_fp)
    assert exc.value.code == 'INPUT_INVALID' and exc.value.status == 422
