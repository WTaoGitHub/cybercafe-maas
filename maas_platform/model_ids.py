"""One namespace for logical catalog keys, public IDs and accepted spellings."""
import hashlib
import json
from pathlib import Path
import re

MODEL_ID_PATTERN = r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}'

# Keep declarations ordered until we have checked duplicates. The third column
# explicitly permits an old logical key as input when it differs from the ID.
_DECLARATIONS = (
    ('ocr.default', 'PP-OCRv4', True),
    ('document.unlimited-ocr-2', 'Unlimited-OCR-2', True),
    ('ocr.ovisocr3', 'OvisOCR3', True),
    ('qwen3.5-9b-fp8', 'qwen3.5-9b-fp8', False),
    ('qwen4-35b-a3b-ud-q4-k-xl', 'qwen4-35b-a3b-ud-q4-k-xl', False),
    ('qwen4-35b-a3b-nvfp4-5070', 'qwen4-35b-a3b-nvfp4-5070', False),
    ('qwen4-35b-a3b-ud-iq4-xs', 'qwen4-35b-a3b-ud-iq4-xs', False),
)
# Discovery only. Explicit calls still require normal authorization.
UNLISTED_MODELS = frozenset({'qwen4-35b-a3b-ud-iq4-xs'})


def valid_model_id(name):
    return isinstance(name, str) and re.fullmatch(MODEL_ID_PATTERN, name) is not None


def digest(data):
    encoded = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def parse_object(text, source, *, private=False):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                # A nested field in a credential file could itself be sensitive.
                label = f' {key!r}' if not private and valid_model_id(key) else ''
                raise ValueError(f'{source}: duplicate JSON key{label}')
            result[key] = value
        return result

    def invalid(_):
        raise ValueError(f'{source}: non-finite JSON number')

    try:
        data = json.loads(text, object_pairs_hook=unique, parse_constant=invalid)
    except json.JSONDecodeError as exc:
        raise ValueError(f'{source}:{exc.lineno}:{exc.colno}: malformed JSON') from None
    except RecursionError:
        raise ValueError(f'{source}: JSON nesting limit exceeded') from None
    if not isinstance(data, dict):
        raise ValueError(f'{source}: expected a JSON object')
    return data


def read_object(path: Path, *, private=False):
    try:
        return parse_object(path.read_text(encoding='utf-8'), path, private=private)
    except OSError:
        raise ValueError(f'{path}: cannot read file') from None


# Load once per process, together with the release. Never change an ID mid-stream.
EXTERNAL_MODEL_IDS = read_object(Path(__file__).with_name('model_id_mappings.json'))


def external_model_id(name: str) -> str:
    """Only explicitly mapped models change their response and receipt spelling."""
    return EXTERNAL_MODEL_IDS.get(name, name)


def external_record(row):
    """Project a task or receipt for the wire without editing the stored object."""
    if row is None or 'model' not in row:
        return row
    return {**row, 'model': external_model_id(row['model'])}


def merge_catalogs(paths):
    data, sources = {}, {}
    for path in paths:
        for key, model in read_object(path).items():
            if key in data:
                raise ValueError(f'duplicate model key {key!r} in {sources[key]} and {path}')
            data[key] = model
            sources[key] = path
    return data, sources


class Catalog(dict):
    """Indexes are attributes so they never enter stored model fingerprints."""

    def __init__(self, data, names):
        super().__init__(data)
        self.digest = digest(data)
        self.capabilities_sha256: str | None = None
        self.names = names
        self.public, self.exact, self.historical = {}, {}, {}
        for name, claim in names.items():
            owner, role = claim['owner'], claim['role']
            if claim['status'] == 'active':
                if role != 'key':
                    self.exact[name] = owner
                if role in ('key+id', 'id'):
                    self.public[owner] = name
            elif claim['status'] == 'retired' and role != 'key' and not (
                    role == 'alias' and (owner in data or owner in EXTERNAL_MODEL_IDS)):
                # A replaced public spelling stays reserved, but can no longer
                # select receipts, even while the mapped model is offline.
                self.historical[name] = owner

    def record(self):
        body = {'version': 1, 'catalog_sha256': self.digest, 'names': self.names}
        if self.capabilities_sha256 is not None:
            if not _is_digest(self.capabilities_sha256):
                raise ValueError('invalid model capabilities digest')
            body.update(version=2, capabilities_sha256=self.capabilities_sha256)
        return {**body, 'sha256': digest(body)}


def _register(occupied, name, owner, role, status, source):
    if not valid_model_id(name) or not valid_model_id(owner):
        raise ValueError(f'{source}: invalid model name {name!r} or owner {owner!r}')
    folded = name.lower()
    if folded in occupied:
        other, previous, origin = occupied[folded]
        if name != other or owner != previous['owner'] or role != previous['role']:
            raise ValueError(f"model name conflict: {other!r} ({previous['owner']}, {previous['role']}, {origin}) "
                             f"and {name!r} ({owner}, {role}, {source})")
        if previous['status'] == 'active' or status == 'reserved':
            return
    occupied[folded] = (name, {'owner': owner, 'role': role, 'status': status}, source)


def _validated_names(names, source):
    """Validate an earlier release independently of today's static declarations."""
    if not isinstance(names, dict):
        raise ValueError(f'{source}: invalid name records')
    occupied, ids = {}, {}
    for spelling, claim in names.items():
        if (not isinstance(claim, dict) or claim.keys() != {'owner', 'role', 'status'}
                or claim['role'] not in ('key', 'key+alias', 'key+id', 'id', 'alias')
                or claim['status'] not in ('active', 'reserved', 'retired')
                or (claim['owner'] == spelling) != claim['role'].startswith('key')):
            raise ValueError(f'{source}: invalid name record for {spelling!r}')
        _register(occupied, spelling, claim['owner'], claim['role'], claim['status'], source)
        if claim['role'] in ('key+id', 'id'):
            if claim['owner'] in ids:
                raise ValueError(f"{source}: multiple public IDs for {claim['owner']}")
            ids[claim['owner']] = claim['status']
    for name, claim in names.items():
        owner = names.get(claim['owner'])
        if owner is None or owner['owner'] != claim['owner']:
            raise ValueError(f'{source}: missing owner for {name!r}')
        if ids.get(claim['owner']) != owner['status'] or (claim['status'] == 'active' and owner['status'] != 'active'):
            raise ValueError(f'{source}: missing or inconsistent public ID for {name!r}')
    return names


def _is_digest(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def verify_record(record, source, data=None):
    """Accept old name history and snapshot-bound releases without mixing their fields."""
    version = record.get('version') if isinstance(record, dict) else None
    fields = {'version', 'names', 'catalog_sha256', 'sha256'}
    if version == 2:
        fields.add('capabilities_sha256')
    if (type(version) is not int or version not in (1, 2) or record.keys() != fields
            or not _is_digest(record['catalog_sha256'])
            or (version == 2 and not _is_digest(record['capabilities_sha256']))
            or record['sha256'] != digest({k: v for k, v in record.items() if k != 'sha256'})
            or (data is not None and record['catalog_sha256'] != digest(data))):
        raise ValueError(f'{source}: invalid model name record version or digest')
    names = _validated_names(record['names'], source)
    # Historical releases can predate today's declarations. Validate their
    # active owners against their own catalog before carrying them forward.
    if data is not None and {c['owner'] for c in names.values() if c['status'] == 'active'} != data.keys():
        raise ValueError(f'{source}: inconsistent active model owners')
    return names


def build_catalog(data, *, sources=None, history=(), declarations=_DECLARATIONS, aliases=(), mappings=None):
    """Build occupied, callable and historical indexes from the entire candidate."""
    occupied, declared = {}, {}
    for i, (key, public, allow_key) in enumerate(declarations):
        if not valid_model_id(key) or not valid_model_id(public) or type(allow_key) is not bool:
            raise ValueError(f'model_ids.py declaration {i}: invalid model name or compatibility flag')
        if key in declared:
            raise ValueError(f'duplicate public ID declaration for {key}: {declared[key][2]} and model_ids.py:{i}')
        declared[key] = (public, allow_key, f'model_ids.py declaration {i}')
    for key, model in data.items():
        source = (sources or {}).get(key, 'catalog')
        if not valid_model_id(key) or not isinstance(model, dict):
            raise ValueError(f'{source}: invalid model key or entry {key!r}')
        declared.setdefault(key, (key, False, source))
    for key, (public, allow_key, source) in declared.items():
        status = 'active' if key in data else 'reserved'
        if key == public:
            _register(occupied, key, key, 'key+id', status, source)
        else:
            _register(occupied, key, key, 'key+alias' if allow_key else 'key', status, source)
            _register(occupied, public, key, 'id', status, source)
    # Keep the original key+id claim for compatibility with v1/v2 history.
    # The additional spelling uses the existing reservation format, but only
    # one external ID per key can be configured. A removed spelling is retired.
    if mappings is None:
        mappings = EXTERNAL_MODEL_IDS if declarations is _DECLARATIONS else {}
    for key, name in mappings.items():
        if key not in declared or not valid_model_id(name):
            raise ValueError(f'invalid external model ID mapping for {key!r}')
        if name.lower() in occupied:
            raise ValueError(f'model name conflict: external ID {name!r} for {key!r} already reserved')
        _register(occupied, name, key, 'alias', 'active' if key in data else 'reserved', 'model_id_mappings.json')
    for i, (name, key) in enumerate(aliases):
        source = f'model_ids.py alias {i}'
        if not valid_model_id(key) or key not in declared:
            raise ValueError(f'{source}: unknown alias owner {key!r} for {name!r}')
        if valid_model_id(name) and name.lower() in occupied:
            previous, claim, origin = occupied[name.lower()]
            raise ValueError(f"duplicate alias {name!r} ({key}, {source}) conflicts with "
                             f"{previous!r} ({claim['owner']}, {origin})")
        _register(occupied, name, key, 'alias', 'active' if key in data else 'reserved', source)
    static = set(occupied)
    for source, names in history:
        for name, old in _validated_names(names, source).items():
            # Unused declarations remain reserved. Retiring an active key is
            # sticky until its owner is explicitly restored at publication.
            status = 'reserved' if old['status'] == 'reserved' and name.lower() in static else 'retired'
            _register(occupied, name, old['owner'], old['role'], status, source)
    ids = {}
    for name, claim, source in occupied.values():
        if claim['role'] in ('key+id', 'id'):
            owner = claim['owner']
            if owner in ids:
                raise ValueError(f'duplicate public IDs for {owner}: {ids[owner]} and {name} ({source})')
            ids[owner] = (name, str(source))
    catalog = Catalog(data, {name: claim for name, claim, _ in occupied.values()})
    for key, name in mappings.items():
        if key in data:
            catalog.public[key] = name
    return catalog


def load_catalog(path: Path, names_file: Path | None = None) -> Catalog:
    data, sources = merge_catalogs([Path(path)])
    if names_file is None:
        return build_catalog(data, sources=sources)
    record = read_object(Path(names_file))
    names = verify_record(record, names_file, data)
    # Only retired entries may come from history. Recompute all other claims.
    catalog = build_catalog(data, sources=sources, history=[(names_file, names)])
    catalog.capabilities_sha256 = record.get('capabilities_sha256')
    if catalog.record() != record:
        raise ValueError(f'{names_file}: inconsistent model name reservations')
    return catalog


# Derive compatibility maps only after checking the raw declarations for collisions.
_static = build_catalog({key: {} for key, _, _ in _DECLARATIONS})
PUBLIC_MODEL_IDS = {key: public for key, public in _static.public.items() if key != public}
CATALOG_MODEL_IDS = {name: key for name, key in _static.exact.items() if name != key}


def catalog_model_id(name: str) -> str:
    return CATALOG_MODEL_IDS.get(name, name)


def input_model_id(name: str) -> str | None:
    """Preserve dynamic catalog IDs while rejecting a purely internal static key."""
    if _static.names.get(name, {}).get('role') == 'key':
        return None
    return catalog_model_id(name)
