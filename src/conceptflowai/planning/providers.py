"""Bounded HTTP planning adapters with operator-selected destinations only.

No automatic retry, provider fallback, connector authority or domain JSON parsing.
Cancellation closes local IO; a dispatched request may still incur provider usage.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from conceptflowai.planning.provider_streams import EventDecoder, StreamAssembly
from conceptflowai.planning.provider_types import (
    MAX_RESPONSE_BYTES,
    CancelCheck,
    DeltaCallback,
    ModelReply,
    ModelRequest,
    ProviderCapabilities,
    ProviderError,
    ProviderProfile,
    Usage,
)
from conceptflowai.planning.provider_wire import (
    BEDROCK_LUNA_ENDPOINT,
    GROQ_CHAT_ENDPOINT,
    RESPONSES_PROFILES,
    TOGETHER_CHAT_ENDPOINT,
    decode_wire,
    request_body,
    response_reply,
    response_usage,
    safe_request_id,
)

_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?$")
_REASONING = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})


def _origin(value: str, *, origin_only: bool = False) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if (
            not isinstance(value, str)
            or len(value) > 2048
            or any(ord(character) < 33 or ord(character) > 126 for character in value)
            or parsed.scheme not in {"https", "http"}
            or not host
            or (not _HOST.fullmatch(host) and host != "::1")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (origin_only and parsed.path not in {"", "/"})
        ):
            raise ValueError
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if not 1 <= port <= 65_535:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid configured planning provider destination") from None
    return parsed.scheme, host, port


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_endpoint(
    profile: ProviderProfile,
    endpoint: str,
    allowed_origins: tuple[str, ...],
    allow_local_http: bool,
) -> None:
    selected = _origin(endpoint)
    if not allowed_origins or len(allowed_origins) > 32:
        raise ValueError("Planning provider requires explicit allowed origins")
    if selected not in {_origin(item, origin_only=True) for item in allowed_origins}:
        raise ValueError("Planning provider destination is not allowed")
    scheme, host, port = selected
    if scheme == "http" and not (allow_local_http and _loopback(host)):
        raise ValueError("Planning HTTP requires an explicitly enabled loopback destination")
    path = urlsplit(endpoint).path
    cloud = {
        ProviderProfile.OPENAI_RESPONSES: ("api.openai.com", "/v1/responses"),
        ProviderProfile.ANTHROPIC_MESSAGES: ("api.anthropic.com", "/v1/messages"),
        ProviderProfile.GEMINI_INTERACTIONS: (
            "generativelanguage.googleapis.com",
            "/v1/interactions",
        ),
    }
    if profile in cloud:
        expected_host, expected_path = cloud[profile]
        if (scheme, host, port, path) != ("https", expected_host, 443, expected_path):
            raise ValueError("Planning profile requires its official endpoint")
    elif profile == ProviderProfile.AZURE_OPENAI_V1:
        azure_host = any(
            host.endswith(suffix) and host != suffix[1:]
            for suffix in (".openai.azure.com", ".services.ai.azure.com")
        )
        if scheme != "https" or port != 443 or not azure_host or path != "/openai/v1/responses":
            raise ValueError("Azure planning profile requires an allowed Azure v1 endpoint")
    else:
        suffix = {
            ProviderProfile.OPENAI_COMPATIBLE_RESPONSES: "/responses",
            ProviderProfile.OPENAI_COMPATIBLE_CHAT: "/chat/completions",
            ProviderProfile.OLLAMA_CHAT: "/api/chat",
        }[profile]
        if not path.endswith(suffix) or any(part in {".", ".."} for part in path.split("/")):
            raise ValueError("Planning profile endpoint path does not match its protocol")
        if "%" in path or "\\" in endpoint:
            raise ValueError("Planning profile endpoint must use an explicit canonical path")


@dataclass
class _Exchange:
    dispatched: bool = False
    usage: Usage | None = None
    request_id: str | None = None


def _sync[T](awaitable: Coroutine[Any, Any, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    awaitable.close()
    raise ProviderError("ASYNC_CONTEXT", usage_unknown=False)


def _cancelled(check: CancelCheck | None) -> bool:
    if check is None:
        return False
    try:
        return check()
    except Exception:
        # A failed cancellation authority must not permit further processing.
        return True


class HttpPlanningProvider:
    def __init__(
        self,
        profile: ProviderProfile,
        *,
        endpoint: str,
        allowed_origins: tuple[str, ...],
        api_key: str | None = None,
        allow_local_http: bool = False,
        reasoning_effort: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        try:
            profile = ProviderProfile(profile)
        except ValueError:
            raise ValueError("Unknown planning provider profile") from None
        _validate_endpoint(profile, endpoint, allowed_origins, allow_local_http)
        if api_key is not None and (
            not api_key
            or len(api_key) > 8192
            or any(ord(character) < 33 or ord(character) > 126 for character in api_key)
        ):
            raise ValueError("Invalid configured planning credential")
        if profile != ProviderProfile.OLLAMA_CHAT and api_key is None:
            raise ValueError("Planning provider credential is not configured")
        if reasoning_effort is not None and (
            reasoning_effort not in _REASONING or profile not in RESPONSES_PROFILES
        ):
            raise ValueError("Reasoning configuration is unsupported by this planning profile")
        self.profile = profile
        self._endpoint = endpoint
        self._api_key = api_key
        self._reasoning_effort = reasoning_effort
        self._transport = transport

    @property
    def capabilities(self) -> ProviderCapabilities:
        # Use a complete response where streaming the schema or metering is unsupported.
        return ProviderCapabilities(
            native_streaming=self._endpoint
            not in {GROQ_CHAT_ENDPOINT, BEDROCK_LUNA_ENDPOINT, TOGETHER_CHAT_ENDPOINT}
        )

    def generate(
        self, request: ModelRequest, *, cancelled: CancelCheck | None = None
    ) -> ModelReply:
        return _sync(self.agenerate(request, cancelled=cancelled))

    async def agenerate(
        self, request: ModelRequest, *, cancelled: CancelCheck | None = None
    ) -> ModelReply:
        return await self._perform(request, cancelled=cancelled)

    def stream(
        self,
        request: ModelRequest,
        *,
        on_delta: DeltaCallback,
        cancelled: CancelCheck | None = None,
    ) -> ModelReply:
        return _sync(self.astream(request, on_delta=on_delta, cancelled=cancelled))

    async def astream(
        self,
        request: ModelRequest,
        *,
        on_delta: DeltaCallback,
        cancelled: CancelCheck | None = None,
    ) -> ModelReply:
        if not callable(on_delta):
            raise ProviderError("REQUEST_INVALID", usage_unknown=False)
        if not self.capabilities.native_streaming:
            reply = await self.agenerate(request, cancelled=cancelled)
            try:
                on_delta(reply.text)
            except Exception:
                raise ProviderError(
                    "CONSUMER_FAILED",
                    usage=reply.usage,
                    usage_unknown=not reply.usage.complete,
                    request_id=reply.request_id,
                ) from None
            return reply
        return await self._perform(request, cancelled=cancelled, on_delta=on_delta)

    async def _perform(
        self,
        request: ModelRequest,
        *,
        cancelled: CancelCheck | None,
        on_delta: DeltaCallback | None = None,
    ) -> ModelReply:
        content = request_body(
            self.profile,
            request,
            stream=on_delta is not None,
            reasoning_effort=self._reasoning_effort,
            endpoint=self._endpoint,
        )
        if _cancelled(cancelled):
            raise ProviderError("CANCELLED", usage_unknown=False)
        state = _Exchange()
        task = asyncio.create_task(self._exchange(request, content, state, on_delta))
        error: ProviderError | None = None
        try:
            async with asyncio.timeout(request.timeout_seconds):
                while not task.done():
                    await asyncio.wait({task}, timeout=0.05)
                    if task.done():
                        break
                    if _cancelled(cancelled):
                        raise ProviderError("CANCELLED", usage_unknown=state.dispatched)
                return await task
        except TimeoutError:
            error = ProviderError("TIMEOUT", retryable=True)
        except asyncio.CancelledError:
            error = ProviderError("CANCELLED")
        except ProviderError as failure:
            error = failure
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert error is not None
        raise ProviderError(
            error.code,
            retryable=error.retryable,
            status_code=error.status_code,
            usage=error.usage or state.usage,
            usage_unknown=error.usage_unknown if state.dispatched else False,
            request_id=error.request_id or state.request_id,
        ) from None

    def _headers(self, *, stream: bool = False) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        if self.profile == ProviderProfile.GEMINI_INTERACTIONS:
            assert self._api_key is not None
            headers["x-goog-api-key"] = self._api_key
        elif self.profile == ProviderProfile.AZURE_OPENAI_V1:
            assert self._api_key is not None
            headers["api-key"] = self._api_key
        elif self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if self.profile == ProviderProfile.ANTHROPIC_MESSAGES:
            headers["anthropic-version"] = "2026-10-21"
        if stream:
            headers["Accept"] = (
                "application/x-ndjson"
                if self.profile == ProviderProfile.OLLAMA_CHAT
                else "text/event-stream"
            )
        return headers

    async def _exchange(
        self,
        request: ModelRequest,
        content: bytes,
        state: _Exchange,
        on_delta: DeltaCallback | None,
    ) -> ModelReply:
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(request.timeout_seconds),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                state.dispatched = True
                async with client.stream(
                    "POST",
                    self._endpoint,
                    content=content,
                    headers=self._headers(stream=on_delta is not None),
                ) as response:
                    state.request_id = next(
                        (
                            selected
                            for header in ("x-request-id", "request-id", "x-ms-request-id")
                            if (selected := safe_request_id(response.headers.get(header)))
                        ),
                        None,
                    )
                    if response.headers.get("content-encoding", "identity").lower() not in {
                        "",
                        "identity",
                    }:
                        raise ProviderError("RESPONSE_INVALID")
                    declared = response.headers.get("content-length")
                    if declared is not None and (
                        not declared.isascii()
                        or not declared.isdecimal()
                        or len(declared) > 20
                        or int(declared) > MAX_RESPONSE_BYTES
                    ):
                        raise ProviderError("RESPONSE_LIMIT")
                    if response.status_code == 200 and on_delta is not None:
                        return await self._read_stream(response, state, on_delta)
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(chunks) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise ProviderError("RESPONSE_LIMIT")
                        chunks.extend(chunk)
                    if response.status_code != 200:
                        with suppress(ProviderError):
                            state.usage = response_usage(self.profile, decode_wire(bytes(chunks)))
                        raise _http_error(response.status_code, state)
                    media_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                    if media_type != "application/json" and not media_type.endswith("+json"):
                        raise ProviderError("RESPONSE_INVALID")
                    document = decode_wire(bytes(chunks))
                    state.usage = response_usage(self.profile, document)
                    return response_reply(self.profile, document, state.request_id)
        except httpx.TimeoutException:
            raise ProviderError("TIMEOUT", retryable=True) from None
        except httpx.HTTPError:
            raise ProviderError("PROVIDER_UNAVAILABLE", retryable=True) from None

    async def _read_stream(
        self, response: httpx.Response, state: _Exchange, on_delta: DeltaCallback
    ) -> ModelReply:
        ndjson = self.profile == ProviderProfile.OLLAMA_CHAT
        expected = "application/x-ndjson" if ndjson else "text/event-stream"
        if response.headers.get("content-type", "").split(";", 1)[0].lower() != expected:
            raise ProviderError("RESPONSE_INVALID")
        decoder = EventDecoder(ndjson=ndjson)
        assembly = StreamAssembly(self.profile, on_delta, state.request_id)
        count = 0
        try:
            async for chunk in response.aiter_bytes():
                count += len(chunk)
                if count > MAX_RESPONSE_BYTES:
                    raise ProviderError("RESPONSE_LIMIT")
                for event, value in decoder.feed(chunk):
                    assembly.accept(event, value)
                if assembly.completed:
                    return assembly.finish()
            for event, value in decoder.finish():
                assembly.accept(event, value)
            return assembly.finish()
        finally:
            state.usage = assembly.usage


def _http_error(status: int, state: _Exchange) -> ProviderError:
    if status == 429:
        code, retryable = "RATE_LIMITED", True
    elif status in {401, 403}:
        code, retryable = "AUTH_FAILED", False
    elif status == 408:
        code, retryable = "TIMEOUT", True
    elif status >= 500:
        code, retryable = "PROVIDER_UNAVAILABLE", True
    else:
        code, retryable = "REQUEST_REJECTED", False
    return ProviderError(
        code,
        retryable=retryable,
        status_code=status,
        usage=state.usage,
        usage_unknown=state.usage is None or not state.usage.complete,
        request_id=state.request_id,
    )
