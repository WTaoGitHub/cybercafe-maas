from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import ANY, Mock
import httpx
import pytest
from PIL import Image
from pydantic import ValidationError
from maas_platform.document_ocr import (
    DOCUMENT_TOKEN_RUNTIME_DIGEST, DocumentOCRAdapter, GUARDED_RUNTIME_DIGEST, RUNTIME_DIGEST,
)
from maas_platform.document_output import parse_document_output
from maas_platform.errors import ServiceError

pytest.importorskip('pypdfium2', reason='Install requirements-document.txt for document tests')


def model():
    return json.loads(Path('deploy/maas/catalog.document.example.json').read_text())['document.unlimited-ocr-2']


def page():
    return {'number': 1, 'width': 100, 'height': 100, 'source_width': 100,
            'source_height': 100, 'source_unit': 'pixel', 'orientation_normalized': True}


def result(text, count=1, **envelope):
    return {'envelope': {'choices': [{'finish_reason': 'stop', 'message': {'content': text}}], **envelope},
            'pages': [{**page(), 'number': i + 1} for i in range(count)],
            'provenance': {}, 'parameters': {'dpi': 150}}


def test_layout_pages_cross_table_and_disabled_image_files():
    text = ('<PAGE><BLOCK>cross_table[0,0,1000,500]<FORK><table><tr><th>Code</th></tr><tr><td>A</td></tr></table>'
            '<BLOCK>image[100,500,600,800]<FORK>'
            '<PAGE><BLOCK>append_table[0,0,1000,500]<FORK><table><tr><th>Code</th></tr><tr><td>B</td></tr></table>')
    output = parse_document_output(result(text, 2))
    assert output['page_count'] == 2 and output['raw_output'] == text
    assert '<td>A</td>' in output['markdown'] and '<td>B</td>' in output['markdown']
    assert output['markdown'].count('<th>Code</th>') == 1
    assert 'page1_' not in output['markdown'] and output['image_extraction'] is False
    assert output['pages'][0]['blocks'][0]['bbox'] == [0, 0, 1000, 500]
    assert all('confidence' not in b for p in output['pages'] for b in p['blocks'])


@pytest.mark.parametrize('value', [result('missing page'), result('<PAGE>x', 2),
    result('<PAGE><BLOCK>text[0,0,1001,500]<FORK>x'),
    result('<PAGE>x' * 4, 4),
    result('<PAGE>', metadata={'doc_split_batches': -1}),
    result('<PAGE>', metadata={'doc_split_batches': True}),
    result('<PAGE>' * 4, 4, metadata={'doc_split_complete': True, 'doc_split_batches': 1}),
    result('<PAGE>' * 4, 4, metadata={'doc_split_complete': True, 'doc_split_batches': 2,
                                     'doc_split_planned_batches': 3}),
    result('<PAGE>' * 4, 4, metadata={'doc_split_complete': True, 'doc_split_batches': 2,
                                     'doc_split_unstarted_batches': [1]}),
    result('<PAGE>' * 4, 4, metadata={'doc_split_complete': True, 'doc_split_batches': 2,
                                     'doc_split_incomplete_batches': [1]}),
    result('<PAGE>x' * 4, 4, metadata={'doc_split_complete': False})])
def test_reject_missing_pages_bad_coordinates_and_incomplete_windows(value):
    with pytest.raises(ServiceError) as error:
        parse_document_output(value)
    assert error.value.code == 'OUTPUT_INVALID'


def test_complete_windows_and_blank_pages():
    output = parse_document_output(result('<PAGE>' * 4, 4,
        metadata={'doc_split_complete': True, 'doc_split_batches': 2}))
    assert output['page_count'] == 4 and output['window_count'] == 2
    assert all(p['blocks'] == [] for p in output['pages'])


@pytest.mark.parametrize('fragments,expected,head', [
    (('合并表', '续表', '<BLOCK>', '独立表', ''), ('', '合并表', '续表', '独立表', ''), '<PAGE><PAGE>合并表'),
    (('', '合并表', '<BLOCK>', '续表', '独立表'), ('', '', '合并表', '续表', '独立表'), '<PAGE><PAGE><PAGE>合并表'),
    (('', '', '合并表', '<BLOCK>image[1,1,2,2]<FORK>', ''), ('', '', '合并表', '', ''), None),
    (('', '合并表', '续表', '独立表', ''), ('', '合并表', '续表', '独立表', ''), '<PAGE><PAGE><PAGE>合并表'),
])
def test_restore_rendered_blank_slots_within_each_window(fragments, expected, head):
    text = ''.join('<PAGE>' + fragment for fragment in fragments)
    metadata = {'doc_split_complete': True, 'doc_split_batches': 2}
    if head:
        metadata.update({'doc_split_implementation': 'contiguous-pages-v3',
                         'doc_split_batch_marker_counts': [4, 2], 'doc_split_batch_page_counts': [3, 2],
                         'doc_split_batch_heads': [head, ''], 'doc_split_reused_batches': [1]})
    value = result(text, 5, metadata=metadata)
    for page, content in zip(value['pages'], expected):
        page['_rendered_blank'] = not content
    output = parse_document_output(value)
    assert [p['number'] for p in output['pages']] == [1, 2, 3, 4, 5]
    assert [p['markdown'] for p in output['pages']] == list(expected)
    assert [bool(p['blocks']) for p in output['pages']] == list(map(bool, expected))
    assert output['raw_output'] == text and '_rendered_blank' not in output['pages'][0]
    assert output['markdown'].index('合并表') == 0


def test_reject_misaligned_content_without_evidence_of_a_native_trim():
    value = result('<PAGE>疑似幻觉<PAGE>合并表<PAGE>', 3)
    value['pages'][0]['_rendered_blank'] = True
    with pytest.raises(ServiceError, match='incomplete or has invalid layout'):
        parse_document_output(value)


@pytest.mark.parametrize('tail', ['<BLOCK>', '需要保留的文字'])
def test_recover_trimmed_blank_in_reused_window_without_discarding_text(tail):
    value = result('<PAGE>甲<PAGE>乙<PAGE>丙<PAGE>丁<PAGE>戊<PAGE>' + tail, 6, metadata={
        'doc_split_implementation': 'contiguous-pages-v3', 'doc_split_complete': True, 'doc_split_batches': 2,
        'doc_split_batch_heads': ['<PAGE>甲', '<PAGE>丁'], 'doc_split_reused_batches': [1],
        'doc_split_batch_marker_counts': [3, 3], 'doc_split_batch_page_counts': [3, 3],
    })
    value['pages'][3]['_rendered_blank'] = True
    if tail == '<BLOCK>':
        output = parse_document_output(value)
        assert [p['markdown'] for p in output['pages']] == ['甲', '乙', '丙', '', '丁', '戊']
    else:
        with pytest.raises(ServiceError, match='incomplete or has invalid layout'):
            parse_document_output(value)


def test_reject_blank_alignment_that_would_move_content_between_windows():
    value = result('<PAGE>合并表<PAGE>续表<PAGE><PAGE>独立表<PAGE>', 5,
                   metadata={'doc_split_complete': True, 'doc_split_batches': 2})
    for index in (0, 1):
        value['pages'][index]['_rendered_blank'] = True
    with pytest.raises(ServiceError, match='incomplete or has invalid layout'):
        parse_document_output(value)


def context(data):
    service = SimpleNamespace(settings=SimpleNamespace(gpustack_url='http://gateway.test', max_output_bytes=20 * 1024**2),
        auth=SimpleNamespace(key_for=lambda _: 'fixture-key'), begin_backend=Mock(return_value=None), complete_backend=Mock())
    task = {'parameters': {'dpi': 150}, 'deadline': datetime.now(timezone.utc) + timedelta(seconds=60)}
    return SimpleNamespace(task=task, service=service, model=model(), identity=None, deadline=time.monotonic() + 30,
        check=lambda: None, read_input=lambda: (data, 'image/png'))


def png():
    output = io.BytesIO();Image.new('RGB', (100, 100), 'white').save(output, format='PNG')
    return output.getvalue()


def test_real_preprocess_single_send_and_page_count(monkeypatch):
    factory, calls = httpx.AsyncClient, []
    def reply(request):
        body = json.loads(request.content);calls.append(body)
        assert body['stream'] is False and body['custom_logit_processor'] == 'maas.unlimited-ocr-2.ngram.v1'
        assert len(body['messages'][0]['content']) == 2
        envelope = result('<PAGE><BLOCK>text[0,0,1000,500]<FORK>hello',
                          usage={'prompt_tokens': 14, 'completion_tokens': 5})['envelope']
        return httpx.Response(200, json=envelope)
    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient',
        lambda **kw: factory(transport=httpx.MockTransport(reply), **kw))
    ctx = context(png())
    output = DocumentOCRAdapter().execute(ctx)
    assert len(calls) == 1 and output['pages'][0]['markdown'] == 'hello'
    assert ctx.metering_pages == 1
    assert ctx.metering_tokens == {'status': 'unavailable', 'input_tokens': None, 'output_tokens': None,
                                  'source': None, 'reason': 'UPSTREAM_USAGE_ABSENT'}
    ctx.service.begin_backend.assert_called_once_with(ctx.task, validate_route=ANY)
    ctx.service.complete_backend.assert_called_once_with(ctx.task)


def test_ambiguous_failure_not_replayed_or_completed(monkeypatch):
    factory, calls = httpx.AsyncClient, []
    def reply(request):
        calls.append(request)
        return httpx.Response(503)
    monkeypatch.setattr('maas_platform.ocr_connector.httpx.AsyncClient',
        lambda **kw: factory(transport=httpx.MockTransport(reply), **kw))
    ctx = context(png())
    with pytest.raises(ServiceError) as error:
        DocumentOCRAdapter().execute(ctx)
    assert error.value.code == 'UNKNOWN_BACKEND_ACTIVITY' and len(calls) == 1
    ctx.service.complete_backend.assert_not_called()


def test_untrusted_options_and_catalog_drift_rejected():
    adapter = DocumentOCRAdapter()
    with pytest.raises(ValidationError):
        adapter.validate({'document': {'artifact_id': 'art_x'}}, {'custom_logit_processor': 'external'})
    with pytest.raises(ValueError):
        adapter.validate_model({**model(), 'runtime_image_digest': 'different'})
    adapter.validate_model(model())


def test_native_catalog_accepts_the_pinned_document_token_runtime():
    adapter = DocumentOCRAdapter()
    adapter.validate_model(model())
    adapter.validate_model({**model(), 'runtime_image_digest': RUNTIME_DIGEST})
    with pytest.raises(ValueError):
        adapter.validate_model({**model(), 'execution_guard': True})


@pytest.mark.parametrize('digest', [GUARDED_RUNTIME_DIGEST,
                                    'sha256:a7c8520bb771fdf75248cb75ebf57fe072558960dbdf9b0a25573c6017cb156f'])
def test_guarded_catalog_accepts_guarded_image_and_legacy_mount(digest):
    adapter = DocumentOCRAdapter()
    derived = {**model(), 'runtime_image_digest': digest}
    with pytest.raises(ValueError):
        adapter.validate_model(derived)
    adapter.validate_model({**derived, 'execution_guard': True})
    adapter.validate_model({**model(), 'runtime_image_digest': RUNTIME_DIGEST, 'execution_guard': True})


def test_document_capabilities_advertise_pages_and_tokens(tmp_path):
    from fastapi.testclient import TestClient
    from maas_platform.api import create_app
    from maas_platform.config import Settings

    catalog = tmp_path / 'catalog.json'
    catalog.write_text(json.dumps({'document.unlimited-ocr-2': model()}))
    auth = Mock()
    auth.authenticate.return_value = SimpleNamespace(project='p', models={'document.unlimited-ocr-2'})
    auth.authorize.return_value = None
    app = create_app(Settings('unused', tmp_path, 'http://localhost', tmp_path, catalog, tmp_path), auth)

    response = TestClient(app).get('/maas/v1/models/document.unlimited-ocr-2/capabilities')
    assert response.status_code == 200
    body = response.json()
    assert body['usage_types'] == ['pages', 'tokens']
    assert body['output_schema_version'] == 'unlimited-ocr-2.document.v1'
    assert body['input_limits']['max_pdf_pages'] == 10
