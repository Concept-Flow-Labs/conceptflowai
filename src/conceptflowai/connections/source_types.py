"""Bounded immutable records for readonly IMAP source operations."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field, fields
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)


class SourceError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class SourceLimits:
    max_message_bytes: int = 26_214_400
    max_attachment_bytes: int = 26_214_400
    max_total_attachment_bytes: int = 26_214_400
    max_attachments: int = 20
    max_mime_parts: int = 100
    max_mime_depth: int = 8
    max_header_bytes: int = 65_536
    max_uid_window: int = 1000
    max_page_items: int = 100
    max_requests: int = 40
    max_wire_bytes: int = 67_108_864
    max_line_bytes: int = 65_536
    timeout_seconds: float = 30
    parser_memory_bytes: int = 536_870_912

    def __post_init__(self) -> None:
        ceilings = {
            "max_message_bytes": 26_214_400,
            "max_attachment_bytes": 26_214_400,
            "max_total_attachment_bytes": 26_214_400,
            "max_attachments": 20,
            "max_mime_parts": 100,
            "max_mime_depth": 8,
            "max_header_bytes": 65_536,
            "max_uid_window": 1000,
            "max_page_items": 100,
            "max_requests": 40,
            "max_wire_bytes": 67_108_864,
            "max_line_bytes": 65_536,
            "parser_memory_bytes": 536_870_912,
        }
        for name, ceiling in ceilings.items():
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError("Use bounded source limits")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, int | float)
            or not 0 < self.timeout_seconds <= 30
        ):
            raise ValueError("Use a bounded source deadline")

    def numeric_caps(self) -> dict[str, int | float]:
        return {item.name: getattr(self, item.name) for item in fields(self)}


class ImapSourcePolicy(BaseModel):
    """Trusted operator settings, never constructed from an unreviewed API body.

    EXAMINE/PEEK constrain this adapter's behavior, not the underlying OAuth
    grant. Gmail IMAP uses the broad mail.google.com scope; Microsoft IMAP has
    its separate IMAP.AccessAsUser.All grant. Neither is a narrow folder grant.
    Application resource authorization belongs to the parent credential broker.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    host: str = Field(min_length=1, max_length=253, strict=True, repr=False)
    port: int = Field(default=993, ge=1, le=65535, strict=True)
    folder: str = Field(min_length=1, max_length=255, strict=True, repr=False)
    account_identity: str = Field(min_length=1, max_length=200, strict=True, repr=False)
    username: str = Field(min_length=1, max_length=254, strict=True, repr=False)
    credential: SecretStr = Field(repr=False)
    auth: Literal["plain", "xoauth2"]
    allowed_servers: tuple[tuple[StrictStr, StrictInt], ...] = Field(
        min_length=1, max_length=20, repr=False
    )
    local_fixture: bool = Field(default=False, strict=True)
    policy_version: str = Field(default="imap-readonly-v1", min_length=1, max_length=100)

    @field_validator("folder", "account_identity", "username", "host", "policy_version")
    @classmethod
    def no_controls(cls, value: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Use plain bounded operator metadata")
        return value

    @model_validator(mode="after")
    def approved(self) -> ImapSourcePolicy:
        if (self.host, self.port) not in self.allowed_servers or len(self.allowed_servers) > 20:
            raise ValueError("Choose an exact approved IMAP server")
        try:
            address = ipaddress.ip_address(self.host)
        except ValueError:
            address = None
        if (
            not self.host.isascii()
            or self.host != self.host.lower()
            or self.host.startswith(".")
            or self.host.endswith(".")
            or (address is None and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", self.host) is None)
            or (address is not None and self.host != address.compressed)
        ):
            raise ValueError("Use a canonical approved hostname")
        local = self.host == "localhost" or address is not None and address.is_loopback
        if local and not self.local_fixture:
            raise ValueError("Loopback requires the explicit local fixture policy")
        if self.local_fixture and not local:
            raise ValueError("Local fixture policy is limited to literal loopback or localhost")
        if address is not None and not address.is_global and not local:
            raise ValueError("Private IMAP servers require a separate deployment policy")
        secret = self.credential.get_secret_value()
        if (
            not secret
            or len(secret) > 65_536
            or any(char in secret for char in ("\x00", "\r", "\n", "\x01"))
        ):
            raise ValueError("Use a bounded IMAP credential")
        return self


def _identity(value: str) -> None:
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Use a source identity hash")


def _uid(value: int, *, allow_next: bool = False) -> None:
    if type(value) is not int or not 1 <= value <= 4_294_967_295 + int(allow_next):
        raise ValueError("Use a valid IMAP UID")


@dataclass(frozen=True)
class SourceCursor:
    source_identity: str
    uidvalidity: int
    next_uid: int
    scan_upper_uid: int | None = None

    def __post_init__(self) -> None:
        _identity(self.source_identity)
        _uid(self.uidvalidity)
        _uid(self.next_uid, allow_next=True)
        if self.scan_upper_uid is not None:
            _uid(self.scan_upper_uid)
            if self.scan_upper_uid < self.next_uid:
                raise ValueError("Use an unfinished scan upper bound")


@dataclass(frozen=True)
class SourceItem:
    source_identity: str
    uidvalidity: int
    uid: int
    size_bytes: int

    def __post_init__(self) -> None:
        _identity(self.source_identity)
        _uid(self.uidvalidity)
        _uid(self.uid)
        if type(self.size_bytes) is not int or not 0 <= self.size_bytes <= 26_214_400:
            raise ValueError("Use a bounded message size")


@dataclass(frozen=True)
class SourcePage:
    items: tuple[SourceItem, ...]
    next_cursor: SourceCursor
    scan_upper_uid: int


@dataclass(frozen=True)
class SourceReceipt:
    source_identity: str
    account_identity: str = field(repr=False)
    folder: str = field(repr=False)
    uidvalidity: int
    uid: int
    part: str
    sha256: str
    size_bytes: int
    provider: str = "imap"


@dataclass(frozen=True)
class SourceAttachment:
    filename: str = field(repr=False)
    media_type: str
    data: bytes = field(repr=False)
    receipt: SourceReceipt
