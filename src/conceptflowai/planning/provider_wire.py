"""Explicit provider wire contracts; model text is deliberately not interpreted.

Contracts verified against official provider documentation in November 2026:
OpenAI Responses/Chat, Claude Messages 2026-10-21, Gemini Interactions v1,
Azure OpenAI v1 Responses, and Ollama native /api/chat.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, cast

from conceptflowai.planning.provider_types import (
    MAX_JSON_DEPTH,
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_TOKENS,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    ModelReply,
    ModelRequest,
    ProviderError,
    ProviderMessage,
    ProviderProfile,
    Usage,
)

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:\-]{1,200}$")
_MAX_COUNTER = 2**63 - 1
BEDROCK_LUNA_ENDPOINT = "https://bedrock-mantle.us-east-1.api.aws/openai/v1/responses"
COHERE_CHAT_ENDPOINT = "https://api.cohere.ai/compatibility/v1/chat/completions"
DEEPSEEK_RESPONSES_ENDPOINT = "https://api.deepseek.com/responses"
FIREWORKS_CHAT_ENDPOINT = "https://api.fireworks.ai/inference/v1/chat/completions"
GROQ_CHAT_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_CHAT_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
TOGETHER_CHAT_ENDPOINT = "https://api.together.ai/v1/chat/completions"
XAI_RESPONSES_ENDPOINT = "https://api.x.ai/v1/responses"
_HOSTED_CHAT_SCHEMA_ENDPOINTS = frozenset({FIREWORKS_CHAT_ENDPOINT, TOGETHER_CHAT_ENDPOINT})
_LIMITED_SCHEMA_ENDPOINTS = frozenset(
    {
        BEDROCK_LUNA_ENDPOINT,
        COHERE_CHAT_ENDPOINT,
        DEEPSEEK_RESPONSES_ENDPOINT,
        GROQ_CHAT_ENDPOINT,
        XAI_RESPONSES_ENDPOINT,
    }
)
RESPONSES_PROFILES = frozenset(
    {
        ProviderProfile.OPENAI_RESPONSES,
        ProviderProfile.AZURE_OPENAI_V1,
        ProviderProfile.OPENAI_COMPATIBLE_RESPONSES,
    }
)

DOCUMENTATION = {
    "openai_responses": "https://developers.openai.com/api/reference/resources/responses/methods/create",
    "openai_chat": "https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create",
    "anthropic_messages": "https://platform.claude.com/docs/en/api/messages/create",
    "anthropic_structured": "https://platform.claude.com/docs/en/build-with-claude/structured-outputs",
    "gemini_interactions": "https://aistudio.google.com/api-reference/interactions-api?api-version=v1",
    "azure_openai_v1": "https://learn.microsoft.com/en-us/rest/api/microsoft-foundry/azureopenai/responses?view=rest-microsoft-foundry-v1",
    "ollama_chat": "https://docs.ollama.com/api/chat",
    "ollama_options": "https://docs.ollama.com/modelfile#valid-parameters-and-values",
}


def _invalid(code: str = "RESPONSE_INVALID") -> ProviderError:
    return ProviderError(code)


def _check_tree(value: Any, *, request: bool = False) -> None:
    pending: list[tuple[Any, int]] = [(value, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if depth > MAX_JSON_DEPTH or count > 65_536:
            raise ValueError("JSON bounds exceeded")
        if isinstance(item, str):
            item.encode("utf-8", errors="strict")
        elif type(item) is float:
            if not math.isfinite(item):
                raise ValueError("Non-finite JSON number")
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
        elif isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError("Non-string JSON key")
                key.encode("utf-8", errors="strict")
                if (
                    request
                    and key in {"$ref", "$dynamicRef"}
                    and (not isinstance(child, str) or not child.startswith("#"))
                ):
                    raise ValueError("External schema reference")
                pending.append((child, depth + 1))
        elif item is not None and type(item) not in {bool, int}:
            raise ValueError("Unsupported JSON value")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON property")
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise ValueError("Non-finite JSON constant")


def decode_wire(data: bytes) -> dict[str, Any]:
    """Decode a bounded, unambiguous provider envelope, never model output text."""
    try:
        if len(data) > MAX_RESPONSE_BYTES:
            raise ProviderError("RESPONSE_LIMIT")
        result = json.loads(
            data.decode("utf-8", errors="strict"),
            object_pairs_hook=_pairs,
            parse_constant=_constant,
        )
        _check_tree(result)
        if not isinstance(result, dict):
            raise ValueError("Provider envelope must be an object")
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise _invalid() from None
    return cast(dict[str, Any], result)


def safe_request_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _REQUEST_ID.fullmatch(value) else None


def safe_model(value: Any) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise _invalid()
    return value


def bounded_output(value: Any) -> str:
    if not isinstance(value, str):
        raise _invalid()
    try:
        size = len(value.encode("utf-8", errors="strict"))
    except UnicodeError:
        raise _invalid() from None
    if size > MAX_OUTPUT_BYTES:
        raise ProviderError("OUTPUT_LIMIT")
    return value


def _portable_schema(schema: Any) -> Any:
    # Some structured-output engines reject these bounds. The planning domain still
    # checks every original constraint before accepting a provider's response.
    if not isinstance(schema, dict):
        return schema
    result = schema.copy()
    for constraint in ("minLength", "maxLength", "pattern", "minItems", "maxItems"):
        result.pop(constraint, None)
    for group in ("properties", "$defs"):
        if isinstance(result.get(group), dict):
            result[group] = {name: _portable_schema(item) for name, item in result[group].items()}
    if isinstance(result.get("anyOf"), list):
        result["anyOf"] = [_portable_schema(item) for item in result["anyOf"]]
    if isinstance(result.get("items"), dict):
        result["items"] = _portable_schema(result["items"])
    return result


def request_body(
    profile: ProviderProfile,
    request: ModelRequest,
    *,
    stream: bool = False,
    reasoning_effort: str | None = None,
    endpoint: str | None = None,
) -> bytes:
    try:
        if (
            not isinstance(request, ModelRequest)
            or not isinstance(request.instructions, str)
            or not isinstance(request.messages, tuple)
            or not 1 <= len(request.messages) <= 32
            or not isinstance(request.output_schema, dict)
            or type(request.max_output_tokens) is not int
            or not 1 <= request.max_output_tokens <= MAX_OUTPUT_TOKENS
            or type(request.timeout_seconds) not in {float, int}
            or not 1 <= request.timeout_seconds <= 60
        ):
            raise ValueError("Invalid planning request")
        safe_model(request.model)
        messages: list[dict[str, Any]] = []
        for message in request.messages:
            if (
                not isinstance(message, ProviderMessage)
                or message.role not in {"user", "assistant"}
                or not isinstance(message.content, str)
            ):
                raise ValueError("Invalid planning message")
            messages.append({"role": message.role, "content": message.content})
        schema = request.output_schema
        _check_tree(schema, request=True)
        if (
            profile
            in {
                ProviderProfile.ANTHROPIC_MESSAGES,
                ProviderProfile.GEMINI_INTERACTIONS,
                ProviderProfile.AZURE_OPENAI_V1,
            }
            or endpoint in _LIMITED_SCHEMA_ENDPOINTS
        ):
            schema = _portable_schema(schema)
        body: dict[str, Any] = {"model": request.model, "stream": stream}
        if profile in RESPONSES_PROFILES:
            body.update(
                instructions=request.instructions,
                input=messages,
                max_output_tokens=request.max_output_tokens,
                store=False,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": "workflow_plan",
                        "strict": True,
                        "schema": schema,
                    }
                },
            )
            if reasoning_effort is not None:
                body["reasoning"] = {"effort": reasoning_effort}
        elif profile == ProviderProfile.ANTHROPIC_MESSAGES:
            body.update(
                system=request.instructions,
                messages=messages,
                max_tokens=request.max_output_tokens,
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        elif profile == ProviderProfile.GEMINI_INTERACTIONS:
            body.update(
                system_instruction=request.instructions,
                input=[
                    {
                        "type": "user_input" if item["role"] == "user" else "model_output",
                        "content": [{"type": "text", "text": item["content"]}],
                    }
                    for item in messages
                ],
                generation_config={"max_output_tokens": request.max_output_tokens},
                response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                store=False,
            )
        elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
            body["messages"] = [{"role": "system", "content": request.instructions}, *messages]
            if endpoint == COHERE_CHAT_ENDPOINT:
                body["response_format"] = {"type": "json_object", "schema": schema}
                body["max_tokens"] = request.max_output_tokens
            else:
                schema_format: dict[str, Any] = {"name": "workflow_plan", "schema": schema}
                if endpoint not in _HOSTED_CHAT_SCHEMA_ENDPOINTS:
                    schema_format["strict"] = True
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": schema_format,
                }
                token_field = (
                    "max_tokens" if endpoint == TOGETHER_CHAT_ENDPOINT else "max_completion_tokens"
                )
                body[token_field] = request.max_output_tokens
                if stream:
                    body["stream_options"] = {"include_usage": True}
                if endpoint != GROQ_CHAT_ENDPOINT and endpoint not in _HOSTED_CHAT_SCHEMA_ENDPOINTS:
                    body["store"] = False
            if endpoint == OPENROUTER_CHAT_ENDPOINT:
                body["provider"] = {"require_parameters": True, "allow_fallbacks": False}
        elif profile == ProviderProfile.OLLAMA_CHAT:
            body.update(
                messages=[{"role": "system", "content": request.instructions}, *messages],
                format=schema,
                options={"num_predict": request.max_output_tokens},
            )
        else:
            raise ValueError("Unknown provider profile")
        _check_tree(body)
        encoded = json.dumps(
            body, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8", errors="strict")
        if len(encoded) > MAX_REQUEST_BYTES:
            raise ValueError("Planning request exceeds bounds")
    except (ValueError, TypeError, UnicodeError, RecursionError, ProviderError):
        raise ProviderError("REQUEST_INVALID", usage_unknown=False) from None
    return encoded


def _counter(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= _MAX_COUNTER:
        raise _invalid()
    return value


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid()
    return cast(dict[str, Any], value)


def _sum_known(*counts: int | None) -> int | None:
    if any(item is None for item in counts):
        return None
    return _counter(sum(cast(int, item) for item in counts))


def response_usage(profile: ProviderProfile, document: dict[str, Any]) -> Usage:
    value = document.get("usage")
    if profile == ProviderProfile.OLLAMA_CHAT:
        usage = document
        input_tokens = _counter(usage.get("prompt_eval_count"))
        output_tokens = _counter(usage.get("eval_count"))
        normalized = Usage(
            input_tokens,
            output_tokens,
            _sum_known(input_tokens, output_tokens),
            _counter(usage.get("prompt_eval_cached_count")),
        )
        if not normalized.valid:
            raise _invalid()
        return normalized
    if value is None:
        return Usage()
    usage = _mapping(value)
    cached: int | None = None
    written: int | None = None
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        cached = _counter(usage.get("cache_read_input_tokens"))
        written = _counter(usage.get("cache_creation_input_tokens"))
        input_tokens = _sum_known(_counter(usage.get("input_tokens")), cached, written)
        output_tokens = _counter(usage.get("output_tokens"))
        total_tokens = _sum_known(input_tokens, output_tokens)
    elif profile == ProviderProfile.GEMINI_INTERACTIONS:
        input_tokens = _counter(usage.get("total_input_tokens"))
        output_tokens = _sum_known(
            _counter(usage.get("total_output_tokens")),
            _counter(usage.get("total_thought_tokens")),
        )
        total_tokens = _counter(usage.get("total_tokens"))
        cached = _counter(usage.get("total_cached_tokens"))
    else:
        chat = profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT
        input_tokens = _counter(usage.get("prompt_tokens" if chat else "input_tokens"))
        output_tokens = _counter(usage.get("completion_tokens" if chat else "output_tokens"))
        total_tokens = _counter(usage.get("total_tokens"))
        details_value = usage.get("prompt_tokens_details" if chat else "input_tokens_details")
        if details_value is not None:
            details = _mapping(details_value)
            cached = _counter(details.get("cached_tokens"))
            written = _counter(details.get("cache_write_tokens"))
    known_sum = _sum_known(input_tokens, output_tokens)
    if total_tokens is None:
        total_tokens = known_sum
    if total_tokens is not None and known_sum is not None and total_tokens < known_sum:
        raise _invalid()
    normalized = Usage(input_tokens, output_tokens, total_tokens, cached, written)
    if not normalized.valid:
        raise _invalid()
    return normalized


def _array(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise _invalid()
    return value


def _text_blocks(
    blocks: Any,
    *,
    ignore: frozenset[str] = frozenset(),
    text_types: frozenset[str] = frozenset({"text"}),
) -> str:
    text: list[str] = []
    for value in _array(blocks):
        block = _mapping(value)
        kind = block.get("type")
        if not isinstance(kind, str):
            raise _invalid()
        if kind == "refusal":
            raise ProviderError("REFUSED")
        if kind in text_types:
            text.append(bounded_output(block.get("text")))
        elif kind not in ignore:
            raise ProviderError("UNEXPECTED_OUTPUT")
    if not text:
        raise _invalid()
    return bounded_output("".join(text))


def response_reply(
    profile: ProviderProfile, document: dict[str, Any], request_id: str | None = None
) -> ModelReply:
    usage = response_usage(profile, document)
    request_id = safe_request_id(request_id) or safe_request_id(document.get("id"))
    try:
        model = safe_model(document.get("model"))
        if profile in RESPONSES_PROFILES:
            status = document.get("status")
            if status != "completed":
                details = document.get("incomplete_details")
                if isinstance(details, dict) and details.get("reason") == "content_filter":
                    raise ProviderError("REFUSED")
                raise ProviderError("INCOMPLETE" if status != "failed" else "PROVIDER_UNAVAILABLE")
            outputs: list[str] = []
            for value in _array(document.get("output")):
                item = _mapping(value)
                if item.get("type") == "reasoning":
                    continue
                if item.get("type") != "message" or item.get("role") != "assistant":
                    raise ProviderError("UNEXPECTED_OUTPUT")
                if item.get("status", "completed") != "completed":
                    raise ProviderError("INCOMPLETE")
                outputs.append(
                    _text_blocks(item.get("content"), text_types=frozenset({"output_text"}))
                )
            text = bounded_output("".join(outputs))
            if not outputs:
                raise _invalid()
        elif profile == ProviderProfile.ANTHROPIC_MESSAGES:
            if document.get("stop_reason") == "refusal":
                raise ProviderError("REFUSED")
            if document.get("stop_reason") != "end_turn":
                raise ProviderError("INCOMPLETE")
            if document.get("role") != "assistant" or document.get("type") != "message":
                raise _invalid()
            text = _text_blocks(
                document.get("content"), ignore=frozenset({"thinking", "redacted_thinking"})
            )
        elif profile == ProviderProfile.GEMINI_INTERACTIONS:
            if document.get("status") != "completed":
                raise ProviderError("INCOMPLETE")
            outputs = []
            for value in _array(document.get("steps")):
                step = _mapping(value)
                if not isinstance(step.get("type"), str):
                    raise _invalid()
                if step.get("type") in {"thought", "user_input"}:
                    continue
                if step.get("type") != "model_output":
                    raise ProviderError("UNEXPECTED_OUTPUT")
                outputs.append(_text_blocks(step.get("content")))
            text = bounded_output("".join(outputs))
            if not outputs:
                raise _invalid()
        elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
            choices = _array(document.get("choices"))
            if len(choices) != 1:
                raise _invalid()
            choice = _mapping(choices[0])
            message = _mapping(choice.get("message"))
            if message.get("refusal") or choice.get("finish_reason") == "content_filter":
                raise ProviderError("REFUSED")
            if choice.get("finish_reason") != "stop":
                raise ProviderError("INCOMPLETE")
            if (
                message.get("role") != "assistant"
                or message.get("tool_calls")
                or message.get("function_call")
            ):
                raise ProviderError("UNEXPECTED_OUTPUT")
            text = bounded_output(message.get("content"))
        else:
            if "error" in document:
                raise ProviderError("PROVIDER_UNAVAILABLE")
            if document.get("done") is not True or document.get("done_reason") != "stop":
                raise ProviderError("INCOMPLETE")
            message = _mapping(document.get("message"))
            if message.get("role") != "assistant" or message.get("tool_calls"):
                raise ProviderError("UNEXPECTED_OUTPUT")
            text = bounded_output(message.get("content"))
        return ModelReply(text, usage, model, request_id)
    except ProviderError as error:
        raise ProviderError(
            error.code,
            retryable=error.retryable,
            usage=usage,
            usage_unknown=not usage.complete,
            request_id=request_id,
        ) from None
