"""Allowlisted GPUStack credentials; no client-supplied identity headers or auth cache."""
from dataclasses import dataclass, field
import hashlib, hmac
import httpx
from .config import private_object, private_text
from .errors import ServiceError


@dataclass(frozen=True)
class Identity:
    credential_id: str
    project: str
    models: tuple
    key_digest: bytes = field(repr=False)


class AuthConnector:
    def __init__(self, settings, client=None):
        self.base = settings.gpustack_url
        self.client = client or httpx.Client(timeout=10, follow_redirects=False, trust_env=False)
        self.pepper = private_text(settings.pepper_file).encode()
        self.bindings_file = settings.bindings_file

    def bindings(self):
        # Reload on every validation: local disable/revoke takes effect without API restart.
        try:
            data = private_object(self.bindings_file)
            if not isinstance(data['credentials'], list):
                raise ValueError('Invalid credentials')
            rows = []
            for r in data['credentials']:
                if not isinstance(r, dict) or type(r.get('enabled', True)) is not bool:
                    raise ValueError('Invalid credential binding')
                if r.get('enabled', True):
                    rows.append(r)
            ids, fingerprints = set(), set()
            for row in rows:
                if (not isinstance(row['id'], str) or not row['id']
                        or not isinstance(row['project'], str) or not row['project']
                        or not isinstance(row['models'], list) or not row['models']
                        or any(not isinstance(m, str) or not m for m in row['models'])):
                    raise ValueError('Invalid credential binding')
                digest = self._fingerprint(self._read_key(row))
                if row['id'] in ids or digest in fingerprints:
                    raise ValueError('Ambiguous credential binding')
                ids.add(row['id']); fingerprints.add(digest)
            return rows
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            raise ServiceError('BINDING_INVALID', 'Credential registry unavailable or ambiguous', 503)

    @staticmethod
    def _read_key(row):
        try:
            return private_text(row['secret_file'])
        except (OSError, ValueError, KeyError, TypeError):
            raise ServiceError('BINDING_INVALID', 'Credential registry unavailable or ambiguous', 503) from None

    def _fingerprint(self, value):
        return hmac.new(self.pepper, value.encode(), hashlib.sha256).digest()

    def _request(self, path, key, model=None):
        headers = {'Authorization': 'Bearer ' + key}
        if model:
            headers['x-higress-llm-model'] = model
        try:
            # Build a fresh request instead of merging the shared client's cookie jar.
            # Credential A must never authenticate through an ambient session from B.
            response = self.client.send(httpx.Request('GET', self.base + path, headers=headers))
        except httpx.HTTPError:
            raise ServiceError('AUTH_UNAVAILABLE', 'Upstream authentication unavailable', 503, True)
        if response.status_code in (401, 403, 404):
            raise ServiceError('AUTH_DENIED', 'Credential or model access denied', 403)
        if response.status_code != 200:
            raise ServiceError('AUTH_UNAVAILABLE', 'Upstream authentication unavailable', 503, True)

        return response

    def authenticate(self, key):
        identity, _ = self.authenticate_with_model_response(key)
        return identity

    def authenticate_with_model_response(self, key):
        if not key or len(key) > 1024:
            raise ServiceError('UNAUTHENTICATED', 'Supply a registered inference key', 401)
        digest = self._fingerprint(key)
        for row in self.bindings():
            if hmac.compare_digest(digest, self._fingerprint(self._read_key(row))):
                response = self._request('/v1/models', key)
                return Identity(row['id'], row['project'], tuple(row['models']), digest), response
        raise ServiceError('UNAUTHENTICATED', 'Supply a registered inference key', 401)

    def key_for(self, identity, *, model_name=None):
        for row in self.bindings():
            if row['id'] == identity.credential_id and row['project'] == identity.project:
                key = self._read_key(row)
                if not hmac.compare_digest(identity.key_digest, self._fingerprint(key)):
                    break
                if model_name is not None and model_name not in row['models']:
                    raise ServiceError('MODEL_FORBIDDEN', 'Model not allowed for this credential', 403)
                return key
        raise ServiceError('AUTH_REVOKED', 'Credential binding revoked', 403)

    def authorize(self, identity, name, model):
        if name not in identity.models:
            raise ServiceError('MODEL_FORBIDDEN', 'Model not allowed for this credential', 403)
        key = self.key_for(identity, model_name=name)
        # A local mock capability is explicitly granted by the binding, not a GPUStack model.
        if model.get('upstream_model'):
            self._request('/token-auth', key, model['upstream_model'])

    def for_task(self, credential_id, project):
        for row in self.bindings():
            if row['id'] == credential_id and row['project'] == project:
                identity = self.authenticate(self._read_key(row))
                if identity.project == project:
                    return identity
        raise ServiceError('AUTH_REVOKED', 'Credential binding revoked', 403)
