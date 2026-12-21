"""Native Qwen Chat Completions via the authenticated GPUStack model route."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import ServiceError
from .model_ids import external_model_id
from .responses_connector import (DEFAULT_OUTPUT_TOKENS, TEXT_OUTPUT_TOKENS, VISION_OUTPUT_TOKENS,
                                  TEXT_MODEL, VISION_CHAT_MODEL, JsonObjectFormat, SamplingSeed,
                                  SchemaSpec, TextFormat, check_schema, validate_inline_images)


CHAT_DRIVER = 'gpustack.chat'
CHAT_IMAGE_ROLES = ('user',)
CHAT_TOKEN_LIMITS = ('max_completion_tokens', 'max_tokens')
VisionOutputTokens = Annotated[int, Field(ge=1, le=VISION_OUTPUT_TOKENS)]
OutputTokens = Annotated[int, Field(ge=1, le=TEXT_OUTPUT_TOKENS)]
Text = Annotated[str, Field(min_length=1)]


class ChatAdapter:
    requires_upstream = True
    supports_execution_guard = False


class ChatModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class TextPart(ChatModel):
    type: Literal['text']
    text: Text


class Message(ChatModel):
    role: Literal['system', 'user', 'assistant']
    content: Text | Annotated[list[TextPart], Field(min_length=1)]


class TemplateOptions(ChatModel):
    enable_thinking: bool = False


class StreamOptions(ChatModel):
    include_usage: bool = False


class ChatOptions(ChatModel):
    model: str
    messages: Annotated[list[Message], Field(min_length=1)]
    stream: bool = False
    stream_options: StreamOptions | None = None
    max_tokens: OutputTokens | None = None
    max_completion_tokens: OutputTokens | None = None
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    top_p: Annotated[float, Field(gt=0, le=1)] | None = None
    chat_template_kwargs: TemplateOptions = Field(default_factory=TemplateOptions)

    @property
    def output_limit(self) -> int:
        return self.max_completion_tokens or self.max_tokens or DEFAULT_OUTPUT_TOKENS

    @model_validator(mode='after')
    def validate_generation(self):
        if sum(getattr(self, key) is not None for key in CHAT_TOKEN_LIMITS) > 1:
            raise ValueError('Specify one output token limit')
        if not any(message.role == 'user' for message in self.messages):
            raise ValueError('A user message is required')
        if self.stream_options is not None and not self.stream:
            raise ValueError('Stream options require stream=true')
        return self


class ChatRequest(ChatOptions):
    min_tokens: Annotated[int, Field(ge=0, le=TEXT_OUTPUT_TOKENS)] = 0

    @model_validator(mode='after')
    def check_minimum(self):
        if self.min_tokens > self.output_limit:
            raise ValueError('min_tokens exceeds the output token limit')
        return self


class ChatImageURL(ChatModel):
    url: Text
    detail: Literal['auto'] | None = None


class ChatImage(ChatModel):
    type: Literal['image_url']
    image_url: ChatImageURL


class VisionMessage(ChatModel):
    role: Literal['system', 'user', 'assistant']
    content: Text | Annotated[list[Annotated[TextPart | ChatImage, Field(discriminator='type')]],
                              Field(min_length=1, max_length=128)]


class ChatSchemaFormat(ChatModel):
    type: Literal['json_schema']
    json_schema: SchemaSpec


class VisionChatRequest(ChatOptions):
    model: Literal[VISION_CHAT_MODEL]
    messages: Annotated[list[VisionMessage], Field(min_length=1, max_length=128)]
    max_tokens: VisionOutputTokens | None = None
    max_completion_tokens: VisionOutputTokens | None = None
    seed: SamplingSeed | None = None
    response_format: Annotated[TextFormat | JsonObjectFormat | ChatSchemaFormat,
                               Field(discriminator='type')] | None = None


def vision_chat_input(body, byte_limit):
    try:
        request = VisionChatRequest.model_validate(body)
    except ValidationError:
        raise ServiceError('SYNC_INPUT', 'Invalid multimodal Chat request', 422) from None
    if request.chat_template_kwargs.enable_thinking:
        raise ServiceError('SYNC_INPUT', 'Qwen4 only supports thinking disabled', 422)
    if isinstance(request.response_format, ChatSchemaFormat):
        check_schema(request.response_format.json_schema.definition, 'response_format.json_schema.schema')
    urls = []
    for msg in request.messages:
        if isinstance(msg.content, list):
            for part in msg.content:
                if isinstance(part, ChatImage):
                    if msg.role not in CHAT_IMAGE_ROLES:
                        raise ServiceError('SYNC_INPUT', 'Only user messages may contain images', 422)
                    urls.append(part.image_url.url)
    validate_inline_images(urls, byte_limit, 'messages', model=request.model)
    return forwarded_chat(request)


def chat_input(body):
    try:
        request = ChatRequest.model_validate(body)
    except ValidationError:
        raise ServiceError('SYNC_INPUT', 'Invalid text messages or generation options', 422) from None
    if request.model == TEXT_MODEL and request.chat_template_kwargs.enable_thinking:
        raise ServiceError('SYNC_INPUT', f'{external_model_id(TEXT_MODEL)} only supports thinking disabled', 422)
    return forwarded_chat(request)


def forwarded_chat(request):
    forwarded = request.model_dump(exclude_none=True, by_alias=True)
    if 'min_tokens' not in request.model_fields_set:
        forwarded.pop('min_tokens', None)
    forwarded.pop('max_completion_tokens', None)
    forwarded['max_tokens'] = request.output_limit
    return forwarded


def chat_output(envelope):
    try:
        choice, = envelope['choices']
        message = choice['message']
        if (envelope.get('object') == 'chat.completion' and message.get('role') == 'assistant'
                and choice.get('finish_reason') in ('stop', 'length')
                and any(isinstance(message.get(field), str) for field in ('content', 'reasoning', 'reasoning_content'))):
            return envelope
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    raise ServiceError('OUTPUT_INVALID', 'GPUStack returned an invalid text completion', 502)
