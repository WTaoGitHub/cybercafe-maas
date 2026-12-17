"""Private temporary rendering with cancellation and a wall-clock budget."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from .errors import ServiceError

MAX_PDF_BYTES = 90 * 1024**2
PDF_HEADER = b'%PDF-'
MAX_DOCUMENT_IMAGE_BYTES = 10 * 1024**2
MAX_DIRECT_DOCUMENT_BYTES = 10 * 1024**2
DOCUMENT_MEDIA_TYPES = ('application/pdf', 'image/png', 'image/jpeg')
DEFAULT_PDF_DPI = 150
PDF_DPI = (150, 200)
RENDER_SLOT = threading.BoundedSemaphore(1)
RENDER_PREFIX = 'maas-document-'
RENDER_MARKER = '.maas-document-render-v1'


def cleanup_render_directories():
    for root in Path(tempfile.gettempdir()).glob(RENDER_PREFIX + '*'):
        try:
            if not stat.S_ISDIR(root.lstat().st_mode):
                continue
            fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                info = os.fstat(fd)
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    continue
                marker = os.stat(RENDER_MARKER, dir_fd=fd, follow_symlinks=False)
                if (stat.S_ISREG(marker.st_mode) and marker.st_uid == info.st_uid
                        and os.path.samefile(root, fd)):
                    shutil.rmtree(root)
            finally:
                os.close(fd)
        except (BlockingIOError, FileNotFoundError):
            continue
        except OSError:
            logging.getLogger(__name__).warning('document_cleanup_failed')


@contextmanager
def _render_directory():
    with ExitStack() as locks, tempfile.TemporaryDirectory(prefix=RENDER_PREFIX) as directory:
        root = Path(directory)
        fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
        locks.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        # Publish only after locking. Older renderers have no ownership marker.
        (root / RENDER_MARKER).touch(mode=0o600, exist_ok=False)
        yield root, fd


@contextmanager
def _process(data, media, dpi, check, mode):
    while not RENDER_SLOT.acquire(timeout=0 if mode == 'inspect' else .1):
        if mode == 'inspect':
            raise ServiceError('DOCUMENT_PREPROCESS_CAPACITY', 'Document preprocessing is busy', 429, True)
        check()
    try:
        check()
        with _render_directory() as (root, fd):
            if isinstance(data, Path):
                source = data
            else:
                source = root / 'input'
                source.write_bytes(data)
            # Keep the directory locked while a child outlives a killed executor.
            process = subprocess.Popen([sys.executable, '-m', 'maas_platform.document_render',
                str(os.getpid()), mode, str(source), str(root), media, str(dpi)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                pass_fds=(fd,))
            deadline = time.monotonic() + (5 if mode == 'inspect' else 30)
            try:
                while process.poll() is None:
                    check()
                    if time.monotonic() >= deadline:
                        raise ServiceError('DOCUMENT_RESOURCE_LIMIT', 'Document preprocessing exceeded its budget', 413)
                    time.sleep(.05)
                check()
                metadata_path = root / 'metadata.json'
                limit = 20 * 1024**2 if mode == 'parse' else 65536
                if process.returncode != 0 or not metadata_path.exists() or metadata_path.stat().st_size > limit:
                    raise ServiceError('DOCUMENT_RESOURCE_LIMIT', 'Document preprocessing exceeded its budget', 413)
                metadata = json.loads(metadata_path.read_text())
                if 'error' in metadata:
                    code = metadata['error']
                    status = 413 if code in ('PDF_PAGE_LIMIT', 'DOCUMENT_PIXELS', 'DOCUMENT_RENDER_SIZE', 'DOCUMENT_RESOURCE_LIMIT') else 422
                    raise ServiceError(code, 'Document does not match the approved format or processing limits', status)
                yield root, metadata
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
    finally:
        RENDER_SLOT.release()


@contextmanager
def prepare_document(data, media, dpi=DEFAULT_PDF_DPI, check=lambda: None, *, inspect_only=False):
    if media not in DOCUMENT_MEDIA_TYPES:
        raise ServiceError('MEDIA_TYPE', 'Document OCR requires PDF, PNG or JPEG', 415)
    limit = MAX_PDF_BYTES if media == 'application/pdf' else MAX_DOCUMENT_IMAGE_BYTES
    size = data.stat().st_size if isinstance(data, Path) else len(data)
    if not 1 <= size <= limit:
        raise ServiceError('INPUT_SIZE', f'Document must be between 1 and {limit:,} bytes', 413)
    with _process(data, media, dpi, check, 'inspect' if inspect_only else 'render') as result:
        yield result


def parse_document(data, check):
    with _process(data, 'application/json', 150, check, 'parse') as (_, metadata):
        return metadata


def validate_pdf(data):
    with prepare_document(data, 'application/pdf', inspect_only=True):
        pass


def validate_pdf_dpi(dpi):
    if dpi not in PDF_DPI:
        raise ServiceError('INPUT_INVALID', 'PDF dpi must be 150 or 200', 422)


def validate_document_input(data, dpi, declared=None):
    if data.startswith(PDF_HEADER) or declared == 'application/pdf':
        if declared not in (None, 'application/pdf'):
            raise ServiceError('DOCUMENT_FORMAT', 'Data URL media type does not match the PDF', 415)
        validate_pdf_dpi(dpi)
        validate_pdf(data)
        return 'application/pdf'
    from .consumer_ocr import validate_image
    return validate_image(data, declared)
