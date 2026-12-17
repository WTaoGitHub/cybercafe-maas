import base64
import json
import math
import uuid
from ..core import case, check
from ..fixtures import blank_png, oversized_pixel_png


def lines(value, return_boxes=True):
    check(isinstance(value, dict) and isinstance(value.get('lines'), list), 'Missing lines array')
    for row in value['lines']:
        check(isinstance(row, dict) and isinstance(row.get('text'), str), 'Invalid line text')
        n = row.get('score')
        check(isinstance(n, (int, float)) and not isinstance(n, bool)
              and math.isfinite(n) and 0 <= n <= 1, 'Invalid score')
        check(('box' in row) == return_boxes, 'Unexpected OCR box presence')
        if return_boxes:
            box = row['box']
            check(isinstance(box, list) and len(box) == 4, 'Invalid polygon')
            for point in box:
                check(isinstance(point, list) and len(point) == 2
                      and all(isinstance(n, (int, float)) and not isinstance(n, bool)
                              and math.isfinite(n) for n in point), 'Invalid polygon point')
    return value['lines']


def ocr_lines(c, **inputs):
    task, _ = c.submit({'model': c.model, 'max_attempts': 1, **inputs}, ocr=True)
    row = c.wait(task['id'])
    check(row['status'] == 'SUCCEEDED', 'OCR task failed')
    result = row['result']
    check(isinstance(result, dict) and 'choices' not in result, 'Expected OCR result without Chat envelope')
    return lines(result, inputs.get('return_boxes', True))


@case('OCR-001', 'ocr', 'Bare base64 through real OCR', ('positive', 'gpu', 'smoke', 'async'), ('write', 'inference'))
def bare(c):
    rows = ocr_lines(c, **c.ocr_body(request_id=c.run_id))
    c.current['observations'] = {'line_count': len(rows)}


@case('OCR-002', 'ocr', 'Data URL with boxes omitted', ('positive', 'gpu', 'contract', 'async'), ('write', 'inference'))
def alias(c):
    ocr_lines(c, image_base64=data_url(c.image()), return_boxes=False, language='auto')


@case('OCR-003', 'ocr', 'Blank PNG yields successful empty lines', ('positive', 'gpu', 'fixture', 'async'), ('write', 'inference'))
def blank(c):
    check(ocr_lines(c, image_base64=base64.b64encode(blank_png()).decode()) == [],
          'Blank fixture should have no recognized lines')


@case('OCR-004', 'ocr', 'Real JPEG fixture accepted', ('positive', 'gpu', 'optional', 'async'),
      ('write', 'inference'), ('jpeg_file',))
def jpeg(c):
    ocr_lines(c, image_base64=base64.b64encode(c.image('jpeg_file')).decode())


@case('OCR-005', 'ocr', 'Public image URL downloaded and inferred', ('positive', 'gpu', 'external', 'optional', 'async'),
      ('write', 'inference'), ('public_image_url',))
def public_url(c):
    ocr_lines(c, image_url=c.config['public_image_url'])


@case('OCR-006', 'ocr', 'Configured bilingual expected text is recognized', ('accuracy', 'gpu', 'optional', 'async'),
      ('write', 'inference'), ('image_file', 'expected_text_contains'))
def accuracy(c):
    rows = ocr_lines(c, **c.ocr_body())
    text = '\n'.join(row['text'] for row in rows)
    check(all(piece in text for piece in c.config['expected_text_contains']),
          'Expected fixture text was not found (recognized text excluded from report)')


def expect_ocr_rejection(c, status, code, *, body=None, raw=None):
    # Even a negative case can enqueue a task if server-side validation regresses.
    idem = c.track('idempotency_key', 'e2e-' + uuid.uuid4().hex)
    if body is not None:
        body = {**body, 'max_attempts': 1}
    response = c.request('POST', '/maas/v1/ocr', body=body, raw=raw,
                         headers={'Idempotency-Key': idem})
    if response.status == 202:
        c.blocked = True
        ident = response.json()['id']
        c.pending_tasks.add(ident)
        c.track('task', ident)
    response.expect(status, code)


def negative(ident, title, patch, code, status=422):
    @case(ident, 'ocr_validation', title, ('negative', 'contract'), ('write',))
    def run(c):
        body = c.ocr_body()
        patch(body)
        expect_ocr_rejection(c, status, code, body=body)


negative('OCR-V001', 'Missing image source', lambda b: b.pop('image_base64'), 'INPUT_INVALID')
negative('OCR-V002', 'Two image sources rejected', lambda b: b.update(image_url='https://example.org/a.png'), 'INPUT_INVALID')
negative('OCR-V003', 'Malformed base64 rejected', lambda b: b.update(image_base64='invalid!'), 'IMAGE_BASE64')
negative('OCR-V004', 'Unsupported language hint rejected', lambda b: b.update(language='unsupported'), 'INPUT_INVALID')
negative('OCR-V005', 'Boolean must not be string', lambda b: b.update(return_boxes='false'), 'INPUT_INVALID')
negative('OCR-V006', 'Unknown request field rejected', lambda b: b.update(provider='openai'), 'INPUT_INVALID')
negative('OCR-V007', 'Request ID control character rejected', lambda b: b.update(request_id='bad\nvalue'), 'INPUT_INVALID')
negative('OCR-V008', 'Non-image bytes rejected', lambda b: b.update(image_base64=base64.b64encode(b'not an image').decode()), 'IMAGE_INVALID')
negative('OCR-V009', 'Data URL media mismatch rejected', lambda b: b.update(image_base64='data:image/jpeg;base64,'+base64.b64encode(blank_png()).decode()), 'IMAGE_FORMAT', 415)
negative('OCR-V010', 'PNG/JPEG-only data URL format', lambda b: b.update(image_base64='data:image/gif;base64,R0lGODlh'), 'IMAGE_FORMAT', 415)
negative('OCR-V011', 'Oversized pixel dimensions rejected without GPU', lambda b: b.update(image_base64=base64.b64encode(oversized_pixel_png()).decode()), 'IMAGE_PIXELS', 413)
negative('OCR-V012', 'Unknown logical model is not aliased', lambda b: b.update(model='e2e-absent-model'), 'MODEL_NOT_FOUND', 404)


@case('OCR-V013', 'ocr_validation', 'Private/loopback URLs, ports and credentials rejected',
      ('negative', 'ssrf', 'boundary'), ('write',))
def prohibited(c):
    for url in ('http://127.0.0.1/a.png', 'http://169.254.169.254/latest/meta-data/',
                'http://10.11.31.1/a.png', 'https://example.org:8443/a.png',
                'https://user:password@example.org/a.png'):
        expect_ocr_rejection(c, 422, 'IMAGE_URL_NOT_ALLOWED', body={'model': c.model, 'image_url': url})


@case('OCR-V014', 'ocr_validation', 'Malformed JSON safely rejected', ('negative', 'contract'), ('write',))
def bad_json(c):
    expect_ocr_rejection(c, 422, 'INPUT_INVALID', raw=b'{')


def data_url(raw):
    media = 'image/jpeg' if raw.startswith(b'\xff\xd8') else 'image/png'
    return 'data:' + media + ';base64,' + base64.b64encode(raw).decode()


def chat_body(c):
    return {'model': c.model, 'stream': False, 'messages': [{'role': 'user', 'content': [
        {'type': 'image_url', 'image_url': {'url': data_url(c.image())}}]}]}


def chat_lines(value):
    check(value['object'] == 'chat.completion', 'Missing Chat completion envelope')
    output = json.loads(value['choices'][0]['message']['content'])
    check(isinstance(output['text'], str), 'Invalid OCR text')
    return lines(output)


@case('CHAT-001', 'chat', 'Legacy Chat envelope and nested OCR JSON', ('positive', 'gpu', 'legacy'), ('inference',))
def chat(c):
    value = c.request('POST', '/gpustack/v1/chat/completions', body=chat_body(c), inference=True).expect(200).json()
    chat_lines(value)


@case('CHAT-002', 'chat', 'Streaming rejected for legacy OCR Chat', ('negative', 'legacy'), ('write',))
def stream(c):
    c.request('POST', '/gpustack/v1/chat/completions', body={'model': c.model, 'stream': True, 'messages': []}).expect(422, 'SYNC_INPUT')
