from ..core import case, check


MODEL_LIST = '/maas/v1/models'
PUBLIC_IDS = {
    'ocr.default': 'PP-OCRv4',
    'document.unlimited-ocr-2': 'Unlimited-OCR-2',
    'ocr.ovisocr3': 'OvisOCR3',
}


@case('AUTH-001', 'auth', 'Missing Bearer is rejected', ('smoke', 'negative', 'auth'))
def missing(c):
    c.request('GET', MODEL_LIST, identity=None).expect(401, 'UNAUTHENTICATED')


@case('AUTH-002', 'auth', 'Unregistered key is rejected', ('smoke', 'negative', 'auth'))
def invalid(c):
    c.request('GET', MODEL_LIST, identity='invalid').expect(401, 'UNAUTHENTICATED')


@case('AUTH-003', 'auth', 'Registered customer key and model authorization', ('smoke', 'positive', 'auth'))
def valid(c):
    listing = c.request('GET', MODEL_LIST).expect(200).json()
    check(PUBLIC_IDS.get(c.model, c.model) in {row['id'] for row in listing['data']}, 'Expected model is not visible')


@case('AUTH-004', 'auth', 'Identity headers cannot bypass authentication', ('negative', 'auth', 'isolation'))
def spoof(c):
    c.request('GET', MODEL_LIST, identity=None,
              headers={'X-Project': 'pilot-ocr', 'X-User-ID': 'admin'}).expect(401, 'UNAUTHENTICATED')


@case('AUTH-005', 'auth', 'Restricted credential cannot access OCR', ('negative', 'auth', 'optional'),
      requires=('restricted_key_file',))
def restricted(c):
    listing = c.request('GET', MODEL_LIST, identity='restricted').expect(200).json()
    check(PUBLIC_IDS.get(c.model, c.model) not in {row['id'] for row in listing['data']}, 'Restricted model is visible')


@case('CAP-001', 'models', 'OpenAI-compatible model list contract', ('smoke', 'contract'))
def schema(c):
    response = c.request('GET', MODEL_LIST).expect(200)
    listing = response.json()
    check(listing.get('object') == 'list' and isinstance(listing.get('data'), list), 'Invalid model list envelope')
    rows = listing['data']
    check(all(row.get('object') == 'model' and isinstance(row.get('id'), str)
              and type(row.get('created')) is int and isinstance(row.get('owned_by'), str)
              for row in rows), 'Invalid model record')
    ids = [row['id'] for row in rows]
    check(ids == sorted(set(ids)) and response.headers.get('cache-control') == 'no-store',
          'Unexpected model order, duplicate IDs or cache policy')


@case('CAP-002', 'models', 'Removed capabilities route returns 404', ('negative', 'contract'))
def removed(c):
    c.request('GET', MODEL_LIST + '/' + c.model + '/capabilities').expect(404)


@case('EDGE-001', 'edge', 'API health and OpenAPI are not customer routes', ('smoke', 'boundary'))
def internal(c):
    for path in ('/healthz', '/docs', '/openapi.json', '/v1/models'):
        c.request('GET', path).expect(404)


@case('EDGE-002', 'edge', 'Unsupported generation and batch routes are closed', ('boundary', 'negative'))
def unsupported(c):
    for path in ('/images/generations', '/v1/images/generations', '/maas/v1/batches'):
        c.request('GET', path).expect(404)


@case('EDGE-003', 'edge', 'Query parameters rejected at business ingress', ('boundary', 'negative'))
def query(c):
    c.request('GET', MODEL_LIST + '?unexpected=1').expect(400)


@case('EDGE-004', 'edge', 'Generated request ID and safe JSON error envelope', ('smoke', 'contract'))
def error_contract(c):
    r = c.request('GET', '/maas/v1/tasks/task_e2e_absent').expect(404, 'NOT_FOUND')
    error = r.json()['error']
    check(isinstance(error['message'], str) and isinstance(error['retryable'], bool), 'Invalid error fields')
    check(error['request_id'] == r.headers.get('x-request-id')
          and error['request_id'].startswith('req_'), 'Missing or inconsistent server request ID')


@case('EDGE-005', 'edge', 'Client request ID is not trusted as server ID', ('contract', 'negative'))
def client_id(c):
    r = c.request('GET', MODEL_LIST,
                  headers={'X-Request-ID': 'e2e-client-controlled'}).expect(200)
    check(r.headers.get('x-request-id', '').startswith('req_'), 'Missing generated request ID')
    check(r.headers['x-request-id'] != 'e2e-client-controlled', 'Client controlled server request ID')


@case('EDGE-006', 'edge', 'Unsupported method denied by ingress', ('boundary', 'negative'), ('write',))
def method(c):
    c.request('DELETE', '/maas/v1/tasks/task_e2e_absent').expect(403)
