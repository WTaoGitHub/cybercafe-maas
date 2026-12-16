import asyncio
import httpx
import pytest
from pydantic import ValidationError
from maas_platform.ocr_connector import OCRAdapter
from maas_platform.errors import ServiceError
from maas_platform.image_fetch import PublicImageFetcher
from maas_platform.task_image_url import fetch_image,lock_key


@pytest.mark.parametrize('image',[{'image_url':'https://example.org/a','image_base64':'x'}, {'image_url':'https://example.org/a','artifact_id':'x'}, {'image_url':'x','extra':1}, {'image_url':''}, {'image_url':'x'*4097}])
def test_three_sources_mutually_exclusive(image):
    with pytest.raises(ValidationError):OCRAdapter().validate({'image':image},{})


def test_url_schema_and_lock_key_namespace():
    assert OCRAdapter().validate({'image':{'image_url':'https://example.org/a'}},{})[2] is None
    assert lock_key('idem','ab','c')!=lock_key('idem','a','bc')
    assert lock_key('idem','a','b')!=lock_key('project','a','b')
    assert -(2**63)<=lock_key('global','0')<2**63


@pytest.mark.parametrize('data,length,pdf_limit', [
    (b'\x89PNG\r\n\x1a\nmore', None, 20),
    (b'\xff\xd8\xff', '12', 20),
    (b'%PDF-1234', None, None),
    (b'%PDF-', '21', 20),
])
def test_download_rejects_oversize_by_content_not_filename_or_mime(data, length, pdf_limit):
    def reply(request):
        headers = {'Content-Type': 'application/pdf'}
        if length:
            headers['Content-Length'] = length
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(data))

    fetcher = PublicImageFetcher(lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply), **kw))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(fetcher.fetch('https://example.org/a.pdf', 8, pdf_limit=pdf_limit))
    assert (exc.value.code, exc.value.status) == ('INPUT_SIZE', 413)


@pytest.mark.parametrize('options', [{}, {'pdf_limit': 90 * 1024**2}])
def test_absolute_download_deadline(monkeypatch, options):
    from maas_platform.task_image_url import DOWNLOAD_SECONDS
    assert DOWNLOAD_SECONDS == 10
    monkeypatch.setattr('maas_platform.task_image_url.DOWNLOAD_SECONDS',.01)
    async def slow(*args, **kwargs):await asyncio.sleep(1)
    monkeypatch.setattr('maas_platform.task_image_url.PublicImageFetcher.fetch',slow)
    with pytest.raises(ServiceError) as exc:asyncio.run(fetch_image('https://example.org/a',100,**options))
    assert (exc.value.code,exc.value.status)==('IMAGE_FETCH_TIMEOUT',408)
