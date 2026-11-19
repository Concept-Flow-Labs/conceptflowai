"""Parent-only, short-lived read authority around an explicit IMAP transport.

The checkpoint callback must consult durable current grants and the import-job
fence. A transport receipt never authorizes artifact publication; the persistence
layer must validate the same fence again in its final transaction.
"""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal, TypeVar
from uuid import UUID

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE
from conceptflowai.connections.configuration import ImapConnectionPolicy
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.source_types import (
    SourceAttachment,
    SourceCursor,
    SourceError,
    SourceItem,
    SourcePage,
)

_Result = TypeVar("_Result")


@dataclass(frozen=True)
class SourceAuthority:
    """Durable issuer must cap expiry by job, grant and credential deadlines."""

    workspace_id: UUID
    actor_user_id: UUID
    connection_id: UUID
    collection_id: UUID
    collection_policy_hash: str
    job_id: UUID
    lease_token: UUID = field(repr=False)
    policy_hash: str
    source_identity: str
    connection_version: int
    revocation_generation: int
    credential_version: int
    expires_at: datetime
    active: bool
    role: str
    mode: Literal["bootstrap", "import"] = "import"
    max_messages: int = 5
    max_bytes: int = 26_214_400
    page_available: bool = True
    inflight_uid: int | None = None
    uidvalidity: int | None = None

    def __post_init__(self) -> None:
        if (
            any(
                not isinstance(value, UUID)
                for value in (
                    self.workspace_id,
                    self.actor_user_id,
                    self.connection_id,
                    self.collection_id,
                    self.job_id,
                    self.lease_token,
                )
            )
            or any(
                not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
                for value in (self.collection_policy_hash, self.policy_hash, self.source_identity)
            )
            or not isinstance(self.expires_at, datetime)
            or self.expires_at.utcoffset() is None
            or type(self.active) is not bool
            or self.mode not in {"bootstrap", "import"}
            or type(self.max_messages) is not int
            or not 0 <= self.max_messages <= 5
            or type(self.max_bytes) is not int
            or not 0 <= self.max_bytes <= 26_214_400
            or type(self.page_available) is not bool
            or any(
                value is not None and (type(value) is not int or not 1 <= value <= 4_294_967_295)
                for value in (self.inflight_uid, self.uidvalidity)
            )
        ):
            raise ValueError("Use a typed, scoped source authority")


class ImapReadBroker:
    def __init__(
        self,
        policy: ImapConnectionPolicy,
        authority: SourceAuthority,
        checkpoint: Callable[[], SourceAuthority | None],
        *,
        transport: ImapSource | None = None,
        clock: Callable[[], datetime] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.policy, self.authority, self.checkpoint = policy, authority, checkpoint
        self.transport = transport or ImapSource(policy.source, policy.source_limits())
        self.clock = clock or (lambda: datetime.now(UTC))
        self.cancelled = cancelled
        self._page_calls = self._read_attempts = self._received_bytes = 0

    @property
    def _max_messages(self) -> int:
        return min(self.policy.max_messages_per_import, self.authority.max_messages)

    @property
    def _max_bytes(self) -> int:
        return min(self.policy.max_import_bytes, self.authority.max_bytes)

    def _time(self) -> datetime:
        now = self.clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise SourceError("SOURCE_AUTHORIZATION_UNAVAILABLE")
        return now.astimezone(UTC)

    def _check(self) -> None:
        expected = self.authority
        now = self._time()
        if (
            expected.expires_at.utcoffset() is None
            or now >= expected.expires_at
            or (expected.expires_at - now).total_seconds() > 60
        ):
            raise SourceError("SOURCE_LEASE_EXPIRED")
        try:
            current = self.checkpoint()
        except Exception:
            raise SourceError("SOURCE_AUTHORIZATION_UNAVAILABLE") from None
        if (
            current is None
            or replace(current, expires_at=expected.expires_at) != expected
            or current.expires_at < expected.expires_at
            or (current.expires_at - now).total_seconds() > 60
            or current.active is not True
            or current.role not in {"owner", "admin", "builder"}
            or current.workspace_id != self.policy.workspace_id
            or current.actor_user_id != self.policy.owner_user_id
            or current.policy_hash != self.policy.binding_hash()
            or current.credential_version != self.policy.credential_version
            or current.source_identity != self.transport.source_identity
            or any(
                type(value) is not int or value < 1
                for value in (
                    current.connection_version,
                    current.revocation_generation,
                    current.credential_version,
                )
            )
        ):
            raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
        if self._cancelled():
            raise SourceError("SOURCE_CANCELLED")

    def _cancelled(self) -> bool:
        if self._time() >= self.authority.expires_at:
            return True
        try:
            return self.cancelled is not None and self.cancelled()
        except Exception:
            return True

    def _invoke(self, action: Callable[[], _Result]) -> _Result:
        self._check()
        result = action()
        # Revocation/account change during IO discards the result before callers
        # can stage or publish bytes. It never triggers another provider request.
        self._check()
        return result

    def list_page(
        self, cursor: SourceCursor | None = None, *, limit: int | None = None
    ) -> SourcePage:
        if self.authority.mode != "import" or self.authority.inflight_uid is not None:
            raise SourceError("SOURCE_ACTION_FORBIDDEN")
        limit = self._max_messages if limit is None else limit
        if type(limit) is not int or not 1 <= limit <= self._max_messages:
            raise SourceError("SOURCE_PROVIDER_LIMIT")
        if cursor is not None and cursor.source_identity != self.authority.source_identity:
            raise SourceError("SOURCE_RECEIPT_INVALID")

        def fetch() -> SourcePage:
            if self._page_calls >= 1 or not self.authority.page_available:
                raise SourceError("SOURCE_PROVIDER_LIMIT")
            self._page_calls += 1
            return self.transport.list_page(cursor, limit=limit, cancelled=self._cancelled)

        result = self._invoke(fetch)
        if (
            result.next_cursor.source_identity != self.authority.source_identity
            or len(result.items) > limit
            or any(item.source_identity != self.authority.source_identity for item in result.items)
            or any(
                item.uidvalidity != result.next_cursor.uidvalidity
                or item.uid > result.scan_upper_uid
                for item in result.items
            )
            or [item.uid for item in result.items] != sorted({item.uid for item in result.items})
        ):
            raise SourceError("SOURCE_RECEIPT_INVALID")
        return result

    def capture_cursor(self) -> SourceCursor:
        if self.authority.mode != "bootstrap":
            raise SourceError("SOURCE_ACTION_FORBIDDEN")

        def capture() -> SourceCursor:
            if self._page_calls >= 1 or not self.authority.page_available:
                raise SourceError("SOURCE_PROVIDER_LIMIT")
            self._page_calls += 1
            return self.transport.capture_cursor(cancelled=self._cancelled)

        result = self._invoke(capture)
        if result.source_identity != self.authority.source_identity:
            raise SourceError("SOURCE_RECEIPT_INVALID")
        return result

    def read_item(self, item: SourceItem) -> tuple[SourceAttachment, ...]:
        if self.authority.mode != "import":
            raise SourceError("SOURCE_ACTION_FORBIDDEN")
        if item.source_identity != self.authority.source_identity:
            raise SourceError("SOURCE_RECEIPT_INVALID")
        if (
            self.authority.inflight_uid != item.uid
            or self.authority.uidvalidity != item.uidvalidity
        ):
            raise SourceError("SOURCE_ACTION_FORBIDDEN")

        def fetch() -> tuple[SourceAttachment, ...]:
            if (
                self._read_attempts >= min(1, self._max_messages)
                or self._received_bytes >= self._max_bytes
            ):
                raise SourceError("SOURCE_PROVIDER_LIMIT")
            self._read_attempts += 1
            return self.transport.read_item(item, cancelled=self._cancelled)

        result = self._invoke(fetch)
        caps = self.policy.source_limits()
        self._received_bytes += sum(len(part.data) for part in result)
        if (
            len(result) > caps.max_attachments
            or self._received_bytes > self._max_bytes
            or len({part.receipt.part for part in result}) != len(result)
        ):
            raise SourceError("SOURCE_PROVIDER_LIMIT")
        for attachment in result:
            receipt = attachment.receipt
            suffix = {CSV_MEDIA_TYPE: ".csv", XLSX_MEDIA_TYPE: ".xlsx"}.get(attachment.media_type)
            if (
                receipt.provider != "imap"
                or receipt.source_identity != item.source_identity
                or receipt.uid != item.uid
                or receipt.uidvalidity != item.uidvalidity
                or receipt.account_identity != self.policy.source.account_identity
                or receipt.folder != self.policy.source.folder
                or receipt.size_bytes != len(attachment.data)
                or not 0 < receipt.size_bytes <= caps.max_attachment_bytes
                or receipt.sha256 != hashlib.sha256(attachment.data).hexdigest()
                or suffix is None
                or not attachment.filename.lower().endswith(suffix)
                or any(char in attachment.filename for char in ("/", "\\", "\x00", "\r", "\n"))
            ):
                raise SourceError("SOURCE_RECEIPT_INVALID")
        return result
