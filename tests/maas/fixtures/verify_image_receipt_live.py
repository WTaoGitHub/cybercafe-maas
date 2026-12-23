"""Check one successful image task using only the public read endpoints.

Pass an authenticated httpx.Client rooted above /maas/v1 and a synthetic task
ID before the result file expires. For example, call verify(client, task_id)
both before and after stopping the model. Verify sample text separately.
"""
import re


def verify(client, task_id):
    def get(path, status=200):
        response = client.get('/maas/v1/' + path)
        if response.status_code != status:
            raise AssertionError(f'Expected HTTP {status}, received {response.status_code}')
        return response.json()

    if not re.fullmatch(r'task_[a-z0-9_]+', task_id):
        raise ValueError('Expected a MaaS task ID')
    path = 'tasks/' + task_id
    task = get(path)
    model = task['model']
    if task['status'] != 'SUCCEEDED' or model not in ('ocr.default', 'ocr.ovisocr3'):
        raise AssertionError('Expected a successful PP-OCRv4 or OvisOCR3 task')

    receipt = get(path + '/usage')
    if (receipt['source_type'] != 'task' or receipt['source_id'] != task_id
            or receipt['status'] != 'final' or receipt['model'] != model
            or receipt['successful_images'] != 1):
        raise AssertionError('Wrong receipt identity, state or image count')
    result = get('artifacts/' + task['result_artifact_id'])
    if result['outputs'] != task['result'] or task['result'] is None:
        raise AssertionError('Downloaded output differs from task detail or is missing')
    if not (receipt == task['usage'] == result['metering'] == get('usages/' + receipt['id'])):
        raise AssertionError('Inconsistent full receipts')
    if get(path + '?usage_type=images')['usage'] != {'successful_images': 1}:
        raise AssertionError('Wrong image projection')

    tokens = receipt['tokens']
    if model == 'ocr.default':
        error = get(path + '?usage_type=tokens', 422)
        if tokens['status'] != 'unavailable' or error['error']['code'] != 'USAGE_TYPE_UNSUPPORTED':
            raise AssertionError('PP-OCRv4 must not report invented token counts')
    else:
        counts = {key: tokens[key] for key in ('input_tokens', 'output_tokens')}
        if (tokens['status'] != 'available' or tokens['source'] != 'upstream_reported'
                or get(path + '?usage_type=tokens')['usage'] != counts):
            raise AssertionError('OvisOCR3 token projection differs from the upstream receipt')
    return model, tokens['status']
