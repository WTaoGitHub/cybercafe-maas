"""Record a verified deployment after the operator's model onboarding checks."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx

from maas_platform.config import private_text
from maas_platform.model_detail import context_window
from maas_platform.model_ids import digest, load_catalog, parse_object
from maas_platform.responses_connector import TEXT_MODEL, VISION_MODELS
from maas_platform.schemas import ModelList


def source_digest(name, model):
    # Reconfirm route/revision/adapter changes. MaaS execution budgets are
    # platform configuration and do not require a running GPU for publication.
    return digest([name, {k: v for k, v in model.items()
                          if k not in ('max_runtime_s', 'streaming', 'runtime_recovery', 'execution_guard')}])


def _check_context(parameters, observed):
    """A declared context can contradict, but cannot supply, GPUStack's verified value."""
    for index, item in enumerate(parameters):
        option, _, value = item.partition('=')
        if option in ('--max-context', '--max-model-len'):
            if not value and index + 1 < len(parameters):
                value = parameters[index + 1]
            if observed is not None and value.isdecimal() and int(value) != observed:
                raise ValueError('deployment context does not match GPUStack')


def verify_deployment(client, name, model, deployment, weights, quantization):
    """Read only the logical GPUStack route. Never persist its raw metadata."""
    route = model.get('upstream_model')
    if (not route or not isinstance(deployment, dict) or deployment.get('name') != route
            or deployment.get('access_policy') != 'authed' or 'backend_parameters' not in deployment):
        raise ValueError('expected an authenticated deployment matching the catalog route')
    if not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', weights) or not quantization.strip():
        raise ValueError('supply an immutable weights revision or SHA-256 and the quantization format')
    parameters = deployment['backend_parameters']
    if parameters is None:
        parameters = []
    if (not isinstance(parameters, list) or any(not isinstance(v, str) for v in parameters)
            or not isinstance(deployment.get('env') or {}, dict)):
        raise ValueError('invalid deployment parameters')
    response = client.get('/v1/models?with_meta=true')
    if response.status_code != 200:
        raise ValueError('deployment metadata unavailable')
    try:
        data = parse_object(response.text, 'GPUStack response', private=True)
        listing = ModelList.model_validate(data, strict=True)
    except ValueError:
        raise ValueError('invalid deployment metadata') from None
    routes = [entry.id for entry in listing.data]
    if len(set(routes)) != len(routes) or route not in routes:
        raise ValueError('deployment not visible or duplicate upstream route')
    if client.get('/token-auth', headers={'x-higress-llm-model': route}).status_code != 200:
        raise ValueError('deployment authorization failed')
    context = None
    if name == TEXT_MODEL or name in VISION_MODELS:
        context = context_window(data['data'][routes.index(route)].get('meta'))
        _check_context(parameters, context)
    # Placement, replica count, revision labels and route creation time are mutable.
    # Fingerprint raw engine options without publishing paths, environment or secrets.
    fixed = {'weights': weights, 'quantization': quantization,
             'parameters': parameters,
             'env': {k: v for k, v in (deployment.get('env') or {}).items()
                     if k not in ('GPUSTACK_MODEL_VRAM_CLAIM', 'GPUSTACK_MODEL_RUNTIME_UID',
                                  'GPUSTACK_MODEL_RUNTIME_GID')}}
    return {'source_sha256': source_digest(name, model), 'fixed_sha256': digest(fixed),
            'context_window_tokens': context, 'verified_at': int(datetime.now(timezone.utc).timestamp())}


def main():
    import yaml  # Same operator dependency as deploy/gpustack-models/apply.py.

    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('catalog', 'deployment', 'key-file', 'output'):
        parser.add_argument('--' + flag, type=Path, required=True)
    for flag in ('name', 'weights', 'quantization', 'url'):
        parser.add_argument('--' + flag, required=True)
    args = parser.parse_args()
    url = urlsplit(args.url)
    if (not url.hostname or url.username is not None or url.query or url.fragment or url.path not in ('', '/')
            or not (url.scheme == 'https' or (url.scheme == 'http' and url.hostname in ('127.0.0.1', '::1')))):
        parser.error('use a GPUStack HTTPS origin or a loopback HTTP tunnel')
    catalog = load_catalog(args.catalog)
    if args.name not in catalog:
        parser.error('use the exact catalog key')
    try:
        deployment = yaml.safe_load(args.deployment.read_text())['model']
    except (yaml.YAMLError, KeyError, TypeError):
        raise ValueError('invalid GPUStack deployment manifest') from None
    headers = {'Authorization': 'Bearer ' + private_text(args.key_file)}
    with httpx.Client(base_url=args.url, headers=headers, trust_env=False, follow_redirects=False, timeout=10) as client:
        evidence = verify_deployment(client, args.name, catalog[args.name], deployment, args.weights, args.quantization)
    with args.output.open('x', encoding='utf-8') as out:
        args.output.chmod(0o600)
        json.dump({args.name: evidence}, out, indent=2, allow_nan=False)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, TypeError, httpx.HTTPError):
        raise SystemExit('Cannot record deployment. Check the inputs, visibility and target authorization.') from None
