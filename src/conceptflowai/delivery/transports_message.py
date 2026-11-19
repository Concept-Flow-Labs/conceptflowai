"""Bounded deterministic MIME from already approved bytes; no artifact fetching."""

from __future__ import annotations

import hashlib
import re
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime

from conceptflowai.delivery.mail_types import (
    MAX_MESSAGE_BYTES,
    MailAttachment,
    MailPayload,
    SendRequest,
)

_LOCAL_PART = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]+$")
_DOMAIN_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?$")
_MESSAGE_ID = re.compile(r"^<[A-Za-z0-9._+\-]{1,128}@[A-Za-z0-9.\-]{1,200}>$")
_EFFECT_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,255}$")
_CONTENT_TYPE = re.compile(r"^[a-z0-9][a-z0-9.+\-]{0,63}/[a-z0-9][a-z0-9.+\-]{0,63}$")


class MailValidationError(ValueError):
    def __init__(self, code: str = "MAIL_INPUT_INVALID") -> None:
        super().__init__(code)
        self.code = code


def validate_address(value: str) -> str:
    if not isinstance(value, str) or not 3 <= len(value) <= 254 or not value.isascii():
        raise MailValidationError("MAIL_ADDRESS_INVALID")
    if value.count("@") != 1:
        raise MailValidationError("MAIL_ADDRESS_INVALID")
    local, domain = value.split("@")
    if (
        not 1 <= len(local) <= 64
        or not _LOCAL_PART.fullmatch(local)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or not 1 <= len(domain) <= 253
        or not all(_DOMAIN_LABEL.fullmatch(label) for label in domain.split("."))
    ):
        raise MailValidationError("MAIL_ADDRESS_INVALID")
    return value


def _text(value: str, maximum: int) -> None:
    if not isinstance(value, str) or "\x00" in value:
        raise MailValidationError()
    try:
        if len(value.encode("utf-8", errors="strict")) > maximum:
            raise MailValidationError("MAIL_MESSAGE_LIMIT")
    except UnicodeError:
        raise MailValidationError() from None


def mime_message(request: SendRequest, sender: str) -> bytes:
    try:
        if (
            not isinstance(request, SendRequest)
            or not isinstance(request.payload, MailPayload)
            or not isinstance(request.effect_key, str)
            or not _EFFECT_KEY.fullmatch(request.effect_key)
            or type(request.timeout_seconds) not in {int, float}
            or not 1 <= request.timeout_seconds <= 60
        ):
            raise MailValidationError()
        payload = request.payload
        validate_address(payload.sender)
        validate_address(payload.recipient)
        if payload.sender != sender:
            raise MailValidationError("MAIL_SENDER_MISMATCH")
        _text(payload.subject, 2000)
        if len(payload.subject) > 500 or any(
            ord(character) < 32 or 127 <= ord(character) < 160 for character in payload.subject
        ):
            raise MailValidationError()
        _text(payload.text_body, 65_536)
        if payload.html_body is not None:
            _text(payload.html_body, 65_536)
        if (
            not isinstance(payload.message_id, str)
            or len(payload.message_id) > 255
            or not _MESSAGE_ID.fullmatch(payload.message_id)
            or payload.created_at.tzinfo is None
            or payload.created_at.utcoffset() is None
            or not isinstance(payload.attachments, tuple)
            or len(payload.attachments) > 10
        ):
            raise MailValidationError()
        message = EmailMessage(policy=SMTP)
        message["From"] = payload.sender
        message["To"] = payload.recipient
        message["Subject"] = payload.subject
        message["Message-ID"] = payload.message_id
        message["Date"] = format_datetime(payload.created_at)
        message.set_content(
            payload.text_body.encode("utf-8"),
            maintype="text",
            subtype="plain",
            cte="base64",
            params={"charset": "utf-8"},
        )
        if payload.html_body is not None:
            message.add_alternative(
                payload.html_body.encode("utf-8"),
                maintype="text",
                subtype="html",
                cte="base64",
                params={"charset": "utf-8"},
            )
            message.set_boundary(
                "cfa_alt_" + hashlib.sha256(request.effect_key.encode()).hexdigest()
            )
        total = 0
        for attachment in payload.attachments:
            if (
                not isinstance(attachment, MailAttachment)
                or not isinstance(attachment.content, bytes)
                or not isinstance(attachment.filename, str)
                or not 1 <= len(attachment.filename) <= 200
                or attachment.filename in {".", ".."}
                or any(
                    ord(character) < 32 or character in "/\\" for character in attachment.filename
                )
                or not isinstance(attachment.content_type, str)
                or not _CONTENT_TYPE.fullmatch(attachment.content_type)
            ):
                raise MailValidationError()
            _text(attachment.filename, 800)
            total += len(attachment.content)
            if total > MAX_MESSAGE_BYTES:
                raise MailValidationError("MAIL_MESSAGE_LIMIT")
            main_type, sub_type = attachment.content_type.split("/", 1)
            message.add_attachment(
                attachment.content,
                maintype=main_type,
                subtype=sub_type,
                filename=attachment.filename,
                cte="base64",
            )
        if payload.attachments:
            message.set_boundary(
                "cfa_mix_" + hashlib.sha256(request.effect_key.encode()).hexdigest()
            )
        encoded = message.as_bytes()
        if len(encoded) > MAX_MESSAGE_BYTES:
            raise MailValidationError("MAIL_MESSAGE_LIMIT")
        return encoded
    except (ValueError, TypeError, AttributeError, OverflowError) as error:
        if isinstance(error, MailValidationError):
            raise
        raise MailValidationError() from None
