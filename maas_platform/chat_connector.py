"""The text-only subset of Chat Completions exposed by MaaS."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import ServiceError


CHAT_DRIVER = 'gpustack.chat'
OutputTokens = Annotated[int, Field(ge=1, le=2048)]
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


class ChatRequest(ChatModel):
    model: str
    messages: Annotated[list[Message], Field(min_length=1)]
    stream: bool = False
    stream_options: StreamOptions | None = None
    max_tokens: OutputTokens | None = None
    max_completion_tokens: OutputTokens | None = None
    min_tokens: Annotated[int, Field(ge=0, le=2048)] = 0
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    top_p: Annotated[float, Field(gt=0, le=1)] | None = None
    chat_template_kwargs: TemplateOptions = Field(default_factory=TemplateOptions)

    @property
    def output_limit(self) -> int:
        return self.max_completion_tokens or self.max_tokens or 512

    @model_validator(mode='after')
    def validate_generation(self):
        if self.max_tokens is not None and self.max_completion_tokens is not None:
            raise ValueError('Specify one output token limit')
        if self.min_tokens > self.output_limit:
            raise ValueError('min_tokens exceeds the output token limit')
        if not any(message.role == 'user' for message in self.messages):
            raise ValueError('A user message is required')
        if self.stream_options is not None and not self.stream:
            raise ValueError('Stream options require stream=true')
        return self


def chat_input(body):
    try:
        request = ChatRequest.model_validate(body)
    except ValidationError:
        raise ServiceError('SYNC_INPUT', 'Invalid text messages or generation options', 422) from None
    forwarded = request.model_dump(exclude_none=True)
    if 'min_tokens' not in body:
        del forwarded['min_tokens']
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
