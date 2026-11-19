"""Provider-independent planning IO, without workflow or connector authority."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol

MAX_REQUEST_BYTES = 32_768
MAX_RESPONSE_BYTES = 1_048_576
MAX_OUTPUT_BYTES = 65_536
MAX_JSON_DEPTH = 32
MAX_OUTPUT_TOKENS = 4096

CancelCheck = Callable[[], bool]
DeltaCallback = Callable[[str], None]


class ProviderProfile(StrEnum):
    OPENAI_RESPONSES = "openai_responses"
    ANTHROPIC_MESSAGES = "anthropic_messages"
    GEMINI_INTERACTIONS = "gemini_interactions"
    AZURE_OPENAI_V1 = "azure_openai_v1"
    OPENAI_COMPATIBLE_CHAT = "openai_compatible_chat"
    OPENAI_COMPATIBLE_RESPONSES = "openai_compatible_responses"
    OLLAMA_CHAT = "ollama_chat"


@dataclass(frozen=True)
class ProviderMessage:
    role: Literal["user", "assistant"]
    content: str = field(repr=False)


@dataclass(frozen=True)
class ModelRequest:
    instructions: str = field(repr=False)
    messages: tuple[ProviderMessage, ...] = field(repr=False)
    output_schema: dict[str, Any] = field(repr=False)
    model: str
    max_output_tokens: int = 2048
    timeout_seconds: float = 60


@dataclass(frozen=True)
class Usage:
    """Normalized token counts; absent provider counters remain unknown."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None

    @property
    def valid(self) -> bool:
        counts = (
            self.input_tokens,
            self.output_tokens,
            self.total_tokens,
            self.cached_input_tokens,
            self.cache_write_tokens,
        )
        if any(
            value is not None and (type(value) is not int or not 0 <= value <= 2**63 - 1)
            for value in counts
        ):
            return False
        if self.input_tokens is not None:
            if (self.cached_input_tokens or 0) + (self.cache_write_tokens or 0) > self.input_tokens:
                return False
            if (
                self.output_tokens is not None
                and self.total_tokens is not None
                and self.total_tokens < self.input_tokens + self.output_tokens
            ):
                return False
        return True

    @property
    def complete(self) -> bool:
        return all(
            count is not None
            for count in (self.input_tokens, self.output_tokens, self.total_tokens)
        )


@dataclass(frozen=True)
class ModelReply:
    text: str = field(repr=False)
    usage: Usage
    model: str
    request_id: str | None = None


@dataclass(frozen=True)
class ProviderCapabilities:
    native_streaming: bool
    structured_output: bool = True


class ProviderError(RuntimeError):
    """Safe classifications only: never retain a provider body, URL or exception."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        usage: Usage | None = None,
        usage_unknown: bool = True,
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"Planning provider request failed ({code}).")
        self.code = code
        self.retryable = retryable
        self.status_code = status_code
        self.usage = usage
        self.usage_unknown = usage_unknown
        self.request_id = request_id


class PlanningProvider(Protocol):
    @property
    def capabilities(self) -> ProviderCapabilities: ...

    def generate(
        self, request: ModelRequest, *, cancelled: CancelCheck | None = None
    ) -> ModelReply: ...

    def stream(
        self,
        request: ModelRequest,
        *,
        on_delta: DeltaCallback,
        cancelled: CancelCheck | None = None,
    ) -> ModelReply: ...
