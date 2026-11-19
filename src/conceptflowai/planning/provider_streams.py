"""Bounded native SSE/NDJSON assembly, excluding reasoning and tool content.

Official wire references:
https://developers.openai.com/api/reference/resources/responses/streaming-events
https://developers.openai.com/api/docs/guides/streaming-responses
https://platform.claude.com/docs/en/build-with-claude/streaming
https://aistudio.google.com/docs/streaming
https://docs.ollama.com/api/streaming
"""

from __future__ import annotations

from typing import Any

from conceptflowai.planning.provider_types import (
    MAX_OUTPUT_BYTES,
    DeltaCallback,
    ModelReply,
    ProviderError,
    ProviderProfile,
    Usage,
)
from conceptflowai.planning.provider_wire import (
    RESPONSES_PROFILES,
    bounded_output,
    decode_wire,
    response_reply,
    response_usage,
    safe_model,
)


class EventDecoder:
    """Frame byte chunks before UTF-8 decoding; split Unicode is preserved."""

    def __init__(self, *, ndjson: bool = False) -> None:
        self.ndjson = ndjson
        self._buffer = bytearray()
        self._search_from = 0
        self._data: list[bytes] = []
        self._event: str | None = None

    def feed(self, chunk: bytes) -> list[tuple[str | None, dict[str, Any] | None]]:
        self._buffer.extend(chunk)
        result: list[tuple[str | None, dict[str, Any] | None]] = []
        consumed = 0
        while True:
            newline = self._buffer.find(b"\n", self._search_from)
            if newline < 0:
                self._search_from = len(self._buffer)
                break
            line = bytes(self._buffer[consumed:newline])
            consumed = newline + 1
            self._search_from = consumed
            line = line.removesuffix(b"\r")
            if self.ndjson:
                if line.strip():
                    result.append((None, decode_wire(line)))
                continue
            try:
                line.decode("utf-8", errors="strict")
            except UnicodeError:
                raise ProviderError("RESPONSE_INVALID") from None
            if not line:
                if self._data:
                    data = b"\n".join(self._data)
                    result.append((self._event, None if data == b"[DONE]" else decode_wire(data)))
                self._data = []
                self._event = None
            elif line.startswith(b":"):
                continue
            else:
                field, _, value = line.partition(b":")
                value = value.removeprefix(b" ")
                if field == b"data":
                    self._data.append(value)
                elif field == b"event":
                    try:
                        self._event = value.decode("utf-8", errors="strict")
                    except UnicodeError:
                        raise ProviderError("RESPONSE_INVALID") from None
        if consumed:
            del self._buffer[:consumed]
            self._search_from -= consumed
        return result

    def finish(self) -> list[tuple[str | None, dict[str, Any] | None]]:
        if self.ndjson and self._buffer.strip():
            result: list[tuple[str | None, dict[str, Any] | None]] = [
                (None, decode_wire(bytes(self._buffer)))
            ]
            self._buffer.clear()
            return result
        if self._buffer or self._data:
            raise ProviderError("INCOMPLETE")
        return []


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProviderError("RESPONSE_INVALID")
    return value


def _index(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= 4096:
        raise ProviderError("RESPONSE_INVALID")
    return value


class StreamAssembly:
    def __init__(
        self, profile: ProviderProfile, on_delta: DeltaCallback, request_id: str | None
    ) -> None:
        self.profile = profile
        self._on_delta = on_delta
        self._request_id = request_id
        self._text: list[str] = []
        self._size = 0
        self._events = 0
        self._document: dict[str, Any] = {}
        self._blocks: dict[int, str] = {}
        self._seen_blocks: set[int] = set()
        self._refused = False
        self._unexpected = False
        self._stopped = False
        self._reply: ModelReply | None = None
        self.usage: Usage | None = None

    @property
    def completed(self) -> bool:
        return self._reply is not None

    def _emit(self, value: Any) -> None:
        text = bounded_output(value)
        self._size += len(text.encode("utf-8"))
        if self._size > MAX_OUTPUT_BYTES:
            raise ProviderError("OUTPUT_LIMIT")
        self._text.append(text)
        if text:
            try:
                self._on_delta(text)
            except Exception:
                raise ProviderError("CONSUMER_FAILED") from None

    def _account(self, document: dict[str, Any]) -> None:
        self.usage = response_usage(self.profile, document)

    def _complete(self, document: dict[str, Any], *, check_text: bool = True) -> None:
        self._account(document)
        assert self.usage is not None
        self._identity(document)
        if self._refused:
            raise ProviderError("REFUSED", usage_unknown=not self.usage.complete)
        if self._unexpected:
            raise ProviderError("UNEXPECTED_OUTPUT", usage_unknown=not self.usage.complete)
        reply = response_reply(self.profile, document, self._request_id)
        if check_text and reply.text != "".join(self._text):
            raise ProviderError("RESPONSE_INVALID", usage_unknown=not self.usage.complete)
        self._reply = reply

    def _identity(self, document: dict[str, Any]) -> None:
        model = safe_model(document.get("model"))
        if self._document and (
            model != self._document.get("model") or document.get("id") != self._document.get("id")
        ):
            raise ProviderError("RESPONSE_INVALID")

    def accept(self, event: str | None, value: dict[str, Any] | None) -> None:
        try:
            self._events += 1
            if self._events > 4096:
                raise ProviderError("RESPONSE_LIMIT")
            if self.completed:
                if value is None:
                    return
                raise ProviderError("RESPONSE_INVALID")
            if value is None:
                if self.profile != ProviderProfile.OPENAI_COMPATIBLE_CHAT:
                    raise ProviderError("INCOMPLETE")
                if not self._stopped:
                    raise ProviderError("INCOMPLETE")
                self._complete(self._document)
                return
            if self.profile == ProviderProfile.OLLAMA_CHAT:
                self._ollama(value)
                return
            if self.profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
                self._chat(value)
                return
            kind = value.get(
                "event_type" if self.profile == ProviderProfile.GEMINI_INTERACTIONS else "type"
            )
            if not isinstance(kind, str) or (event is not None and event != kind):
                raise ProviderError("RESPONSE_INVALID")
            if self.profile in RESPONSES_PROFILES:
                self._responses(kind, value)
            elif self.profile == ProviderProfile.ANTHROPIC_MESSAGES:
                self._anthropic(kind, value)
            else:
                self._gemini(kind, value)
        except ProviderError as error:
            raise ProviderError(
                error.code,
                retryable=error.retryable,
                usage=error.usage or self.usage,
                usage_unknown=error.usage_unknown or self.usage is None or not self.usage.complete,
                request_id=self._request_id,
            ) from None

    def finish(self) -> ModelReply:
        if self._reply is None:
            raise ProviderError("INCOMPLETE", usage=self.usage, usage_unknown=True)
        return self._reply

    def _responses(self, kind: str, value: dict[str, Any]) -> None:
        if kind == "response.created":
            if self._document:
                raise ProviderError("RESPONSE_INVALID")
            self._document = _object(value.get("response")).copy()
            self._identity(self._document)
        elif kind == "response.output_text.delta":
            if not self._document:
                raise ProviderError("RESPONSE_INVALID")
            self._emit(value.get("delta"))
        elif kind.startswith("response.refusal."):
            self._refused = True
        elif kind in {"response.completed", "response.failed", "response.incomplete"}:
            self._complete(_object(value.get("response")))
        elif kind in {"response.output_item.added", "response.output_item.done"}:
            item = _object(value.get("item"))
            if not isinstance(item.get("type"), str) or item["type"] not in {
                "message",
                "reasoning",
            }:
                self._unexpected = True
        elif kind == "error":
            raise ProviderError("PROVIDER_UNAVAILABLE", retryable=True)

    def _start_block(self, index: Any, kind: Any) -> int:
        selected = _index(index)
        if selected in self._seen_blocks or not isinstance(kind, str):
            raise ProviderError("RESPONSE_INVALID")
        self._seen_blocks.add(selected)
        self._blocks[selected] = kind
        return selected

    def _anthropic(self, kind: str, value: dict[str, Any]) -> None:
        if kind == "message_start":
            if self._document:
                raise ProviderError("RESPONSE_INVALID")
            self._document = _object(value.get("message")).copy()
            self._identity(self._document)
            if self._document.get("content") != []:
                raise ProviderError("RESPONSE_INVALID")
            self._account(self._document)
        elif kind == "content_block_start":
            if not self._document:
                raise ProviderError("RESPONSE_INVALID")
            block = _object(value.get("content_block"))
            block_type = block.get("type")
            self._start_block(value.get("index"), block_type)
            if block_type == "text":
                self._emit(block.get("text"))
            elif block_type not in {"thinking", "redacted_thinking"}:
                self._unexpected = True
        elif kind == "content_block_delta":
            block_type = self._blocks.get(_index(value.get("index")))
            delta = _object(value.get("delta"))
            if block_type is None:
                raise ProviderError("RESPONSE_INVALID")
            if block_type == "text":
                if delta.get("type") != "text_delta":
                    raise ProviderError("RESPONSE_INVALID")
                self._emit(delta.get("text"))
        elif kind == "content_block_stop":
            if self._blocks.pop(_index(value.get("index")), None) is None:
                raise ProviderError("RESPONSE_INVALID")
        elif kind == "message_delta":
            if not self._document:
                raise ProviderError("RESPONSE_INVALID")
            delta = _object(value.get("delta"))
            self._document.update(
                {
                    key: delta[key]
                    for key in ("stop_reason", "stop_sequence", "stop_details")
                    if key in delta
                }
            )
            if "usage" in value:
                usage = _object(self._document.get("usage", {})).copy()
                usage.update(_object(value["usage"]))
                self._document["usage"] = usage
            self._account(self._document)
        elif kind == "message_stop":
            if self._blocks:
                raise ProviderError("INCOMPLETE")
            self._document["content"] = [{"type": "text", "text": "".join(self._text)}]
            self._complete(self._document)
        elif kind == "error":
            raise ProviderError("PROVIDER_UNAVAILABLE", retryable=True)
        elif kind != "ping":
            # New metadata events are ignored; only explicit lifecycle completes.
            return

    def _gemini(self, kind: str, value: dict[str, Any]) -> None:
        if kind == "interaction.created":
            if self._document:
                raise ProviderError("RESPONSE_INVALID")
            self._document = _object(value.get("interaction")).copy()
            self._identity(self._document)
        elif kind == "step.start":
            if not self._document:
                raise ProviderError("RESPONSE_INVALID")
            step = _object(value.get("step"))
            step_type = step.get("type")
            self._start_block(value.get("index"), step_type)
            if step_type not in {"model_output", "thought"}:
                self._unexpected = True
        elif kind == "step.delta":
            step_type = self._blocks.get(_index(value.get("index")))
            delta = _object(value.get("delta"))
            if step_type is None:
                raise ProviderError("RESPONSE_INVALID")
            if step_type == "model_output":
                if delta.get("type") != "text":
                    self._unexpected = True
                else:
                    self._emit(delta.get("text"))
        elif kind == "step.stop":
            if self._blocks.pop(_index(value.get("index")), None) is None:
                raise ProviderError("RESPONSE_INVALID")
        elif kind == "interaction.completed":
            if self._blocks:
                raise ProviderError("INCOMPLETE")
            document = _object(value.get("interaction")).copy()
            document["steps"] = [
                {"type": "model_output", "content": [{"type": "text", "text": "".join(self._text)}]}
            ]
            self._complete(document)
        elif kind in {"error", "interaction.error"}:
            raise ProviderError("PROVIDER_UNAVAILABLE", retryable=True)

    def _chat(self, value: dict[str, Any]) -> None:
        if not self._document:
            self._document = {"model": value.get("model"), "id": value.get("id")}
        self._identity(value)
        if value.get("model", self._document["model"]) != self._document["model"]:
            raise ProviderError("RESPONSE_INVALID")
        if value.get("usage") is not None:
            self._document["usage"] = value["usage"]
            self._account(self._document)
        choices = value.get("choices")
        if not isinstance(choices, list) or len(choices) > 1:
            raise ProviderError("RESPONSE_INVALID")
        if not choices:
            return
        choice = _object(choices[0])
        if type(choice.get("index")) is not int or choice["index"] != 0:
            raise ProviderError("RESPONSE_INVALID")
        delta = _object(choice.get("delta"))
        if delta.get("refusal"):
            self._refused = True
        if delta.get("tool_calls") or delta.get("function_call"):
            self._unexpected = True
        if delta.get("role", "assistant") != "assistant":
            raise ProviderError("RESPONSE_INVALID")
        if delta.get("content") is not None:
            if self._stopped:
                raise ProviderError("RESPONSE_INVALID")
            self._emit(delta["content"])
        if choice.get("finish_reason") is not None:
            if self._stopped:
                raise ProviderError("RESPONSE_INVALID")
            self._stopped = True
            self._document["choices"] = [
                {
                    "index": 0,
                    "finish_reason": choice["finish_reason"],
                    "message": {"role": "assistant", "content": "".join(self._text)},
                }
            ]

    def _ollama(self, value: dict[str, Any]) -> None:
        self._account(value)
        if "error" in value:
            raise ProviderError("PROVIDER_UNAVAILABLE", retryable=True)
        if not self._document:
            self._document = {"model": value.get("model"), "id": value.get("id")}
        self._identity(value)
        message = _object(value.get("message"))
        if message.get("role") != "assistant":
            raise ProviderError("RESPONSE_INVALID")
        if message.get("tool_calls"):
            self._unexpected = True
        self._emit(message.get("content"))
        if value.get("done") is True:
            document = value.copy()
            document["message"] = {"role": "assistant", "content": "".join(self._text)}
            self._complete(document)
        elif value.get("done") is not False:
            raise ProviderError("RESPONSE_INVALID")
