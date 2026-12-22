"""Generate the published model capabilities from the inference protocols."""
import logging
from typing import TYPE_CHECKING, Literal, get_args

from pydantic import BaseModel, Field, PositiveInt

from . import document_render, documents, ovis_ocr
from .adapters import adapter_for, supports_async, sync_protocol, sync_runtime
from .chat_connector import CHAT_IMAGE_ROLES, CHAT_TOKEN_LIMITS, ChatRequest, VisionChatRequest
from .consumer_ocr import (IMAGE_TYPES, SHORTCUT_SOURCES, AsyncConsumerOCRRequest,
                           supports_shortcut)
from .limits import EDGE_JSON_BYTES, json_body_limits
from .responses_connector import (DEFAULT_OUTPUT_TOKENS, MAX_INLINE_IMAGES, RESPONSE_IMAGE_ROLES,
                                  TEXT_MODEL, TEXT_OUTPUT_TOKENS, VISION_CHAT_MODEL, VISION_MODELS,
                                  VISION_OUTPUT_TOKENS, ResponsesRequest, image_pixel_limit)
from .schemas import TASK_DETAIL_PATH, ListedModel, TaskCreate, default_task_timeout

if TYPE_CHECKING:
    from .config import Settings

# gpu-ocr/server.py checks decoded bytes independently of the MaaS request limit.
PP_OCR_IMAGE_BYTES = 10 * 1024**2


class StreamingTimeouts(BaseModel):
    first_output_seconds: PositiveInt
    idle_seconds: PositiveInt


class ModelEndpoint(BaseModel):
    mode: Literal['sync', 'async']
    streaming: bool
    streaming_timeouts: StreamingTimeouts | None = None
    required: list[str] = Field(min_length=1)
    exactly_one_of: list[str] | None = None
    optional: list[str] | None = None
    image_source: Literal['data_url'] | None = None
    image_roles: list[str] | None = None
    at_most_one_of: list[str] | None = None
    idempotency_key_required: bool | None = None
    fixed_task_timeout_seconds: PositiveInt | None = None
    default_task_timeout_seconds: PositiveInt | None = None
    execution_timeout_seconds: PositiveInt | None = None
    json_string_at: str | None = None


class PdfLimits(BaseModel):
    max_bytes_by_source: dict[str, PositiveInt]
    max_pages: PositiveInt
    dpi: list[PositiveInt]
    default_dpi: PositiveInt
    max_pixels_per_page: PositiveInt
    max_total_pixels: PositiveInt


class ModelLimits(BaseModel):
    context_window_tokens: PositiveInt | None = Field(default=None, strict=True)
    max_output_tokens: PositiveInt | None = None
    default_output_tokens: PositiveInt | None = None
    max_prompt_chars: PositiveInt | None = None
    max_request_bytes: PositiveInt
    image_types: list[str] | None = None
    max_images: PositiveInt | None = None
    max_total_image_bytes: PositiveInt | None = None
    max_pixels_per_image: PositiveInt | None = None
    pdf: PdfLimits | None = None
    execution_timeout_seconds: PositiveInt | None = None


class TaskResultLocation(BaseModel):
    path: str
    result_pointer: str


class ModelCapabilities(BaseModel):
    """Only these fields are saved in the capabilities snapshot."""

    input: list[str] = Field(min_length=1)
    output_formats: list[str] = Field(min_length=1)
    limits: ModelLimits
    endpoints: dict[str, ModelEndpoint] = Field(min_length=1)
    task_result: TaskResultLocation | None = None


class ModelDetail(ListedModel, ModelCapabilities):
    """The current authorized list entry and its published capabilities."""


def validate_protocol(name: str, model: dict) -> None:
    driver = model['driver']
    sync = sync_protocol(name, driver)
    if 'streaming' in model:
        stages = model['streaming']
        total = model.get('max_runtime_s')
        if (not (sync.streaming_chat or sync.responses)
                or not isinstance(stages, dict)
                or stages.keys() != {'first_output_timeout_s', 'idle_timeout_s'}
                or type(total) not in (int, float)
                or not all(type(s) is int and 0 < s <= total for s in stages.values())):
            raise ValueError(f'{name}: invalid streaming timeouts or unsupported streaming protocol')
    if not adapter_for(driver).requires_upstream:
        return
    if supports_async(driver):
        if driver not in ('gpustack.ocr', 'gpustack.ovisocr3', 'gpustack.document_ocr'):
            raise ValueError(f'{name}: missing task protocol')
    elif not (sync.chat or sync.responses):
        raise ValueError(f'{name}: missing synchronous protocol')


def context_window(meta: object) -> int | None:
    """Extract an optional deployment verification result from GPUStack metadata."""
    # Never echo the upstream metadata or its values to logs.
    values = [meta[k] for k in ('n_ctx', 'max_model_len') if isinstance(meta, dict) and k in meta]
    if not values:
        reason = 'missing'
    elif any(type(value) is not int or value <= 0 for value in values):
        reason = 'invalid'
    elif len(set(values)) != 1:
        reason = 'inconsistent'
    else:
        return values[0]
    logging.getLogger(__name__).warning('model_context_omitted reason=%s', reason)
    return None


def _required(schema):
    return [key for key, field in schema.model_fields.items() if field.is_required()]


def _optional(schema, *, omit=()):
    return [key for key, field in schema.model_fields.items() if not field.is_required() and key not in omit]


def _task_endpoint(driver):
    adapter = adapter_for(driver)
    source, = _required(adapter.input_schema)
    # Each union variant has a single required canonical key. Do not expose legacy aliases.
    variants = get_args(adapter.input_schema.model_fields[source].annotation)
    choices = [f'input.{source}.{key}' for variant in variants for key in _required(variant)]
    options = [f'input.{key}' for key in _optional(adapter.input_schema)]
    options.extend(f'parameters.{key}' for key in _optional(adapter.parameter_schema))
    options.extend(_optional(TaskCreate, omit=('parameters',)))
    return ModelEndpoint(mode='async', streaming=False, required=_required(TaskCreate),
                         exactly_one_of=choices, optional=options, idempotency_key_required=True,
                         default_task_timeout_seconds=default_task_timeout(driver))


def _shortcut_endpoint(driver):
    return ModelEndpoint(mode='async', streaming=False, required=_required(AsyncConsumerOCRRequest),
                         exactly_one_of=SHORTCUT_SOURCES,
                         optional=_optional(AsyncConsumerOCRRequest, omit=SHORTCUT_SOURCES),
                         idempotency_key_required=False, fixed_task_timeout_seconds=default_task_timeout(driver))


def _chat_endpoint(name, sync):
    if sync.chat == 'ocr':
        return ModelEndpoint(mode='sync', streaming=False, required=['model', 'messages'],
                             image_source='data_url', json_string_at='/choices/0/message/content')
    vision = sync.chat == 'vision'
    schema = VisionChatRequest if vision else ChatRequest
    # Put the two alternative output limits together, with the preferred spelling first.
    options = ['stream', 'stream_options', *CHAT_TOKEN_LIMITS]
    omit = {'chat_template_kwargs', *options}
    if name != TEXT_MODEL:
        omit.add('min_tokens')
    options.extend(_optional(schema, omit=omit))
    return ModelEndpoint(mode='sync', streaming=sync.streaming_chat, required=_required(schema),
                         optional=options, at_most_one_of=CHAT_TOKEN_LIMITS,
                         image_source='data_url' if vision else None,
                         image_roles=CHAT_IMAGE_ROLES if vision else None)


def _responses_endpoint(vision):
    options = ['instructions', 'stream']
    # Fixed-off options have no tunable values. Only vision permits seed or output format.
    omit = {'chat_template_kwargs', 'reasoning', 'store', 'text', *options}
    if not vision:
        omit.add('seed')
    options.extend(_optional(ResponsesRequest, omit=omit))
    if vision:
        options.append('text.format')
    return ModelEndpoint(mode='sync', streaming=True, required=_required(ResponsesRequest), optional=options,
                         image_source='data_url' if vision else None,
                         image_roles=RESPONSE_IMAGE_ROLES if vision else None)


def _pdf_limits(input_limit):
    return PdfLimits(
        max_bytes_by_source={'artifact_id': documents.MAX_PDF_BYTES,
                             'document_base64': min(input_limit, documents.MAX_DIRECT_DOCUMENT_BYTES),
                             'document_url': documents.MAX_PDF_BYTES},
        max_pages=document_render.MAX_PAGES, dpi=documents.PDF_DPI, default_dpi=documents.DEFAULT_PDF_DPI,
        max_pixels_per_page=document_render.MAX_PAGE_PIXELS, max_total_pixels=document_render.MAX_TOTAL_PIXELS)


def build_capabilities(name: str, model: dict, context_window_tokens: int | None,
                       settings: 'Settings') -> ModelCapabilities:
    """Build one entry offline at publication, without identity or runtime state."""
    validate_protocol(name, model)
    driver = model['driver']
    sync = sync_protocol(name, driver)
    vision = sync.responses and name in VISION_MODELS
    endpoints = {}
    result = None
    body = json_body_limits(settings.max_input_bytes)
    request_limit = body['sync_limit'] if sync.chat or sync.responses else body['task_limit']
    limits = {'max_request_bytes': min(EDGE_JSON_BYTES, request_limit)}

    if sync.chat:
        endpoints['/maas/v1/chat/completions'] = _chat_endpoint(name, sync)
    if sync.responses:
        endpoints['/maas/v1/responses'] = _responses_endpoint(vision)
    if supports_shortcut(driver):
        endpoints['/maas/v1/ocr'] = _shortcut_endpoint(driver)
    if supports_async(driver):
        endpoints['/maas/v1/tasks'] = _task_endpoint(driver)
        pointer = '/result/text' if driver == 'gpustack.ovisocr3' else '/result'
        result = TaskResultLocation(path=TASK_DETAIL_PATH, result_pointer=pointer)

    if sync.streaming_chat or sync.responses:
        inputs = ['text', 'image'] if vision else ['text']
        formats = ['text', 'json_object', 'json_schema'] if vision else ['text']
        limits.update(max_output_tokens=VISION_OUTPUT_TOKENS if vision else TEXT_OUTPUT_TOKENS,
                      default_output_tokens=DEFAULT_OUTPUT_TOKENS)
        if name in (TEXT_MODEL, VISION_CHAT_MODEL):
            limits['context_window_tokens'] = context_window_tokens
    elif driver == 'gpustack.document_ocr':
        inputs, formats = ['image', 'pdf'], ['document_json']
        limits['pdf'] = _pdf_limits(settings.max_input_bytes)
    elif driver == 'gpustack.ovisocr3':
        inputs, formats = ['image'], ['text', 'json_object', 'json_schema']
        limits.update(max_output_tokens=ovis_ocr.MAX_OUTPUT_TOKENS, default_output_tokens=ovis_ocr.DEFAULT_MAX_TOKENS,
                      max_prompt_chars=ovis_ocr.MAX_PROMPT_CHARS)
    elif driver == 'gpustack.ocr':
        inputs, formats = ['image'], ['ocr_json']
    else:
        raise ValueError(f'{name}: missing public protocol')

    if 'image' in inputs:
        image_bytes = settings.max_input_bytes
        if driver == 'gpustack.ocr':
            image_bytes = min(image_bytes, PP_OCR_IMAGE_BYTES)
        elif 'pdf' in inputs:
            image_bytes = min(image_bytes, documents.MAX_DOCUMENT_IMAGE_BYTES)
        limits.update(image_types=IMAGE_TYPES, max_images=MAX_INLINE_IMAGES if vision else 1,
                      max_total_image_bytes=image_bytes, max_pixels_per_image=image_pixel_limit(name))

    runtime = model['max_runtime_s']
    if 'streaming' in model:
        stages = model['streaming']
        for endpoint in endpoints.values():
            if endpoint.streaming:
                endpoint.streaming_timeouts = StreamingTimeouts(
                    first_output_seconds=stages['first_output_timeout_s'], idle_seconds=stages['idle_timeout_s'])
    budgets = {path: sync_runtime(model) if ep.mode == 'sync' else runtime for path, ep in endpoints.items()}
    # Only integer seconds are part of the public contract. Never round a fractional budget up.
    if len(set(budgets.values())) == 1:
        seconds = next(iter(budgets.values()))
        if seconds == int(seconds):
            limits['execution_timeout_seconds'] = int(seconds)
    else:
        for path, seconds in budgets.items():
            if seconds == int(seconds):
                endpoints[path].execution_timeout_seconds = int(seconds)
    return ModelCapabilities(input=inputs, output_formats=formats, limits=limits,
                             endpoints=endpoints, task_result=result)
