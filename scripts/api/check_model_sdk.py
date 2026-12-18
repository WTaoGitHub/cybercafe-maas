"""Offline models.retrieve() checks. Run from the repository root with Python and Node SDKs.

python -B scripts/api/check_model_sdk.py
Requires openai-python, httpx, and Node.js with the openai package. No keys or server needed.
"""
import json
from pathlib import Path
import subprocess

import httpx
from openai import NotFoundError, OpenAI


ROOT = Path(__file__).resolve().parents[2]
BASE = 'http://maas.invalid/maas/v1'


def fixtures():
    spec = json.loads((ROOT / 'docs/api/openapi.json').read_text())
    responses = spec['paths']['/maas/v1/models/{model_id}']['get']['responses']
    success = responses['200']['content']['application/json']['examples']
    models = {}
    for key, internal in (('qwen4', 'qwen4-35b-a3b-ud-q4-k-xl'), ('ppOCRv4', 'ocr.default')):
        body = success[key]['value']
        models[internal] = models[body['id']] = body
    return models, responses['404']['content']['application/json']['example']


def check_python(models, error):
    def respond(request):
        assert request.method == 'GET'
        name = request.url.path.rsplit('/', 1)[-1]
        assert str(request.url) == f'{BASE}/models/{name}'
        return httpx.Response(200, json=models[name]) if name in models else httpx.Response(404, json=error)

    for strict in (False, True):
        with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
            client = OpenAI(api_key='offline', base_url=BASE, max_retries=0, http_client=transport,
                            _strict_response_validation=strict)
            for name, body in models.items():
                detail = client.models.retrieve(name)
                assert detail.model_dump() == body
                assert detail.model_extra['endpoints'] == body['endpoints']
            try:
                client.models.retrieve('missing')
            except NotFoundError as exc:
                assert exc.status_code == 404 and exc.code == 'MODEL_NOT_FOUND'
            else:
                raise AssertionError('Expected NotFoundError')


def check_node(models, error):
    program = """
const assert = require('node:assert/strict');
const {OpenAI} = require('openai');
const {baseURL, models, error} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const client = new OpenAI({
  baseURL, apiKey: 'offline', maxRetries: 0,
  fetch: async (url, init) => {
    const name = String(url).split('/').pop();
    assert.equal(init.method, 'GET');
    assert.equal(String(url), baseURL + '/models/' + name);
    return Response.json(models[name] ?? error, {status: models[name] ? 200 : 404});
  }
});
(async () => {
  for (const [name, body] of Object.entries(models)) {
    assert.deepEqual(await client.models.retrieve(name), body);
  }
  await assert.rejects(client.models.retrieve('missing'),
    err => err.status === 404 && err.code === 'MODEL_NOT_FOUND');
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
    subprocess.run(['node', '-e', program], cwd=ROOT, check=True, text=True,
                   input=json.dumps({'baseURL': BASE, 'models': models, 'error': error}))


if __name__ == '__main__':
    examples, missing = fixtures()
    check_python(examples, missing)
    check_node(examples, missing)
    print('models.retrieve() passed for Python (default and strict) and Node.js, including internal IDs and 404.')
