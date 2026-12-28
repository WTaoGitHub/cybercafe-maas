"""Stateless OpenAI Responses subset for the verified GPUStack routes."""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .consumer_ocr import MAX_PIXELS, decode_base64, validate_image
from .errors import ServiceError

RESPONSES_DRIVER = 'gpustack.responses'
TEXT_MODEL = 'qwen3.5-9b-fp8'
VISION_CHAT_MODEL = 'qwen4-35b-a3b-ud-q4-k-xl'
NVFP4_MODEL = 'qwen4-35b-a3b-nvfp4-5070'
VISION_CHAT_MODELS = (VISION_CHAT_MODEL, NVFP4_MODEL)
IQ4_XS = 'qwen4-35b-a3b-ud-iq4-xs'
VISION_MODELS = (*VISION_CHAT_MODELS, IQ4_XS)
VISION_CHAT_MAX_PIXELS = 6_000_000
TEXT_OUTPUT_TOKENS = 2048
IQ4_XS_OUTPUT_TOKENS = 8192
DEFAULT_OUTPUT_TOKENS = 512
MAX_INLINE_IMAGES = 60
RESPONSE_IMAGE_ROLES = ('user', 'assistant')
Nonempty = Annotated[str, Field(min_length=1)]
SamplingSeed = Annotated[int, Field(ge=0, le=2**31-1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class InputText(StrictModel):
    type: Literal['input_text']
    text: Nonempty


class InputImage(StrictModel):
    type: Literal['input_image']
    image_url: Nonempty
    detail: Literal['auto'] | None = None


class ResponseMessage(StrictModel):
    type: Literal['message'] | None = None
    role: Literal['user', 'system', 'developer', 'assistant']
    content: Nonempty | Annotated[list[Annotated[InputText | InputImage, Field(discriminator='type')]],
                                  Field(min_length=1, max_length=128)]


class ResponseTemplate(StrictModel):
    enable_thinking: bool = False


class ResponseReasoning(StrictModel):
    effort: Literal['none', 'low', 'medium', 'high'] = 'none'


class TextFormat(StrictModel):
    type: Literal['text']


class JsonObjectFormat(StrictModel):
    type: Literal['json_object']


class SchemaSpec(StrictModel):
    name: str = Field(pattern=r'^[A-Za-z0-9_-]{1,64}$')
    definition: dict = Field(alias='schema')
    strict: bool = False
    description: str | None = Field(default=None, max_length=1024)


class SchemaFormat(SchemaSpec):
    type: Literal['json_schema']


class ResponseText(StrictModel):
    format: Annotated[TextFormat | JsonObjectFormat | SchemaFormat, Field(discriminator='type')]


class ResponsesRequest(StrictModel):
    model: str
    input: Nonempty | Annotated[list[ResponseMessage], Field(min_length=1, max_length=128)]
    instructions: Nonempty | None = None
    max_output_tokens: int = Field(default=DEFAULT_OUTPUT_TOKENS, ge=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    stream: bool = False
    store: bool = False
    text: ResponseText | None = None
    reasoning: ResponseReasoning | None = None
    chat_template_kwargs: ResponseTemplate | None = None
    seed: SamplingSeed | None = None


def invalid(param, message):
    error = ServiceError('SYNC_INPUT', message, 422)
    error.param = param
    return error


def check_schema(schema, param='text.format.schema'):
    """Bound the tested grammar subset before sending it to the inference server."""
    try:
        size = len(json.dumps(schema, ensure_ascii=False, allow_nan=False).encode())
    except (ValueError, RecursionError):
        raise invalid(param, 'Invalid JSON Schema') from None
    if size > 65536:
        raise invalid(param, 'JSON Schema exceeds 64 KiB')
    pending = [(schema, 1)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if depth > 12 or count > 512:
            raise invalid(param, 'JSON Schema exceeds depth or node limit')
        try:
            part = SchemaNode.model_validate(node)
        except ValidationError:
            raise invalid(param, 'Invalid or unsupported JSON Schema') from None
        children = list(part.properties.values()) + part.prefixItems
        if part.items is not None:
            children.append(part.items)
        pending.extend((child, depth + 1) for child in children)


Bound = Annotated[int, Field(ge=0, le=8192)]


class SchemaNode(StrictModel):
    """No references, arbitrary regular expressions or recursive grammars."""
    type: Literal['object', 'array', 'integer', 'number', 'string', 'boolean', 'null']
    description: str | None = None
    title: str | None = None
    properties: dict[str, dict] = Field(default_factory=dict)
    required: list[str] = Field(default_factory=list)
    additionalProperties: bool | None = None
    items: dict | None = None
    prefixItems: list[dict] = Field(default_factory=list)
    enum: list[str | int | float | bool | None] | None = Field(default=None, min_length=1, max_length=512)
    minimum: float | None = None
    maximum: float | None = None
    minItems: Bound | None = None
    maxItems: Bound | None = None
    minLength: Bound | None = None
    maxLength: Bound | None = None

    @model_validator(mode='after')
    def validate_constraints(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError('Null constraint')
        if len(set(self.required)) != len(self.required) or not set(self.required) <= self.properties.keys():
            raise ValueError('Invalid required properties')
        for lower, upper in ((self.minItems, self.maxItems), (self.minLength, self.maxLength),
                             (self.minimum, self.maximum)):
            if lower is not None and upper is not None and lower > upper:
                raise ValueError('Invalid range')
        return self


def image_pixel_limit(model):
    return VISION_CHAT_MAX_PIXELS if model in VISION_CHAT_MODELS else MAX_PIXELS


def validate_inline_images(urls, byte_limit, param, *, model):
    if len(urls) > MAX_INLINE_IMAGES:
        raise invalid(param, f'At most {MAX_INLINE_IMAGES} images per request')
    for url in urls:
        if not url.startswith('data:'):
            raise invalid(param, 'Use inline JPEG or PNG data URLs')
        raw, media = decode_base64(url, byte_limit)
        validate_image(raw, media, max_pixels=image_pixel_limit(model))
        byte_limit -= len(raw)


def fixed_output_limit(model: str) -> int | None:
    """Each public Qwen4 route delegates the entire output budget to the engine."""
    if model in VISION_CHAT_MODELS:
        return None
    return IQ4_XS_OUTPUT_TOKENS if model in VISION_MODELS else TEXT_OUTPUT_TOKENS


def responses_input(body, byte_limit):
    try:
        req = ResponsesRequest.model_validate(body)
    except ValidationError as exc:
        loc = exc.errors(include_input=False, include_url=False)[0]['loc']
        raise invalid(str(loc[0]) if loc else 'input', 'Invalid or unsupported Responses parameter') from None
    if req.store:
        raise invalid('store', 'Only stateless responses are supported')
    if req.reasoning and req.chat_template_kwargs:
        raise invalid('reasoning', 'Specify only one thinking option')
    if req.reasoning and req.reasoning.effort != 'none':
        raise invalid('reasoning', 'Only reasoning.effort=none is supported')
    if req.chat_template_kwargs and req.chat_template_kwargs.enable_thinking:
        raise invalid('chat_template_kwargs', 'Only enable_thinking=false is supported')
    vision = req.model in VISION_MODELS
    limit = fixed_output_limit(req.model)
    if limit is not None and req.max_output_tokens > limit:
        raise invalid('max_output_tokens', f'This model supports at most {limit} output tokens')
    if req.seed is not None and not vision:
        raise invalid('seed', 'Seed is supported only on Qwen4')
    if req.text and isinstance(req.text.format, JsonObjectFormat) and req.model not in VISION_CHAT_MODELS:
        raise invalid('text.format', 'JSON object mode requires a Qwen4 model with Chat support')
    if req.text and isinstance(req.text.format, SchemaFormat):
        if not vision:
            raise invalid('text.format', 'JSON Schema requires a Qwen4 model')
        check_schema(req.text.format.definition)
    if isinstance(req.input, list):
        if req.model == TEXT_MODEL and not any(msg.role == 'user' for msg in req.input):
            raise invalid('input', 'A user message is required for 9B message arrays')
        urls = []
        for msg in req.input:
            if isinstance(msg.content, list):
                for part in msg.content:
                    if not isinstance(part, InputImage):
                        continue
                    if not vision:
                        raise invalid('input', 'This model accepts only text')
                    if req.model in VISION_CHAT_MODELS and msg.role not in RESPONSE_IMAGE_ROLES:
                        raise invalid('input', 'Only user and assistant messages may contain images')
                    urls.append(part.image_url)
        validate_inline_images(urls, byte_limit, 'input', model=req.model)
    result = req.model_dump(by_alias=True, exclude_none=True)
    if vision:
        result.pop('reasoning', None)
        result['chat_template_kwargs'] = {'enable_thinking': False}
    elif not req.chat_template_kwargs and not req.reasoning:
        result['reasoning'] = {'effort': 'none'}
    return result


def response_metering_success(obj, *, probe=False):
    """Count a confirmed output limit like Chat length, without changing the response status."""
    if obj['status'] == 'completed':
        return True
    details = obj.get('incomplete_details')
    return (not probe and obj['status'] == 'incomplete' and obj['model'] in (TEXT_MODEL, *VISION_CHAT_MODELS)
            and isinstance(details, dict) and details.get('reason') == 'max_output_tokens')


def response_output(obj, name, expected_status=None):
    if (not isinstance(obj, dict) or obj.get('object') != 'response'
            or not isinstance(obj.get('id'), str) or not obj['id']
            or obj.get('status') not in ('completed', 'incomplete', 'failed')
            or (expected_status and obj['status'] != expected_status)
            or not isinstance(obj.get('output'), list)):
        raise ServiceError('OUTPUT_INVALID', 'Invalid upstream Responses result', 502)
    if obj['status'] == 'completed' and not any(
            isinstance(item, dict) and item.get('type') == 'message' and isinstance(item.get('content'), list)
            and any(isinstance(part, dict) and part.get('type') == 'output_text'
                    and isinstance(part.get('text'), str) for part in item['content']) for item in obj['output']):
        raise ServiceError('OUTPUT_INVALID', 'Completed response has no text output', 502)
    obj['model'] = name
    if obj['status'] == 'failed':
        obj['error'] = {'code': 'server_error', 'message': 'Inference failed'}
    return obj
