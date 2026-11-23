"""Credential-free adapter plans and bounded, safe connector results."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

MAX_JSON_BYTES = 262_144
MAX_BINARY_BYTES = 98_304
MAX_CURSOR_LENGTH = 4096


class ConnectorError(RuntimeError):
    """A fixed public failure; provider text, URLs and credentials are not messages."""

    def __init__(
        self,
        code: str,
        *,
        outcome_unknown: bool = False,
        retry_after_seconds: int | None = None,
        retryable: bool = False,
    ) -> None:
        self.code = code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) else "CONNECTOR_FAILED"
        self.outcome_unknown = bool(outcome_unknown)
        self.retryable = bool(retryable)
        self.retry_after_seconds = (
            retry_after_seconds
            if type(retry_after_seconds) is int and 0 <= retry_after_seconds <= 86_400
            else None
        )
        super().__init__("The connector operation could not complete safely.")


@dataclass(frozen=True)
class RequestPlan:
    """An adapter's relative request; the broker supplies origin and credentials."""

    method: str
    path: str = field(repr=False)
    query: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    json_body: Any = field(default=None, repr=False)
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    body_bytes: bytes | None = field(default=None, repr=False)
    response_kind: Literal["json", "binary", "status"] = "json"
    allow_download_redirect: bool = False


@dataclass(frozen=True)
class Response:
    """Trusted transport result; headers remain available for provider pagination."""

    value: Any = field(repr=False)
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    status_code: int = 200
    request_count: int = 1


TransportResponse = Response


@dataclass(frozen=True)
class AdapterResult:
    """One explicit page/result, never implicit traversal or a hidden retry."""

    value: Any = field(repr=False)
    request_count: int = 1
    next_cursor: str | None = field(default=None, repr=False)
    has_more: bool = False
