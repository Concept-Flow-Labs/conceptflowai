"""Email submission contracts, independent of approvals and durable effects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

MAX_MESSAGE_BYTES = 1_048_576
MAX_MAIL_RESPONSE_BYTES = 65_536
MAX_MAIL_REQUEST_BYTES = 2_097_152


class MailProfile(StrEnum):
    RESEND = "resend"
    POSTMARK = "postmark"
    SENDGRID = "sendgrid"
    MAILGUN = "mailgun"
    SES_V2 = "ses_v2"
    GMAIL = "gmail"
    GRAPH = "graph"
    SMTP = "smtp"


class DeliveryOutcome(StrEnum):
    ACCEPTED = "accepted"
    NOT_ACCEPTED = "not_accepted"
    INDETERMINATE = "indeterminate"


@dataclass(frozen=True)
class MailAttachment:
    filename: str = field(repr=False)
    content_type: str
    content: bytes = field(repr=False)


@dataclass(frozen=True)
class MailPayload:
    sender: str = field(repr=False)
    recipient: str = field(repr=False)
    subject: str = field(repr=False)
    text_body: str = field(repr=False)
    message_id: str
    created_at: datetime
    html_body: str | None = field(default=None, repr=False)
    attachments: tuple[MailAttachment, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class SendRequest:
    payload: MailPayload = field(repr=False)
    effect_key: str
    timeout_seconds: float = 60


@dataclass(frozen=True)
class DeliveryReceipt:
    """Accepted means submission accepted, never confirmed recipient delivery."""

    outcome: DeliveryOutcome
    code: str | None = None
    provider_message_id: str | None = None
    request_id: str | None = None
    status_code: int | None = None
    retryable: bool = False


@dataclass(frozen=True)
class TransportCapabilities:
    idempotency_retention_seconds: int | None = None
    attachments: bool = True
    html: bool = True


class MailTransport(Protocol):
    @property
    def capabilities(self) -> TransportCapabilities: ...

    def send(
        self, request: SendRequest, *, cancelled: Callable[[], bool] | None = None
    ) -> DeliveryReceipt: ...
