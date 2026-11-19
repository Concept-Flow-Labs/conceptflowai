"""Native streaming contract tests using synthetic, in-memory HTTP transports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from conceptflowai.planning.provider_types import (
    MAX_OUTPUT_BYTES,
    MAX_RESPONSE_BYTES,
    ProviderError,
    ProviderProfile,
)
from tests.unit.test_planning_providers import PROFILES, REQUEST, envelope, provider

TEXT = '{"answer":"café"}'


def events(profile: ProviderProfile) -> list[dict[str, Any] | None]:
    final = envelope(profile, TEXT)
    first, second = TEXT[:12], TEXT[12:]
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        start = final.copy()
        start.update(content=[], stop_reason=None)
        return [
            {"type": "message_start", "message": start},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "hidden"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "hidden thought"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": first},
            },
            {"type": "ping"},
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": second},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 3},
            },
            {"type": "message_stop"},
        ]
    if profile == ProviderProfile.GEMINI_INTERACTIONS:
        final.pop("steps")
        return [
            {
                "event_type": "interaction.created",
                "interaction": {
                    "id": "request_123",
                    "model": "resolved-model",
                    "status": "in_progress",
                },
            },
            {"event_type": "step.start", "index": 0, "step": {"type": "thought"}},
            {
                "event_type": "step.delta",
                "index": 0,
                "delta": {"type": "thought_summary", "content": {"type": "text", "text": "hidden"}},
            },
            {"event_type": "step.stop", "index": 0},
            {"event_type": "step.start", "index": 1, "step": {"type": "model_output"}},
            {"event_type": "step.delta", "index": 1, "delta": {"type": "text", "text": first}},
            {"event_type": "step.delta", "index": 1, "delta": {"type": "text", "text": second}},
            {"event_type": "step.stop", "index": 1},
            {"event_type": "interaction.completed", "interaction": final},
        ]
    if profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        common = {"id": "request_123", "model": "resolved-model"}
        return [
            {
                **common,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": first},
                        "finish_reason": None,
                    }
                ],
            },
            {
                **common,
                "choices": [{"index": 0, "delta": {"content": second}, "finish_reason": None}],
            },
            {**common, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {**common, "choices": [], "usage": final["usage"]},
            None,
        ]
    if profile == ProviderProfile.OLLAMA_CHAT:
        return [
            {
                "model": "resolved-model",
                "message": {"role": "assistant", "content": first, "thinking": "hidden"},
                "done": False,
            },
            {**final, "message": {"role": "assistant", "content": second}},
        ]
    return [
        {
            "type": "response.created",
            "response": {"id": "request_123", "model": "resolved-model", "status": "in_progress"},
        },
        {
            "type": "response.output_text.delta",
            "delta": first,
            "output_index": 0,
            "content_index": 0,
        },
        {"type": "response.reasoning_summary_text.delta", "delta": "hidden"},
        {
            "type": "response.output_text.delta",
            "delta": second,
            "output_index": 0,
            "content_index": 0,
        },
        {"type": "response.completed", "response": final},
    ]


def wire_bytes(profile: ProviderProfile, values: list[dict[str, Any] | None]) -> bytes:
    if profile == ProviderProfile.OLLAMA_CHAT:
        return (
            b"\n".join(json.dumps(value, ensure_ascii=False).encode() for value in values) + b"\n"
        )
    result: list[str] = [": heartbeat\r\n\r\n"]
    for value in values:
        if value is None:
            result.append("data: [DONE]\r\n\r\n")
        else:
            kind = value.get("event_type", value.get("type"))
            if kind is not None:
                result.append(f"event: {kind}\r\n")
            result.append(f"data: {json.dumps(value, ensure_ascii=False)}\r\n\r\n")
    return "".join(result).encode("utf-8")


class ChunkedBody(httpx.AsyncByteStream):
    def __init__(self, body: bytes, *, chunk_size: int = 7) -> None:
        self.body = body
        self.chunk_size = chunk_size
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.body), self.chunk_size):
            yield self.body[offset : offset + self.chunk_size]

    async def aclose(self) -> None:
        self.closed = True


def streaming_provider(
    profile: ProviderProfile,
    values: list[dict[str, Any] | None],
    *,
    chunk_size: int = 7,
) -> tuple[Any, ChunkedBody]:
    body = ChunkedBody(wire_bytes(profile, values), chunk_size=chunk_size)
    media_type = (
        "application/x-ndjson" if profile == ProviderProfile.OLLAMA_CHAT else "text/event-stream"
    )
    adapter = provider(
        profile,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": media_type}, stream=body)
        ),
    )
    return adapter, body


@pytest.mark.parametrize("profile", list(PROFILES))
def test_native_streams_emit_only_final_text_and_keep_final_accounting(
    profile: ProviderProfile,
) -> None:
    adapter, body = streaming_provider(profile, events(profile), chunk_size=1)
    deltas: list[str] = []
    reply = adapter.stream(REQUEST, on_delta=deltas.append)
    assert adapter.capabilities.native_streaming
    assert reply.text == TEXT == "".join(deltas)
    assert "hidden" not in "".join(deltas)
    assert reply.usage.complete
    assert reply.usage.output_tokens == (7 if profile == ProviderProfile.GEMINI_INTERACTIONS else 3)
    assert reply.model == "resolved-model" and body.closed


@pytest.mark.parametrize("profile", list(PROFILES))
def test_native_stream_requests_are_explicit(profile: ProviderProfile) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        media = (
            "application/x-ndjson"
            if profile == ProviderProfile.OLLAMA_CHAT
            else "text/event-stream"
        )
        return httpx.Response(
            200, content=wire_bytes(profile, events(profile)), headers={"content-type": media}
        )

    adapter = provider(profile, transport=httpx.MockTransport(handle))
    adapter.stream(REQUEST, on_delta=lambda _: None)
    request_json = json.loads(seen[0].content)
    assert request_json["stream"] is True
    if profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        assert request_json["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("profile", list(PROFILES))
def test_truncated_native_stream_is_incomplete_and_usage_unknown(profile: ProviderProfile) -> None:
    values = events(profile)[:-1]
    adapter, body = streaming_provider(profile, values)
    with pytest.raises(ProviderError, match="INCOMPLETE") as error:
        adapter.stream(REQUEST, on_delta=lambda _: None)
    assert error.value.usage_unknown and body.closed


@pytest.mark.parametrize(
    "profile",
    [
        ProviderProfile.OPENAI_RESPONSES,
        ProviderProfile.ANTHROPIC_MESSAGES,
        ProviderProfile.OPENAI_COMPATIBLE_CHAT,
    ],
)
def test_stream_refusal_preserves_final_usage(profile: ProviderProfile) -> None:
    values = events(profile)
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        assert values[-2] is not None
        values[-2]["delta"]["stop_reason"] = "refusal"
    elif profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        assert values[2] is not None
        values[2]["choices"][0]["finish_reason"] = "content_filter"
    else:
        assert values[-1] is not None
        values[-1]["response"]["output"][1]["content"] = [{"type": "refusal", "refusal": "hidden"}]
    adapter, body = streaming_provider(profile, values)
    with pytest.raises(ProviderError, match="REFUSED") as error:
        adapter.stream(REQUEST, on_delta=lambda _: None)
    assert error.value.usage is not None and error.value.usage.complete
    assert not error.value.usage_unknown and body.closed


def test_final_response_must_match_emitted_deltas() -> None:
    profile = ProviderProfile.OPENAI_RESPONSES
    values = events(profile)
    assert values[-1] is not None
    values[-1]["response"]["output"][1]["content"][0]["text"] = "different final text"
    adapter, _ = streaming_provider(profile, values)
    with pytest.raises(ProviderError, match="RESPONSE_INVALID") as error:
        adapter.stream(REQUEST, on_delta=lambda _: None)
    assert error.value.usage is not None and error.value.usage.complete


@pytest.mark.parametrize("profile", list(PROFILES))
def test_stream_cannot_switch_provider_resolved_models(profile: ProviderProfile) -> None:
    values = events(profile)
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        assert values[-2] is not None
        # A delta cannot rewrite the immutable message identity.
        values[-2]["delta"]["model"] = "different-model"
        adapter, _ = streaming_provider(profile, values)
        assert adapter.stream(REQUEST, on_delta=lambda _: None).model == "resolved-model"
        return
    if profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        assert values[1] is not None
        values[1]["model"] = "different-model"
    elif profile == ProviderProfile.OLLAMA_CHAT:
        assert values[-1] is not None
        values[-1]["model"] = "different-model"
    else:
        assert values[-1] is not None
        key = "interaction" if profile == ProviderProfile.GEMINI_INTERACTIONS else "response"
        values[-1][key]["model"] = "different-model"
    adapter, _ = streaming_provider(profile, values)
    with pytest.raises(ProviderError, match="RESPONSE_INVALID"):
        adapter.stream(REQUEST, on_delta=lambda _: None)


def test_provider_tools_are_never_executed_or_accepted_as_text() -> None:
    profile = ProviderProfile.GEMINI_INTERACTIONS
    values = events(profile)
    assert values[4] is not None
    values[4]["step"]["type"] = "function_call"
    adapter, _ = streaming_provider(profile, values)
    with pytest.raises(ProviderError, match="UNEXPECTED_OUTPUT"):
        adapter.stream(REQUEST, on_delta=lambda _: None)


def test_callback_failure_is_safe_and_stops_local_stream() -> None:
    profile = ProviderProfile.OPENAI_RESPONSES
    adapter, body = streaming_provider(profile, events(profile))

    def fail(_: str) -> None:
        raise RuntimeError("sensitive consumer internals")

    with pytest.raises(ProviderError, match="CONSUMER_FAILED") as error:
        adapter.stream(REQUEST, on_delta=fail)
    assert error.value.usage_unknown and body.closed
    assert "sensitive" not in str(error.value)


def test_stream_output_limit_is_aggregate_utf8_bytes() -> None:
    profile = ProviderProfile.OPENAI_RESPONSES
    values: list[dict[str, Any] | None] = [
        {
            "type": "response.created",
            "response": {"id": "request_123", "model": "resolved-model", "status": "in_progress"},
        },
        {"type": "response.output_text.delta", "delta": "é" * (MAX_OUTPUT_BYTES // 2)},
        {"type": "response.output_text.delta", "delta": "é"},
    ]
    adapter, body = streaming_provider(profile, values, chunk_size=4096)
    with pytest.raises(ProviderError, match="OUTPUT_LIMIT"):
        adapter.stream(REQUEST, on_delta=lambda _: None)
    assert body.closed


def test_stream_total_wire_bound_includes_non_text_metadata() -> None:
    profile = ProviderProfile.OPENAI_RESPONSES
    raw = b":" + b"x" * MAX_RESPONSE_BYTES + b"\n"
    body = ChunkedBody(raw, chunk_size=4096)
    adapter = provider(
        profile,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=body
            )
        ),
    )
    with pytest.raises(ProviderError, match="RESPONSE_LIMIT"):
        adapter.stream(REQUEST, on_delta=lambda _: None)
    assert body.closed


@pytest.mark.parametrize(
    "raw",
    [
        b'data: {"type":"response.output_text.delta","delta":"a","delta":"b"}\n\n',
        b'event: response.failed\ndata: {"type":"response.completed","response":{}}\n\n',
        b'data: {"type":"response.output_text.delta","delta":"\xff"}\n\n',
    ],
)
def test_malformed_event_json_is_rejected(raw: bytes) -> None:
    body = ChunkedBody(raw)
    adapter = provider(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=body
            )
        )
    )
    with pytest.raises(ProviderError, match="RESPONSE_INVALID"):
        adapter.stream(REQUEST, on_delta=lambda _: None)


def test_async_task_cancellation_closes_pending_native_stream() -> None:
    closed = False

    class WaitingBody(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b": heartbeat\n\n"
            await asyncio.sleep(60)

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    async def run() -> None:
        adapter = provider(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, stream=WaitingBody()
                )
            )
        )
        task = asyncio.create_task(adapter.astream(REQUEST, on_delta=lambda _: None))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(ProviderError, match="CANCELLED") as error:
            await task
        assert error.value.usage_unknown

    asyncio.run(run())
    assert closed
