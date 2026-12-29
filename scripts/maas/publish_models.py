"""Offline model catalog preflight and serialized publication. See MODEL-ONBOARDING.md."""
import argparse
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

from maas_platform.adapters import adapter_for
from maas_platform.capacity import Policy, bind_capacity_catalog
from maas_platform.config import Settings, private_object
from maas_platform.model_ids import (
    build_catalog, digest, load_catalog, merge_catalogs, read_object, valid_model_id, verify_record,
)
from maas_platform.model_snapshot import build_snapshot, load_snapshot
from scripts.maas.accept_model import source_digest

ACTIONS = ('add', 'replace', 'upgrade', 'retire', 'restore')


def release_path(root, revision):
    if not re.fullmatch('[a-f0-9]{64}', revision):
        raise ValueError('invalid release ID')
    path = root / revision
    if path.is_symlink():
        raise ValueError('release directory must not be a symlink')
    return path


def read_release(directory):
    manifest = read_object(directory / 'release.json')
    if digest(manifest) != directory.name:
        raise ValueError(f'{directory}: invalid release digest')
    data = read_object(directory / 'catalog.json')
    record = read_object(directory / 'model-names.json')
    if manifest.get('record') != record:
        raise ValueError(f'{directory}: inconsistent release and name record')
    names = verify_record(record, directory, data)
    snapshot = read_object(directory / 'model-capabilities.json')
    if record.get('capabilities_sha256') != digest(snapshot) or not isinstance(manifest.get('deployments'), dict):
        raise ValueError(f'{directory}: invalid deployment record or capability digest')
    return data, names, manifest['deployments'], snapshot


def current_release(root):
    if (root / 'current').is_symlink():
        revision = os.readlink(root / 'current')
        data, names, deployments, _ = read_release(release_path(root, revision))
        return revision, data, names, deployments
    if (root / 'current').exists() or any(re.fullmatch('[a-f0-9]{64}', f.name) for f in root.iterdir()):
        raise ValueError('missing or invalid current release pointer')
    return 'initial', {}, {}, {}


def retired_names(path):
    """Manually audited pre-registry models, including their original aliases."""
    declarations, aliases = [], []
    for key, row in read_object(path).items():
        if (not isinstance(row, dict) or not row.keys() <= {'id', 'aliases', 'accept_key'}
                or not isinstance(row.get('aliases', []), list)):
            raise ValueError(f'{path}: invalid retired model {key!r}')
        declarations.append((key, row.get('id', key), row.get('accept_key', False)))
        aliases.extend((name, key) for name in row.get('aliases', []))
    models = {key: {} for key, _, _ in declarations}
    return build_catalog(models, declarations=declarations, aliases=aliases).names


def historical_claims(args, deployments):
    for path in args.history:
        manifest = read_object(path)
        if 'record' in manifest:
            if (digest(manifest) != path.parent.name
                    or not isinstance(manifest.get('deployments', {}), dict)):
                raise ValueError(f'{path}: invalid historical release digest')
            for name, entry in manifest.get('deployments', {}).items():
                merge_evidence(deployments, name, entry, historical=True)
            manifest = manifest['record']
        elif manifest.get('version') == 2:
            raise ValueError('import release.json to preserve the verified deployment identities')
        if not isinstance(manifest, dict):
            raise ValueError(f'{path}: invalid historical name record')
        yield path, verify_record(manifest, path)
    for path in args.retired:
        yield path, retired_names(path)


def validate_links(args, catalog):
    checked = {'bindings': [], 'capacity_policy': None, 'require_recovery': args.require_recovery}
    for path in args.bindings:
        registry = private_object(path)
        checked['bindings'].append(digest(registry))
        rows = registry.get('credentials')
        if not isinstance(rows, list):
            raise ValueError(f'{path}: invalid credential list')
        for i, row in enumerate(rows):
            if not isinstance(row, dict) or not isinstance(row.get('models'), list):
                raise ValueError(f'{path}: invalid models at credential {i}')
            for key in row['models']:
                if not valid_model_id(key) or key not in catalog:
                    label = key if valid_model_id(key) else '<invalid>'
                    raise ValueError(f'{path}: credential {i} references unknown logical key {label}')
    policy = None
    if args.capacity_policy:
        path = args.capacity_policy
        raw = private_object(path)
        checked['capacity_policy'] = digest(raw)
        try:
            policy = Policy.model_validate(raw)
        except ValueError:
            raise ValueError(f'{path}: invalid capacity policy') from None
        keys = {key for pool in policy.pools.values() for key in pool.routes}
        required = {k for k, model in catalog.items() if model.get('upstream_model')}
        if keys != required:
            delta = sorted(k if valid_model_id(k) else '<invalid>' for k in keys ^ required)
            raise ValueError(f'{path}: capacity model coverage mismatch: {delta}')
    # Reuse application validation, including protocol support. Recovery defaults
    # may mutate the effective model, so never write them into the source catalog.
    settings = Settings('', args.root, '', args.root, args.root, args.root,
                        max_input_bytes=args.max_input_bytes, capacity_policy_file=args.capacity_policy,
                        require_model_recovery=args.require_recovery)
    try:
        validated = settings.validate_catalog(deepcopy(catalog), native=bool(policy and policy.uses_ready_replicas))
        for model in validated.values():
            if 'upstream_model' in model and not adapter_for(model['driver']).requires_upstream:
                raise ValueError('local adapter cannot expose a network route')
        if policy:
            bind_capacity_catalog(policy, validated)
    except (ValueError, TypeError, KeyError, OverflowError, OSError):
        raise ValueError('failed model, protocol or capacity validation; check the candidate with Settings.catalog()') from None
    return checked, settings


def active_names(names):
    by_owner = {}
    for name, claim in names.items():
        if claim['status'] == 'active':
            by_owner.setdefault(claim['owner'], {})[name] = claim['role']
    return by_owner


def changes(previous, previous_names, catalog, history):
    known = {claim['owner'] for _, names in history for claim in names.values() if claim['status'] != 'reserved'}
    before, after = active_names(previous_names), active_names(catalog.names)
    added = catalog.keys() - previous.keys()
    return {
        'add': sorted(added - known),
        'restore': sorted(added & known),
        'upgrade': sorted(k for k in previous.keys() & catalog.keys()
                          if digest(previous[k]) != digest(catalog[k]) or before.get(k) != after[k]),
        'retire': sorted(previous.keys() - catalog.keys()),
    }


def validate_evidence(key, entry):
    fields = {'source_sha256', 'fixed_sha256', 'context_window_tokens', 'verified_at'}
    if (not valid_model_id(key) or not isinstance(entry, dict) or entry.keys() != fields
            or any(not isinstance(entry[k], str) or not re.fullmatch('[a-f0-9]{64}', entry[k])
                   for k in ('source_sha256', 'fixed_sha256'))
            or type(entry['verified_at']) is not int or entry['verified_at'] <= 0):
        raise ValueError('invalid deployment evidence')
    context = entry['context_window_tokens']
    if context is not None and (type(context) is not int or context <= 0):
        raise ValueError(f'{key}: invalid verified context')


def merge_evidence(deployments, key, entry, *, historical=False, replace=False):
    validate_evidence(key, entry)
    context = entry['context_window_tokens']
    old = deployments.get(key)
    if old:
        previous = old['context_window_tokens']
        if replace:
            if previous is not None and (context is None or context < previous):
                raise ValueError(f'{key}: replacement cannot reduce or discard verified context')
        elif (old['fixed_sha256'] != entry['fixed_sha256']
                or (previous is not None and context is not None and previous != context)):
            raise ValueError(f'{key}: deployment changed, use --replace or a new logical key and ID')
        if historical:
            if previous is None and context is not None:
                deployments[key] = {**old, 'context_window_tokens': context}
            return
        if previous is not None and context is None:
            raise ValueError(f'{key}: cannot discard an already verified context')
    deployments[key] = entry


def check_deployments(catalog, deployments, paths, replacements):
    supplied = set()
    for path in paths:
        for key, row in read_object(path, private=True).items():
            if key in supplied or key not in catalog or not catalog[key].get('upstream_model'):
                raise ValueError(f'{path}: duplicate or unknown deployment evidence')
            supplied.add(key)
            merge_evidence(deployments, key, row, replace=key in replacements)
    if replacements - supplied:
        raise ValueError('replacement requires new deployment evidence')
    routes = {}
    for key, model in catalog.items():
        route = model.get('upstream_model')
        if not route:
            if key in deployments:
                raise ValueError(f'{key}: cannot replace a verified deployment with a local adapter')
            continue
        evidence = deployments.get(key)
        if not evidence or evidence['source_sha256'] != source_digest(key, model):
            raise ValueError(f'{key}: missing or stale deployment evidence, repeat onboarding checks')
        fixed = (evidence['fixed_sha256'], evidence['context_window_tokens'])
        if routes.setdefault(route, fixed) != fixed:
            raise ValueError(f'{key}: inconsistent evidence for a shared deployment')


def validate_replacements(keys, previous, previous_names, catalog, deployments):
    before, after = active_names(previous_names), active_names(catalog.names)
    for key in keys:
        old, new = previous.get(key), catalog.get(key)
        if not old or not new or key not in deployments or not new.get('upstream_model'):
            raise ValueError(f'{key}: replacement requires an active verified network model')
        if old['driver'] != new['driver'] or before.get(key) != after.get(key):
            raise ValueError(f'{key}: replacement must preserve the driver and service names')
        if not new.get('revision') or new['revision'] == old.get('revision'):
            raise ValueError(f'{key}: replacement requires a new revision')


def prepare(args):
    base, previous, previous_names, deployments = current_release(args.root)
    if args.base is not None and args.base != base:
        raise ValueError(f'stale release base; current is {base}')
    history = [(base, previous_names), *historical_claims(args, deployments)]
    if args.rollback:
        target = release_path(args.root, args.rollback)
        data, names, accepted, snapshot = read_release(target)
        sources = {key: target for key in data}
        history.append((target, names))
        for key, entry in accepted.items():
            # Recover active bindings from this exact archived release. Keep
            # later knowledge for the same deployment and all retired services.
            if key not in deployments:
                merge_evidence(deployments, key, entry, historical=True)
            elif key in data:
                current = deployments[key]
                validate_evidence(key, entry)
                if (entry['fixed_sha256'] == current['fixed_sha256']
                        and entry['context_window_tokens'] is None):
                    entry = {**entry, 'context_window_tokens': current['context_window_tokens']}
                deployments[key] = entry
    else:
        data, sources = merge_catalogs(args.catalog)
    catalog = build_catalog(data, sources=sources, history=history)
    checked, settings = validate_links(args, catalog)
    replacements = set(args.replace)
    validate_replacements(replacements, previous, previous_names, catalog, deployments)
    check_deployments(catalog, deployments, args.acceptance, replacements)
    if args.rollback:
        # The archived response may predate verification of an optional limit.
        # Use the digest-checked snapshot without publishing new details.
        path = target / 'model-capabilities.json'
        catalog.capabilities_sha256 = digest(snapshot)
        try:
            load_snapshot(path, catalog, settings)
        except ValueError:
            raise ValueError('rollback requires the original platform and capability settings') from None
    else:
        snapshot = build_snapshot(catalog, settings, deployments)
    actions = changes(previous, previous_names, catalog, history)
    actions['replace'] = sorted(replacements)
    actions['upgrade'] = [k for k in actions['upgrade'] if k not in replacements]
    if args.command == 'publish' and not args.rollback:
        if any(sorted(getattr(args, op)) != actions[op] for op in ACTIONS):
            raise ValueError(f'operation mismatch; review intended changes: {actions}')
    manifest = {'parent': base, 'changes': actions, 'rollback': args.rollback,
                'checked': checked, 'record': catalog.record(), 'deployments': deployments}
    return catalog, manifest, snapshot, settings


def write_release(root, catalog, manifest, snapshot, settings):
    revision = digest(manifest)
    directory = release_path(root, revision)
    with tempfile.TemporaryDirectory(dir=root, prefix='.publish-') as tmp:
        stage = Path(tmp) / 'stage'
        stage.mkdir(mode=0o700)
        for name, obj in [('catalog.json', catalog), ('model-names.json', catalog.record()),
                          ('model-capabilities.json', snapshot), ('release.json', manifest)]:
            with (stage / name).open('x', encoding='utf-8') as stream:
                if name != 'release.json' and os.geteuid() == 0:
                    os.fchown(stream.fileno(), -1, 10001)
                    os.fchmod(stream.fileno(), 0o440)
                else:
                    os.fchmod(stream.fileno(), 0o400)
                json.dump(obj, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
        loaded = load_catalog(stage / 'catalog.json', stage / 'model-names.json')
        load_snapshot(stage / 'model-capabilities.json', loaded, settings)
        pointer = Path(tmp) / 'current'
        pointer.symlink_to(revision, target_is_directory=True)
        existing = directory.exists()
        if existing:
            read_release(directory)
        else:
            stage.rename(directory)
        # All consumers bind their files via this single controlled pointer.
        try:
            os.replace(pointer, root / 'current')
        except OSError:
            # An interrupted first install must not leave an apparent baseline.
            if not existing:
                directory.rename(stage)
            raise


def run(args):
    if bool(args.catalog) == bool(args.rollback):
        raise ValueError('specify one or more --catalog files or a --rollback release ID')
    if args.rollback and (args.acceptance or any(getattr(args, op) for op in ACTIONS)):
        raise ValueError('rollback already specifies the intended changes')
    if args.command == 'publish' and (not args.base or not args.candidate):
        raise ValueError('publish requires --base and --candidate from preflight')
    # Lock the stable directory, never the file or pointer being replaced.
    fd = os.open(args.root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if args.command == 'publish' else fcntl.LOCK_SH)
        catalog, manifest, snapshot, settings = prepare(args)
        revision = digest(manifest)
        if args.command == 'publish':
            if args.candidate != revision:
                raise ValueError('candidate changed since preflight')
            write_release(args.root, catalog, manifest, snapshot, settings)
        return {'base': manifest['parent'], 'candidate': revision, 'changes': manifest['changes'],
                'catalog_sha256': catalog.digest, 'names': catalog.names,
                'capabilities_sha256': catalog.capabilities_sha256}
    finally:
        os.close(fd)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['preflight', 'publish'])
    parser.add_argument('--root', type=Path, required=True, help='existing, private release directory')
    for flag in ('catalog', 'bindings', 'history', 'retired', 'acceptance'):
        parser.add_argument('--' + flag, action='append', default=[], type=Path)
    parser.add_argument('--max-input-bytes', type=int,
                        default=os.getenv('MAAS_MAX_INPUT_BYTES', Settings.max_input_bytes))
    parser.add_argument('--capacity-policy', type=Path)
    parser.add_argument('--require-recovery', action='store_true')
    parser.add_argument('--base', help='reviewed current release ID, or initial')
    parser.add_argument('--candidate', help='reviewed candidate ID')
    parser.add_argument('--rollback', help='restore this catalog while retaining later name reservations')
    for op in ACTIONS:
        parser.add_argument('--' + op, action='append', default=[], metavar='KEY')
    return parser.parse_args(argv)


if __name__ == '__main__':
    try:
        print(json.dumps(run(parse_args()), indent=2))
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
