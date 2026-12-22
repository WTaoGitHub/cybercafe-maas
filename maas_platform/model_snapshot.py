"""Release-bound capabilities. No credential, availability or upstream model objects here."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

from . import __version__
from .model_detail import ModelCapabilities, build_capabilities
from .model_ids import Catalog, UNLISTED_MODELS, digest, read_object


# Hash the installed protocol files, not a hand-maintained model version number.
# This is evaluated only by the release tool and at API startup.
def platform_signature(settings):
    modules = ('adapters', 'api', 'chat_connector', 'consumer_ocr', 'document_ocr', 'document_render',
               'documents', 'limits', 'model_detail', 'ocr_connector', 'ovis_ocr',
               'responses_connector', 'schemas', 'service', 'sync_ingress', 'chat_stream', 'responses_stream',
               'task_image_url')
    files = {name: sha256(Path(__file__).with_name(name + '.py').read_bytes()).hexdigest()
             for name in modules}
    return {'version': __version__, 'protocol_sha256': digest(files),
            'config_sha256': digest({'max_input_bytes': settings.max_input_bytes})}


def _visible_keys(catalog):
    return {key for key, model in catalog.items() if model.get('upstream_model')} - UNLISTED_MODELS


def build_snapshot(catalog: Catalog, settings, deployments):
    """Generate only the public extensions. Bind the resulting file to the name record."""
    models = {}
    for key in sorted(_visible_keys(catalog)):
        evidence = deployments[key]
        context = evidence['context_window_tokens']
        caps = build_capabilities(key, catalog[key], context, settings)
        models[key] = {
            'id': catalog.public[key],
            'deployment_sha256': digest([evidence['fixed_sha256'], context]),
            'capabilities': caps.model_dump(mode='json', exclude_none=True),
        }
    snapshot = {'version': 1, 'platform': platform_signature(settings),
                'catalog_sha256': catalog.digest, 'models': models}
    catalog.capabilities_sha256 = digest(snapshot)
    return snapshot


@dataclass(frozen=True)
class ModelSnapshot:
    sha256: str
    models: dict[str, ModelCapabilities]


def load_snapshot(path, catalog: Catalog, settings):
    """Reject missing, modified and mixed releases before opening the API."""
    raw = read_object(path)
    if (raw.keys() != {'version', 'platform', 'catalog_sha256', 'models'}
            or digest(raw) != catalog.capabilities_sha256
            or type(raw['version']) is not int or raw['version'] != 1
            or raw['catalog_sha256'] != catalog.digest
            or raw['platform'] != platform_signature(settings)
            or not isinstance(raw['models'], dict) or raw['models'].keys() != _visible_keys(catalog)):
        raise ValueError('invalid capability snapshot or platform, settings or catalog mismatch')
    models = {}
    for key, row in raw['models'].items():
        if (not isinstance(row, dict) or row.keys() != {'id', 'deployment_sha256', 'capabilities'}
                or row['id'] != catalog.public[key] or not isinstance(row['deployment_sha256'], str)
                or not re.fullmatch('[0-9a-f]{64}', row['deployment_sha256'])):
            raise ValueError(f'{key}: invalid capability snapshot identity')
        try:
            caps = ModelCapabilities.model_validate(row['capabilities'], strict=True)
            if caps.model_dump(mode='json', exclude_none=True) != row['capabilities']:
                raise ValueError('unexpected field')
        except ValueError:
            raise ValueError(f'{key}: invalid published capabilities') from None
        models[key] = caps
    return ModelSnapshot(catalog.capabilities_sha256, models)
