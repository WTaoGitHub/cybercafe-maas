"""Request-scoped discovery through the caller's GPUStack credential."""
from .errors import ServiceError
from .model_detail import ModelDetail
from .model_ids import UNLISTED_MODELS, valid_model_id
from .schemas import ListedModel, ModelList


def _routes(response):
    try:
        listing = ModelList.model_validate_json(response.content, strict=True)
        routes = {}
        for route in listing.data:
            if route.id in routes:
                raise ValueError('Duplicate upstream model ID')
            routes[route.id] = route
        return routes
    except ValueError:
        raise ServiceError('MODELS_UNAVAILABLE', 'Upstream model list unavailable', 503, True) from None


def _visible(auth, who, catalog, routes, name):
    if name not in catalog or name in UNLISTED_MODELS or name not in who.models:
        return None
    model = catalog[name]
    route = routes.get(model.get('upstream_model'))
    if route is None:
        return None
    try:
        auth.authorize(who, name, model)
    except ServiceError as exc:
        if exc.code in ('AUTH_DENIED', 'MODEL_FORBIDDEN'):
            return None
        raise
    # Never return the upstream type. Neither discovery endpoint exposes raw metadata.
    return ListedModel(id=catalog.public[name], object=route.object, created=route.created,
                       owned_by=route.owned_by)


def list_visible_models(service, key):
    who, response = service.auth.authenticate_with_model_response(key)
    routes = _routes(response)
    catalog = service.catalog()
    visible = []
    for name in catalog.keys() & who.models:
        listed = _visible(service.auth, who, catalog, routes, name)
        if listed is not None:
            visible.append(listed)
    return ModelList(object='list', data=sorted(visible, key=lambda item: item.id))


def retrieve_model(service, key, model_id, snapshot, *, extra_input=False):
    who, response = service.auth.authenticate_with_model_response(key)
    if extra_input or not valid_model_id(model_id):
        raise ServiceError('INPUT_INVALID', 'Expected a single model ID without additional input', 422)
    routes = _routes(response)
    catalog = service.catalog()
    name = catalog.exact.get(model_id)
    listed = _visible(service.auth, who, catalog, routes, name)
    if listed is None:
        raise ServiceError('MODEL_NOT_FOUND', 'Model not found', 404)
    if (snapshot is None or snapshot.sha256 != catalog.capabilities_sha256
            or name not in snapshot.models):
        raise ServiceError('MODEL_CATALOG_INVALID', 'Model capabilities unavailable', 503)
    capabilities = snapshot.models[name]
    return ModelDetail(**listed.model_dump(), **capabilities.model_dump())
