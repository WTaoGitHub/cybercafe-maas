"""PDF upload and URL boundaries. Run pytest with MAAS_TEST_DATABASE_URL set to a disposable *_test DB."""
import asyncio
import base64
import hashlib
import os
import time

from httpx import ASGITransport, AsyncByteStream, AsyncClient, ByteStream, MockTransport, Response
import pytest
from maas_platform.image_fetch import PublicImageFetcher

from test_document_ocr import png
from test_document_tasks_integration import setup
from test_documents import pdf
from test_integration import env, headers


def padded_pdf(pdf_bytes, size):
    # Insert whitespace before xref and move startxref; the original objects stay in place.
    marker = b'startxref\r\n'
    prefix, footer = pdf_bytes.rsplit(marker, 1)
    offset, eol, eof = footer.partition(b'\r\n')
    start = int(offset)
    padding = size - len(pdf_bytes) - (len(str(size)) - len(offset))
    new_offset = start + padding
    yield prefix[:start]
    chunk = b' ' * (256 * 1024)
    while padding:
        count = min(padding, len(chunk))
        yield chunk[:count]
        padding -= count
    yield prefix[start:] + marker + str(new_offset).encode() + eol + eof


def mock_document_download(monkeypatch, stream):
    def reply(request):
        assert 'application/pdf' in request.headers['accept']
        return Response(200, stream=stream)

    fetcher = PublicImageFetcher(lambda **kw: AsyncClient(transport=MockTransport(reply), **kw))
    monkeypatch.setattr('maas_platform.task_image_url.PublicImageFetcher', lambda: fetcher)


@pytest.mark.parametrize('extra,status', [(0, 202), (1, 413)])
def test_document_url_pdf_boundary_before_acceptance(env, monkeypatch, extra, status):
    client, service, _, calls = setup(env, monkeypatch)
    size = 94_371_840 + extra

    class PDFStream(AsyncByteStream):
        async def __aiter__(self):
            chunks = padded_pdf(pdf(), size)
            first = next(chunks)
            yield first[:2]
            yield first[2:]
            for chunk in chunks:
                yield chunk

    mock_document_download(monkeypatch, PDFStream())
    response = client.post('/maas/v1/tasks', headers=headers(idem='pdf-url-limit'), json={
        'model': 'Unlimited-OCR-2', 'input': {'document': {'document_url': 'https://example.org/file'}},
    })
    assert response.status_code == status, response.json()
    with service.db.transaction() as connection:
        rows = connection.execute('SELECT size, media_type FROM artifacts').fetchall()
        assert connection.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == (0 if extra else 1)
    if extra:
        assert response.json()['error']['code'] == 'INPUT_SIZE'
        assert not rows
    else:
        assert rows == [{'size': size, 'media_type': 'application/pdf'}]
    assert not calls


def test_document_url_deadline_during_continuous_download(env, monkeypatch):
    """Exercise the real 10 s total timeout even when every individual read is fast."""
    client, service, _, calls = setup(env, monkeypatch)
    received = 0

    class SlowPDF(AsyncByteStream):
        async def __aiter__(self):
            nonlocal received
            for chunk in padded_pdf(pdf(), 94_371_840):
                if received:
                    await asyncio.sleep(0.4)
                received += len(chunk)
                yield chunk

    mock_document_download(monkeypatch, SlowPDF())
    start = time.monotonic()
    response = client.post('/maas/v1/tasks', headers=headers(idem='pdf-url-deadline'), json={
        'model': 'Unlimited-OCR-2', 'input': {'document': {'document_url': 'https://example.org/slow.pdf'}},
    })
    elapsed = time.monotonic() - start
    assert response.status_code == 408 and response.json()['error']['code'] == 'IMAGE_FETCH_TIMEOUT'
    assert 9.9 <= elapsed < 13 and 0 < received < 94_371_840
    with service.db.transaction() as connection:
        assert not connection.execute('SELECT id FROM tasks').fetchall()
        assert not connection.execute('SELECT id FROM artifacts').fetchall()
    assert not calls and not list(service.store.root.glob('*art_*'))


def test_document_image_url_and_base64_pdf_keep_ten_mib_limit(env, monkeypatch):
    client, service, _, calls = setup(env, monkeypatch)
    size = 10 * 1024**2 + 1
    mock_document_download(monkeypatch, ByteStream(png().ljust(size, b' ')))
    for field, value in [
        ('document_url', 'https://example.org/image.pdf'),
        ('document_base64', base64.b64encode(b''.join(padded_pdf(pdf(), size))).decode()),
    ]:
        response = client.post('/maas/v1/tasks', headers=headers(idem=field), json={
            'model': 'Unlimited-OCR-2', 'input': {'document': {field: value}},
        })
        assert response.status_code == 413 and response.json()['error']['code'] == 'INPUT_SIZE'
    with service.db.transaction() as connection:
        assert not connection.execute('SELECT id FROM tasks').fetchall()
        assert not connection.execute('SELECT id FROM artifacts').fetchall()
    assert not calls


def streamed_upload(app, chunks):
    async def post():
        async def body():
            for chunk in chunks:
                yield chunk

        async with AsyncClient(transport=ASGITransport(app), base_url='http://test') as client:
            return await client.post('/maas/v1/artifacts', headers={**headers(), 'Content-Type': 'application/pdf'},
                                     content=body())

    return asyncio.run(post())


@pytest.mark.parametrize('extra,status', [(0, 201), (1, 413)])
def test_actual_pdf_byte_boundary_with_chunked_body(env, monkeypatch, extra, status):
    client, service, _, calls = setup(env, monkeypatch)
    source, size = pdf(10), 94_371_840 + extra
    response = streamed_upload(client.app, padded_pdf(source, size))
    assert response.status_code == status, response.json()
    with service.db.transaction() as connection:
        rows = connection.execute('SELECT id, size, sha256 FROM artifacts').fetchall()
    if extra:
        assert response.json()['error']['code'] == 'INPUT_SIZE'
        assert '94,371,840' in response.json()['error']['message']
        assert not rows
    else:
        record = response.json()
        digest = hashlib.sha256()
        for chunk in padded_pdf(source, size):
            digest.update(chunk)
        assert rows == [record]
        assert record['sha256'] == digest.hexdigest()
        assert service.store.path(record['id']).stat().st_size == record['size'] == size
    assert not calls
    assert not list(service.store.root.glob('.art_*'))


def test_pdf_upload_disconnect_page_limit_and_quota_leave_no_artifacts(env, monkeypatch):
    client, service, settings, calls = setup(env, monkeypatch)

    async def drop_body(scope, receive, send):
        seen = False

        async def interrupted():
            nonlocal seen
            if seen:
                assert list(service.store.root.glob('.art_*'))
                return {'type': 'http.disconnect'}
            seen = True
            return await receive()

        await client.app(scope, interrupted, send)

    response = streamed_upload(drop_body, [b'%PDF-1.7\n', b'the remainder is never sent'])
    assert response.status_code == 400 and response.json()['error']['code'] == 'UPLOAD_INTERRUPTED'
    response = streamed_upload(client.app, [pdf(11)])
    assert response.status_code == 413 and response.json()['error']['code'] == 'PDF_PAGE_LIMIT'
    settings.max_project_storage_bytes = 1
    response = streamed_upload(client.app, [pdf(10)])
    assert response.status_code == 429 and response.json()['error']['code'] == 'STORAGE_QUOTA'
    with service.db.transaction() as connection:
        assert connection.execute('SELECT count(*) n FROM artifacts').fetchone()['n'] == 0
    assert not calls
    assert not list(service.store.root.glob('*art_*'))


def test_gc_preserves_active_staged_pdf(env):
    _, service, settings, *_ = env
    old = time.time() - settings.orphan_grace_seconds - 1
    with service.store.stage() as (path, file):
        file.write(b'upload is still active')
        file.flush()
        os.utime(path, (old, old))
        assert service.cleanup_orphans() == 0
        assert path.exists()
    assert not path.exists()
