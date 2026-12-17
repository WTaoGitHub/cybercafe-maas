from concurrent.futures import ThreadPoolExecutor
import fcntl
import io
import multiprocessing
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import pytest
from PIL import Image
from maas_platform.artifact_gc import PeriodicArtifactCleanup
from maas_platform.documents import (
    RENDER_MARKER, RENDER_SLOT, cleanup_render_directories, prepare_document, validate_pdf,
)
from maas_platform.errors import ServiceError

pdfium = pytest.importorskip('pypdfium2', reason='Install requirements-document.txt for PDF tests')


def pdf(pages=1, width=300, height=400, *, sizes=None, blank_pages=()):
    output = io.BytesIO()
    document = pdfium.PdfDocument.new()
    try:
        for number, (w, h) in enumerate(sizes or [(width, height)] * pages, 1):
            page = document.new_page(w, h)
            try:
                if number not in blank_pages:
                    # Make the page visibly nonblank for mocked OCR responses that return text.
                    ink = pdfium.PdfBitmap.from_pil(Image.new('RGB', (2, 2), 'black'))
                    image = pdfium.PdfImage.new(document)
                    image.set_bitmap(ink)
                    ink.close()
                    image.set_matrix(pdfium.PdfMatrix().scale(10, 10))
                    page.insert_obj(image)
                    page.gen_content()
            finally:
                page.close()
        document.save(output)
    finally:
        document.close()
    return output.getvalue()


def pixel_budget_pdf(dpi, *, over=False):
    dimensions = [(1654, 2339), (2339, 3308), (2339, 3308)]
    dimensions += [(1547, 793), (1548, 775)] if over else [(1547, 794), (1548, 774)]
    return pdf(sizes=[((w - .2) * 72 / dpi, (h - .2) * 72 / dpi) for w, h in dimensions])


def hold_render(directory, conn):
    tempfile.tempdir = str(directory)
    with prepare_document(pdf(), 'application/pdf') as (root, metadata):
        conn.send(root / metadata['pages'][0]['filename'])
        conn.poll(20)


def test_cleanup_after_executor_kill_preserves_active_and_unmanaged_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    legacy = tmp_path / 'maas-document-legacy'
    legacy.mkdir(mode=0o700)
    ctx = multiprocessing.get_context('spawn')
    parent, child = ctx.Pipe()
    other = ctx.Process(target=hold_render, args=(tmp_path, child))
    other.start()
    child.close()
    try:
        with prepare_document(pdf(), 'application/pdf') as (root, metadata):
            assert parent.poll(10)
            orphan = parent.recv()
            assert orphan.is_relative_to(tmp_path) and orphan.parent != root
            other.kill()
            other.join(5)
            assert not other.is_alive() and orphan.is_file()
            # Every executor must scan its own temp volume, even without shared GC leadership.
            service = SimpleNamespace(store=SimpleNamespace(root=tmp_path),
                                      settings=SimpleNamespace(cleanup_interval_seconds=5))
            with (tmp_path / '.gc-coordinator.lock').open('a+b') as leader:
                fcntl.flock(leader, fcntl.LOCK_EX)
                assert not PeriodicArtifactCleanup(service).tick()
            assert not orphan.parent.exists() and legacy.exists()
            page = root / metadata['pages'][0]['filename']
            assert page.read_bytes().startswith(b'\x89PNG')
    finally:
        if other.is_alive():
            other.kill()
        other.join(5)
        parent.close()
    assert not root.exists()


def test_cleanup_skips_symlinks_and_nonprivate_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    target = tmp_path / 'not-a-render'
    target.mkdir(mode=0o700)
    (target / RENDER_MARKER).touch()
    link = tmp_path / 'maas-document-link'
    link.symlink_to(target, target_is_directory=True)
    indirect = tmp_path / 'maas-document-indirect'
    indirect.mkdir(mode=0o700)
    (indirect / RENDER_MARKER).symlink_to(target / RENDER_MARKER)
    shared = tmp_path / 'maas-document-shared'
    shared.mkdir()
    shared.chmod(0o750)
    (shared / RENDER_MARKER).touch()
    cleanup_render_directories()
    assert link.is_symlink() and (target / RENDER_MARKER).is_file()
    assert (indirect / RENDER_MARKER).is_symlink() and (shared / RENDER_MARKER).exists()


def test_pdf_render_and_private_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    data = pdf(2, blank_pages=(1,))
    validate_pdf(data)
    with prepare_document(data, 'application/pdf') as (root, metadata):
        assert metadata['page_count'] == 2
        assert [p['number'] for p in metadata['pages']] == [1, 2]
        assert [p['_rendered_blank'] for p in metadata['pages']] == [True, False]
        page = metadata['pages'][0]
        assert (page['width'], page['height']) == (625, 834)
        assert page['source_unit'] == 'pdf_point'
        assert root.stat().st_mode & 0o077 == 0
        with Image.open(root / page['filename']) as image:
            assert image.size == (625, 834) and image.mode == 'RGB'
        with (root / page['filename']).open('rb') as png:
            assert png.read(26)[24:26] == bytes((8, 2))  # PNG bit depth and RGB color type.
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('data,code', [
    (b'not a PDF', 'PDF_INVALID'), (b'%PDF-1.7\ninvalid', 'PDF_INVALID'),
    (pdf(11), 'PDF_PAGE_LIMIT'),
])
def test_invalid_and_oversized_pdf(data, code):
    with pytest.raises(ServiceError) as error:
        validate_pdf(data)
    assert error.value.code == code


def test_password_protected_pdf_rejected():
    # Synthetic blank AES-256 PDF; password is only a fixture, never accepted by the API.
    data = (Path(__file__).parent / 'fixtures/document-encrypted.pdf').read_bytes()
    with pytest.raises(ServiceError) as error:
        validate_pdf(data)
    assert error.value.code == 'PDF_ENCRYPTED'


@pytest.mark.parametrize('data,dpi', [(pdf(width=10000, height=10000), 150),
                                    (pdf(10, 600, 600), 200)])
def test_pixels_checked_before_render(data, dpi):
    with pytest.raises(ServiceError) as error:
        with prepare_document(data, 'application/pdf', dpi):
            pytest.fail('oversized PDF rendered')
    assert error.value.code == 'DOCUMENT_PIXELS'


@pytest.mark.parametrize('dpi', [150, 200])
def test_exact_pixel_budget_at_both_dpi(dpi):
    with prepare_document(pixel_budget_pdf(dpi), 'application/pdf', dpi) as (_, metadata):
        assert sum(page['width'] * page['height'] for page in metadata['pages']) == 21_770_000
    with pytest.raises(ServiceError) as error:
        with prepare_document(pixel_budget_pdf(dpi, over=True), 'application/pdf', dpi):
            pytest.fail('one extra pixel rendered')
    assert error.value.code == 'DOCUMENT_PIXELS' and error.value.status == 413


def test_cancellation_kills_preprocess_and_cleans_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    checked = False
    def cancelled():
        nonlocal checked
        if checked:
            raise ServiceError('INTERRUPTED', 'cancelled')
        checked = True
    with pytest.raises(ServiceError) as error:
        with prepare_document(pdf(10), 'application/pdf', check=cancelled):
            pytest.fail('cancelled work completed')
    assert error.value.code == 'INTERRUPTED'
    assert not list(tmp_path.iterdir())


def test_task_waits_for_busy_document_slot_and_upload_still_fails_fast():
    data = pdf()
    waiting = Event()

    def render():
        with prepare_document(data, 'application/pdf', check=waiting.set) as (_, metadata):
            return metadata['page_count']

    with ThreadPoolExecutor(max_workers=1) as executor:
        with RENDER_SLOT:
            future = executor.submit(render)
            assert waiting.wait(2)
            assert not future.done()
            with pytest.raises(ServiceError) as error:
                validate_pdf(data)
            assert error.value.code == 'DOCUMENT_PREPROCESS_CAPACITY'
        assert future.result(timeout=5) == 1


def test_image_orientation_and_media_validation():
    image = Image.new('RGB', (80, 40), 'white')
    exif = Image.Exif();exif[274] = 6
    output = io.BytesIO();image.save(output, format='JPEG', exif=exif)
    with prepare_document(output.getvalue(), 'image/jpeg') as (root, metadata):
        page = metadata['pages'][0]
        assert (page['width'], page['height']) == (40, 80)
        assert page['source_exif_orientation'] == 6
        assert page['orientation_normalized'] is True
    with pytest.raises(ServiceError) as error:
        with prepare_document(output.getvalue(), 'image/png'):
            pytest.fail('mislabeled image accepted')
    assert error.value.code == 'IMAGE_FORMAT'
