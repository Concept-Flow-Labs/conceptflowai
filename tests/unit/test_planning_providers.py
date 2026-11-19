"""Deterministic native-wire and security checks; never contact real providers."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import httpx
import pytest

from conceptflowai.planning.provider_types import (
    MAX_OUTPUT_BYTES,
    MAX_RESPONSE_BYTES,
    ModelRequest,
    ProviderError,
    ProviderMessage,
    ProviderProfile,
    Usage,
)
from conceptflowai.planning.provider_wire import decode_wire, request_body, response_reply
from conceptflowai.planning.providers import HttpPlanningProvider

PROFILES = {
    ProviderProfile.OPENAI_RESPONSES: "https://api.openai.com/v1/responses",
    ProviderProfile.ANTHROPIC_MESSAGES: "https://api.anthropic.com/v1/messages",
    ProviderProfile.GEMINI_INTERACTIONS: "https://generativelanguage.googleapis.com/v1/interactions",
    ProviderProfile.AZURE_OPENAI_V1: "https://test-resource.openai.azure.com/openai/v1/responses",
    ProviderProfile.OPENAI_COMPATIBLE_CHAT: "https://approved.example/v1/chat/completions",
    ProviderProfile.OPENAI_COMPATIBLE_RESPONSES: "https://approved.example/v1/responses",
    ProviderProfile.OLLAMA_CHAT: "http://127.0.0.1:11434/api/chat",
}
SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}
REQUEST = ModelRequest(
    instructions="Synthetic system instructions",
    messages=(
        ProviderMessage("user", "Synthetic first question"),
        ProviderMessage("assistant", "Synthetic prior response"),
        ProviderMessage("user", "Synthetic follow-up question"),
    ),
    output_schema=SCHEMA,
    model="requested-model",
    max_output_tokens=100,
    timeout_seconds=1,
)


def envelope(profile: ProviderProfile, text: str = '{"answer":"yes"}') -> dict[str, Any]:
    common: dict[str, Any] = {"model": "resolved-model", "id": "request_123"}
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        common.update(
            type="message",
            role="assistant",
            content=[{"type": "text", "text": text}],
            stop_reason="end_turn",
            usage={
                "input_tokens": 2,
                "output_tokens": 3,
                "cache_read_input_tokens": 1,
                "cache_creation_input_tokens": 4,
            },
        )
    elif profile == ProviderProfile.GEMINI_INTERACTIONS:
        common.update(
            status="completed",
            steps=[
                {"type": "thought", "content": [{"type": "text", "text": "Hidden thought"}]},
                {"type": "model_output", "content": [{"type": "text", "text": text}]},
            ],
            usage={
                "total_input_tokens": 2,
                "total_output_tokens": 3,
                "total_thought_tokens": 4,
                "total_tokens": 9,
                "total_cached_tokens": 1,
            },
        )
    elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        common.update(
            choices=[
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text, "refusal": None},
                    "finish_reason": "stop",
                }
            ],
            usage={
                "prompt_tokens": 2,
                "completion_tokens": 3,
                "total_tokens": 5,
                "prompt_tokens_details": {"cached_tokens": 1},
            },
        )
    elif profile == ProviderProfile.OLLAMA_CHAT:
        common.pop("id")
        common.update(
            message={"role": "assistant", "content": text},
            done=True,
            done_reason="stop",
            prompt_eval_count=2,
            prompt_eval_cached_count=1,
            eval_count=3,
        )
    else:
        common.update(
            status="completed",
            output=[
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Hidden"}]},
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text}],
                },
            ],
            usage={
                "input_tokens": 2,
                "output_tokens": 3,
                "total_tokens": 5,
                "input_tokens_details": {"cached_tokens": 1, "cache_write_tokens": 0},
            },
        )
    return common


def provider(
    profile: ProviderProfile = ProviderProfile.OPENAI_RESPONSES,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    **kwargs: Any,
) -> HttpPlanningProvider:
    endpoint = kwargs.pop("endpoint", PROFILES[profile])
    origin = str(httpx.URL(endpoint).copy_with(path=""))
    return HttpPlanningProvider(
        profile,
        endpoint=endpoint,
        allowed_origins=kwargs.pop("allowed_origins", (origin,)),
        api_key=kwargs.pop("api_key", "synthetic-secret"),
        allow_local_http=kwargs.pop("allow_local_http", profile == ProviderProfile.OLLAMA_CHAT),
        transport=transport,
        **kwargs,
    )


@pytest.mark.parametrize("profile", list(PROFILES))
def test_native_wire_profiles_and_normalized_accounting(profile: ProviderProfile) -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=envelope(profile), headers={"x-request-id": "safe-123"})

    adapter = provider(profile, transport=httpx.MockTransport(handle))
    reply = adapter.generate(REQUEST)
    assert reply.text == '{"answer":"yes"}'
    assert reply.model == "resolved-model"
    assert reply.request_id == "safe-123"
    assert len(sent) == 1
    wire = sent[0]
    assert str(wire.url) == PROFILES[profile]
    assert wire.headers["accept-encoding"] == "identity"
    body = json.loads(wire.content)
    assert body["model"] == REQUEST.model
    assert body["stream"] is False
    assert "tools" not in body and "fallbacks" not in body
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        assert wire.headers["anthropic-version"] == "2026-10-21"
        assert wire.headers["authorization"] == "Bearer synthetic-secret"
        assert body["system"] == REQUEST.instructions
        assert body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
        assert body["max_tokens"] == 100
        assert reply.usage == Usage(7, 3, 10, 1, 4)
    elif profile == ProviderProfile.GEMINI_INTERACTIONS:
        assert wire.headers["x-goog-api-key"] == "synthetic-secret"
        assert "authorization" not in wire.headers
        assert body["system_instruction"] == REQUEST.instructions
        assert [step["type"] for step in body["input"]] == [
            "user_input",
            "model_output",
            "user_input",
        ]
        assert body["response_format"] == {
            "type": "text",
            "mime_type": "application/json",
            "schema": SCHEMA,
        }
        assert body["generation_config"] == {"max_output_tokens": 100}
        assert body["store"] is False
        assert reply.usage == Usage(2, 7, 9, 1)
    elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        assert body["messages"][0] == {"role": "system", "content": REQUEST.instructions}
        assert body["response_format"]["json_schema"]["schema"] == SCHEMA
        assert body["max_completion_tokens"] == 100 and "max_tokens" not in body
        assert reply.usage == Usage(2, 3, 5, 1)
    elif profile == ProviderProfile.OLLAMA_CHAT:
        assert body["format"] == SCHEMA
        assert body["options"] == {"num_predict": 100}
        assert reply.usage == Usage(2, 3, 5, 1)
    else:
        assert body["instructions"] == REQUEST.instructions
        assert body["text"]["format"] == {
            "type": "json_schema",
            "name": "workflow_plan",
            "strict": True,
            "schema": SCHEMA,
        }
        assert body["max_output_tokens"] == 100
        assert body["store"] is False
        assert reply.usage == Usage(2, 3, 5, 1, 0)
        if profile == ProviderProfile.AZURE_OPENAI_V1:
            assert wire.headers["api-key"] == "synthetic-secret"
            assert "authorization" not in wire.headers


@pytest.mark.parametrize("profile", list(PROFILES))
def test_malformed_model_json_is_returned_with_usage(profile: ProviderProfile) -> None:
    adapter = provider(
        profile,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=envelope(profile, "{bad"))
        ),
    )
    reply = adapter.generate(REQUEST)
    assert reply.text == "{bad" and reply.usage.complete
    assert "{bad" not in repr(reply)
    assert REQUEST.instructions not in repr(REQUEST)
    assert REQUEST.messages[0].content not in repr(REQUEST.messages[0])
    assert "synthetic-secret" not in repr(adapter)


@pytest.mark.parametrize(
    "model_request",
    [
        replace(REQUEST, max_output_tokens=0),
        replace(REQUEST, max_output_tokens=4097),
        replace(REQUEST, max_output_tokens=True),
        replace(REQUEST, timeout_seconds=0),
        replace(REQUEST, timeout_seconds=61),
        replace(REQUEST, timeout_seconds=float("nan")),
        replace(REQUEST, timeout_seconds=float("inf")),
        replace(REQUEST, messages=()),
        replace(REQUEST, messages=(ProviderMessage("user", "x"),) * 33),
        replace(REQUEST, instructions="x" * 32_768),
        replace(REQUEST, instructions="\ud800"),
        replace(REQUEST, model="model\nsecret"),
        replace(REQUEST, output_schema={"$ref": "https://unapproved.example/schema"}),
        replace(REQUEST, output_schema={"minimum": float("nan")}),
    ],
)
def test_request_bounds_fail_before_dispatch(model_request: ModelRequest) -> None:
    calls: list[httpx.Request] = []
    adapter = provider(transport=httpx.MockTransport(lambda req: calls.append(req)))  # type: ignore[arg-type]
    with pytest.raises(ProviderError, match="REQUEST_INVALID") as error:
        adapter.generate(model_request)
    assert not calls and not error.value.usage_unknown


@pytest.mark.parametrize(
    "data",
    [
        b'{"value":1,"value":2}',
        b'{"nested":{"value":1,"value":2}}',
        b'{"number":NaN}',
        b'{"number":Infinity}',
        b'{"number":1e500}',
        b'{"text":"\xff"}',
        b'{"text":"\\ud800"}',
        b"[]",
        b"{} garbage",
        b'{"deep":' + b"[" * 33 + b"0" + b"]" * 33 + b"}",
    ],
)
def test_provider_wire_json_is_strict(data: bytes) -> None:
    with pytest.raises(ProviderError, match="RESPONSE_INVALID"):
        decode_wire(data)


@pytest.mark.parametrize("counter", [-1, True, 2.5, 2**63])
def test_invalid_usage_never_becomes_zero(counter: Any) -> None:
    result = envelope(ProviderProfile.OPENAI_RESPONSES)
    result["usage"]["input_tokens"] = counter
    adapter = provider(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
    with pytest.raises(ProviderError, match="RESPONSE_INVALID") as error:
        adapter.generate(REQUEST)
    assert error.value.usage_unknown


def test_missing_usage_remains_unknown() -> None:
    result = envelope(ProviderProfile.OPENAI_RESPONSES)
    result.pop("usage")
    adapter = provider(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
    assert adapter.generate(REQUEST).usage == Usage()


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (400, "REQUEST_REJECTED", False),
        (401, "AUTH_FAILED", False),
        (403, "AUTH_FAILED", False),
        (429, "RATE_LIMITED", True),
        (503, "PROVIDER_UNAVAILABLE", True),
        (302, "REQUEST_REJECTED", False),
    ],
)
def test_http_errors_are_safe_and_never_retry_or_redirect(
    status: int, code: str, retryable: bool
) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status, text="sensitive-provider-body", headers={"location": "https://evil.example/key"}
        )

    adapter = provider(transport=httpx.MockTransport(handle))
    with pytest.raises(ProviderError, match=code) as error:
        adapter.generate(REQUEST)
    assert error.value.retryable is retryable
    assert error.value.status_code == status
    assert error.value.usage_unknown
    assert len(calls) == 1
    assert "sensitive" not in str(error.value)
    assert "evil" not in repr(error.value)
    assert "synthetic-secret" not in str(error.value)


def test_output_bounds_keep_known_usage() -> None:
    result = envelope(ProviderProfile.OPENAI_RESPONSES, "é" * (MAX_OUTPUT_BYTES // 2 + 1))
    adapter = provider(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result)))
    with pytest.raises(ProviderError, match="OUTPUT_LIMIT") as error:
        adapter.generate(REQUEST)
    assert error.value.usage == Usage(2, 3, 5, 1, 0)
    assert not error.value.usage_unknown


@pytest.mark.parametrize(
    "headers,body,code",
    [
        ({"content-encoding": "gzip"}, b"body", "RESPONSE_INVALID"),
        ({"content-length": str(MAX_RESPONSE_BYTES + 1)}, b"{}", "RESPONSE_LIMIT"),
        ({"content-length": "9" * 5000}, b"{}", "RESPONSE_LIMIT"),
        ({"content-type": "text/html"}, b"{}", "RESPONSE_INVALID"),
        ({}, b" " * (MAX_RESPONSE_BYTES + 1), "RESPONSE_LIMIT"),
    ],
)
def test_response_boundaries(headers: dict[str, str], body: bytes, code: str) -> None:
    adapter = provider(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=httpx.ByteStream(body), headers=headers)
        )
    )
    with pytest.raises(ProviderError, match=code):
        adapter.generate(REQUEST)


@pytest.mark.parametrize("profile", list(PROFILES))
def test_incomplete_output_is_classified_and_accounted(profile: ProviderProfile) -> None:
    result = envelope(profile)
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        result["stop_reason"] = "max_tokens"
    elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        result["choices"][0]["finish_reason"] = "length"
    elif profile == ProviderProfile.OLLAMA_CHAT:
        result["done_reason"] = "length"
    else:
        result["status"] = "incomplete"
    adapter = provider(
        profile, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))
    )
    with pytest.raises(ProviderError, match="INCOMPLETE") as error:
        adapter.generate(REQUEST)
    assert error.value.usage is not None and error.value.usage.complete
    assert not error.value.usage_unknown


@pytest.mark.parametrize(
    "profile",
    [
        ProviderProfile.OPENAI_RESPONSES,
        ProviderProfile.ANTHROPIC_MESSAGES,
        ProviderProfile.OPENAI_COMPATIBLE_CHAT,
    ],
)
def test_refusal_is_not_a_schema_failure(profile: ProviderProfile) -> None:
    result = envelope(profile)
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        result["stop_reason"] = "refusal"
        result["content"] = []
    elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        result["choices"][0]["message"]["refusal"] = "sensitive refusal text"
    else:
        result["output"][1]["content"] = [{"type": "refusal", "refusal": "sensitive refusal"}]
    adapter = provider(
        profile, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))
    )
    with pytest.raises(ProviderError, match="REFUSED") as error:
        adapter.generate(REQUEST)
    assert error.value.usage is not None and error.value.usage.complete
    assert not error.value.usage_unknown and "sensitive" not in str(error.value)


@pytest.mark.parametrize(
    "endpoint,origins,local",
    [
        ("http://remote.example/v1/responses", ("http://remote.example",), True),
        ("http://127.0.0.1/v1/responses", ("http://127.0.0.1",), False),
        ("http://127.0.0.1:0/v1/responses", ("http://127.0.0.1:0",), True),
        ("http://host.docker.internal/v1/responses", ("http://host.docker.internal",), True),
        ("https://unapproved.example/v1/responses", ("https://approved.example",), False),
        ("https://user:secret@approved.example/v1/responses", ("https://approved.example",), False),
        ("https://approved.example/v1/responses?key=secret", ("https://approved.example",), False),
        ("https://approved.example/v1/responses#fragment", ("https://approved.example",), False),
        ("https://approved.example/v1/%72esponses", ("https://approved.example",), False),
        ("https://approved.example/v1/../responses", ("https://approved.example",), False),
        ("https://approved.example/v1/responses", (), False),
    ],
)
def test_endpoint_and_origin_policy(endpoint: str, origins: tuple[str, ...], local: bool) -> None:
    with pytest.raises(ValueError) as error:
        HttpPlanningProvider(
            ProviderProfile.OPENAI_COMPATIBLE_RESPONSES,
            endpoint=endpoint,
            allowed_origins=origins,
            allow_local_http=local,
            api_key="synthetic-key",
        )
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    "profile",
    [
        ProviderProfile.OPENAI_RESPONSES,
        ProviderProfile.ANTHROPIC_MESSAGES,
        ProviderProfile.GEMINI_INTERACTIONS,
        ProviderProfile.AZURE_OPENAI_V1,
    ],
)
def test_official_cloud_profiles_cannot_be_repointed(profile: ProviderProfile) -> None:
    with pytest.raises(ValueError):
        provider(profile, endpoint="https://approved.example/v1/responses")


def test_explicit_reasoning_setting_is_not_invented_for_every_model() -> None:
    assert "reasoning" not in json.loads(request_body(ProviderProfile.OPENAI_RESPONSES, REQUEST))
    body = json.loads(
        request_body(ProviderProfile.OPENAI_RESPONSES, REQUEST, reasoning_effort="none")
    )
    assert body["reasoning"] == {"effort": "none"}
    with pytest.raises(ValueError):
        provider(ProviderProfile.OLLAMA_CHAT, reasoning_effort="none")


def test_legacy_chat_function_call_is_not_a_completed_text_reply() -> None:
    result = envelope(ProviderProfile.OPENAI_COMPATIBLE_CHAT)
    result["choices"][0]["message"]["function_call"] = {"name": "unapproved"}
    with pytest.raises(ProviderError, match="UNEXPECTED_OUTPUT"):
        response_reply(ProviderProfile.OPENAI_COMPATIBLE_CHAT, result)


@pytest.mark.parametrize("kind", [[], {}, False, None])
def test_malformed_content_discriminators_are_safe(kind: Any) -> None:
    result = envelope(ProviderProfile.OPENAI_RESPONSES)
    result["output"][1]["content"][0]["type"] = kind
    with pytest.raises(ProviderError, match="RESPONSE_INVALID"):
        response_reply(ProviderProfile.OPENAI_RESPONSES, result)


class HangingBody(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.closed = False
        self.interrupted = False

    async def __aiter__(self) -> Any:
        try:
            yield b"{"
            await asyncio.sleep(60)
        finally:
            self.interrupted = True

    async def aclose(self) -> None:
        self.closed = True


def test_cancellation_interrupts_local_pending_body_and_preserves_unknown_usage() -> None:
    body = HangingBody()
    checks = 0

    def cancelled() -> bool:
        nonlocal checks
        checks += 1
        return checks > 1

    adapter = provider(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=body, headers={"content-type": "application/json"})
        )
    )
    with pytest.raises(ProviderError, match="CANCELLED") as error:
        adapter.generate(REQUEST, cancelled=cancelled)
    assert body.closed and body.interrupted
    assert error.value.usage_unknown


def test_timeout_interrupts_pending_response_headers() -> None:
    interrupted = False

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal interrupted
        try:
            await asyncio.sleep(60)
        finally:
            interrupted = True
        return httpx.Response(200, json=envelope(ProviderProfile.OPENAI_RESPONSES))

    adapter = provider(transport=httpx.MockTransport(handle))
    with pytest.raises(ProviderError, match="TIMEOUT") as error:
        adapter.generate(REQUEST)
    assert interrupted and error.value.usage_unknown


def test_pre_dispatch_cancellation_never_contacts_provider() -> None:
    adapter = provider()
    with pytest.raises(ProviderError, match="CANCELLED") as error:
        adapter.generate(REQUEST, cancelled=lambda: True)
    assert not error.value.usage_unknown


def test_sync_entry_point_rejects_existing_loop_without_dispatch() -> None:
    async def run() -> None:
        with pytest.raises(ProviderError, match="ASYNC_CONTEXT") as error:
            provider().generate(REQUEST)
        assert not error.value.usage_unknown

    asyncio.run(run())
