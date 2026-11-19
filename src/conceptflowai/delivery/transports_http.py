"""Explicit send-only HTTP profiles; no retries, OAuth refresh or mailbox access.

Official wire references (verified November 2026):
https://resend.com/docs/api-reference/emails/send-email
https://raw.githubusercontent.com/resend/resend-openapi/main/resend.yaml
https://resend.com/docs/dashboard/emails/idempotency-keys
https://www.postmarkapp.com/developer/api/email-api
https://www.twilio.com/docs/sendgrid/api-reference/mail-send/mail-send
https://documentation.mailgun.com/docs/mailgun/api-reference/send/mailgun/messages/post-v3--domain-name--messages
https://docs.aws.amazon.com/ses/latest/APIReference-V2/API_SendEmail.html
https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send
https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections.abc import Callable
from contextlib import suppress
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from conceptflowai.delivery.mail_types import (
    MAX_MAIL_REQUEST_BYTES,
    MAX_MAIL_RESPONSE_BYTES,
    DeliveryOutcome,
    DeliveryReceipt,
    MailProfile,
    SendRequest,
    TransportCapabilities,
)
from conceptflowai.delivery.transports_common import (
    SendState,
    bounded_send,
    safe_identifier,
    sync_send,
    uncertain,
)
from conceptflowai.delivery.transports_message import (
    MailValidationError,
    mime_message,
    validate_address,
)

_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?$")
_ACCOUNT = re.compile(r"^[A-Za-z0-9._@+\-]{1,254}$")
_REGION = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-[1-9][0-9]?$")


def _origin(value: str, *, origin_only: bool = False) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port if parsed.port is not None else 443
        if (
            not isinstance(value, str)
            or len(value) > 2048
            or any(ord(character) < 33 or ord(character) > 126 for character in value)
            or parsed.scheme != "https"
            or not host
            or not _HOST.fullmatch(host)
            or port != 443
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (origin_only and parsed.path not in {"", "/"})
        ):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid configured email destination") from None
    return parsed.scheme, host, port


def _endpoint(
    profile: MailProfile, endpoint: str, origins: tuple[str, ...], region: str | None
) -> None:
    selected = _origin(endpoint)
    if (
        not origins
        or len(origins) > 20
        or selected not in {_origin(value, origin_only=True) for value in origins}
    ):
        raise ValueError("Email destination must match an explicit operator origin")
    _, host, _ = selected
    path = urlsplit(endpoint).path
    exact = {
        MailProfile.RESEND: ({"api.resend.com"}, "/emails"),
        MailProfile.POSTMARK: ({"api.postmarkapp.com"}, "/email"),
        MailProfile.SENDGRID: ({"api.sendgrid.com", "api.eu.sendgrid.com"}, "/v3/mail/send"),
    }
    if profile in exact:
        hosts, expected = exact[profile]
        valid = host in hosts and path == expected
    elif profile == MailProfile.MAILGUN:
        parts = path.split("/")
        valid = (
            host in {"api.mailgun.net", "api.eu.mailgun.net", "api.au.mailgun.net"}
            and len(parts) == 4
            and parts[1] == "v3"
            and parts[3] == "messages"
            and bool(_HOST.fullmatch(parts[2]))
        )
    elif profile == MailProfile.SES_V2:
        valid = bool(
            region
            and _REGION.fullmatch(region)
            and host == f"email.{region}.amazonaws.com"
            and path == "/v2/email/outbound-emails"
        )
    elif profile == MailProfile.GMAIL:
        parts = path.split("/")
        valid = (
            host == "gmail.googleapis.com"
            and len(parts) == 7
            and parts[1:4] == ["gmail", "v1", "users"]
            and bool(_ACCOUNT.fullmatch(unquote(parts[4])))
            and parts[5:] == ["messages", "send"]
        )
    elif profile == MailProfile.GRAPH:
        parts = path.split("/")
        valid = host == "graph.microsoft.com" and (
            path == "/v1.0/me/sendMail"
            or (
                len(parts) == 5
                and parts[1:3] == ["v1.0", "users"]
                and bool(_ACCOUNT.fullmatch(unquote(parts[3])))
                and parts[4] == "sendMail"
            )
        )
    else:
        valid = False
    if not valid or "\\" in endpoint:
        raise ValueError("Email profile requires its documented endpoint and explicit account")


def _secret(value: str | None, *, required: bool = True) -> bool:
    return (
        value is None
        and not required
        or (
            isinstance(value, str)
            and 1 <= len(value) <= 16_384
            and all(32 < ord(character) < 127 for character in value)
        )
    )


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise ValueError


def _decode(data: bytes) -> dict[str, Any]:
    value = json.loads(
        data.decode("utf-8", errors="strict"), object_pairs_hook=_pairs, parse_constant=_constant
    )
    if not isinstance(value, dict):
        raise ValueError
    pending = [(value, 0)]
    count = 0
    while pending:
        item, depth = pending.pop()
        count += 1
        if depth > 32 or count > 8192:
            raise ValueError
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError
        if isinstance(item, str):
            item.encode("utf-8", errors="strict")
        elif isinstance(item, dict):
            for key, child in item.items():
                key.encode("utf-8", errors="strict")
                pending.append((child, depth + 1))
        elif isinstance(item, list):
            pending.extend((child, depth + 1) for child in item)
    return value


def _multipart(request: SendRequest, fields: dict[str, str]) -> tuple[bytes, str]:
    boundary = "cfa_" + hashlib.sha256(request.effect_key.encode()).hexdigest()
    encoded_boundary = boundary.encode()
    parts: list[bytes] = []
    for name, value in fields.items():
        data = value.encode("utf-8")
        if encoded_boundary in data:
            raise MailValidationError()
        parts.append(
            b"--"
            + encoded_boundary
            + b'\r\nContent-Disposition: form-data; name="'
            + name.encode()
            + b'"\r\n\r\n'
            + data
            + b"\r\n"
        )
    for attachment in request.payload.attachments:
        if encoded_boundary in attachment.content:
            raise MailValidationError()
        filename = attachment.filename.replace('"', '\\"').encode("utf-8")
        parts.append(
            b"--"
            + encoded_boundary
            + b'\r\nContent-Disposition: form-data; name="attachment"; filename="'
            + filename
            + b'"\r\nContent-Type: '
            + attachment.content_type.encode()
            + b"\r\n\r\n"
            + attachment.content
            + b"\r\n"
        )
    parts.append(b"--" + encoded_boundary + b"--\r\n")
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


class HttpMailTransport:
    def __init__(
        self,
        profile: MailProfile,
        *,
        endpoint: str,
        sender: str,
        allowed_origins: tuple[str, ...],
        api_key: str | None = None,
        aws_access_key: str | None = None,
        aws_secret_key: str | None = None,
        aws_session_token: str | None = None,
        aws_region: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        try:
            profile = MailProfile(profile)
            validate_address(sender)
        except (ValueError, TypeError):
            raise ValueError("Invalid configured email profile or sender") from None
        _endpoint(profile, endpoint, allowed_origins, aws_region)
        if profile == MailProfile.SES_V2:
            if not all(
                (
                    _secret(aws_access_key),
                    _secret(aws_secret_key),
                    _secret(aws_session_token, required=False),
                )
            ):
                raise ValueError("Configure explicit AWS email credentials")
            if api_key is not None:
                raise ValueError("AWS email profile requires its explicit signing credentials")
        elif not _secret(api_key) or any(
            value is not None
            for value in (aws_access_key, aws_secret_key, aws_session_token, aws_region)
        ):
            raise ValueError("Configure only the selected email profile's credential")
        self.profile = profile
        self._endpoint, self._sender, self._api_key = endpoint, sender, api_key
        self._aws_access_key, self._aws_secret_key = aws_access_key, aws_secret_key
        self._aws_session_token, self._aws_region = aws_session_token, aws_region
        self._transport = transport

    @property
    def capabilities(self) -> TransportCapabilities:
        return TransportCapabilities(
            idempotency_retention_seconds=86_400 if self.profile == MailProfile.RESEND else None
        )

    def send(
        self, request: SendRequest, *, cancelled: Callable[[], bool] | None = None
    ) -> DeliveryReceipt:
        return sync_send(self.asend(request, cancelled=cancelled))

    async def asend(
        self, request: SendRequest, *, cancelled: Callable[[], bool] | None = None
    ) -> DeliveryReceipt:
        try:
            mime = mime_message(request, self._sender)
            body, headers = self._wire(request, mime)
            if len(body) > MAX_MAIL_REQUEST_BYTES:
                raise MailValidationError("MAIL_MESSAGE_LIMIT")
        except MailValidationError as error:
            return DeliveryReceipt(DeliveryOutcome.NOT_ACCEPTED, code=error.code)
        state = SendState()
        return await bounded_send(
            self._exchange(request, body, headers, state),
            state=state,
            timeout_seconds=request.timeout_seconds,
            cancelled=cancelled,
        )

    def _wire(self, request: SendRequest, mime: bytes) -> tuple[bytes, dict[str, str]]:
        payload = request.payload
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        body: dict[str, Any]
        if self.profile == MailProfile.RESEND:
            body = {
                "from": payload.sender,
                "to": [payload.recipient],
                "subject": payload.subject,
                "text": payload.text_body,
                "headers": {"Message-ID": payload.message_id},
            }
            if payload.html_body is not None:
                body["html"] = payload.html_body
            if payload.attachments:
                body["attachments"] = [
                    {
                        "filename": part.filename,
                        "content": base64.b64encode(part.content).decode("ascii"),
                        "content_type": part.content_type,
                    }
                    for part in payload.attachments
                ]
            headers["Idempotency-Key"] = request.effect_key
        elif self.profile == MailProfile.POSTMARK:
            body = {
                "From": payload.sender,
                "To": payload.recipient,
                "Subject": payload.subject,
                "TextBody": payload.text_body,
                "TrackOpens": False,
                "TrackLinks": "None",
                "Headers": [{"Name": "Message-ID", "Value": payload.message_id}],
            }
            if payload.html_body is not None:
                body["HtmlBody"] = payload.html_body
            if payload.attachments:
                body["Attachments"] = [
                    {
                        "Name": part.filename,
                        "Content": base64.b64encode(part.content).decode("ascii"),
                        "ContentType": part.content_type,
                    }
                    for part in payload.attachments
                ]
        elif self.profile == MailProfile.SENDGRID:
            content = [{"type": "text/plain", "value": payload.text_body}]
            if payload.html_body is not None:
                content.append({"type": "text/html", "value": payload.html_body})
            body = {
                "from": {"email": payload.sender},
                "personalizations": [{"to": [{"email": payload.recipient}]}],
                "subject": payload.subject,
                "content": content,
                "headers": {"Message-ID": payload.message_id},
                "tracking_settings": {
                    "click_tracking": {"enable": False, "enable_text": False},
                    "open_tracking": {"enable": False},
                },
            }
            if payload.attachments:
                body["attachments"] = [
                    {
                        "filename": part.filename,
                        "content": base64.b64encode(part.content).decode("ascii"),
                        "type": part.content_type,
                        "disposition": "attachment",
                    }
                    for part in payload.attachments
                ]
        elif self.profile == MailProfile.MAILGUN:
            fields = {
                "from": payload.sender,
                "to": payload.recipient,
                "subject": payload.subject,
                "text": payload.text_body,
                "h:Message-Id": payload.message_id,
                "o:tracking": "no",
                "o:tracking-clicks": "no",
                "o:tracking-opens": "no",
            }
            if payload.html_body is not None:
                fields["html"] = payload.html_body
            if payload.attachments:
                encoded, content_type = _multipart(request, fields)
            else:
                encoded, content_type = (
                    urlencode(fields).encode(),
                    "application/x-www-form-urlencoded",
                )
            headers["Content-Type"] = content_type
            assert self._api_key is not None
            headers["Authorization"] = "Basic " + base64.b64encode(
                ("api:" + self._api_key).encode()
            ).decode("ascii")
            return encoded, headers
        elif self.profile == MailProfile.SES_V2:
            body = {
                "FromEmailAddress": payload.sender,
                "Destination": {"ToAddresses": [payload.recipient]},
                "Content": {"Raw": {"Data": base64.b64encode(mime).decode("ascii")}},
            }
        elif self.profile == MailProfile.GMAIL:
            body = {"raw": base64.urlsafe_b64encode(mime).decode("ascii").rstrip("=")}
        else:
            headers["Content-Type"] = "text/plain"
            assert self._api_key is not None
            headers["Authorization"] = "Bearer " + self._api_key
            return base64.b64encode(mime), headers
        encoded = json.dumps(
            body, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        if self.profile == MailProfile.SES_V2:
            assert self._aws_access_key is not None and self._aws_secret_key is not None
            assert self._aws_region is not None
            credentials = Credentials(
                self._aws_access_key, self._aws_secret_key, self._aws_session_token
            )
            signed = AWSRequest(method="POST", url=self._endpoint, data=encoded, headers=headers)
            SigV4Auth(credentials, "ses", self._aws_region).add_auth(signed)
            headers = dict(signed.headers.items())
        elif self.profile == MailProfile.POSTMARK:
            assert self._api_key is not None
            headers["X-Postmark-Server-Token"] = self._api_key
        else:
            assert self._api_key is not None
            headers["Authorization"] = "Bearer " + self._api_key
        return encoded, headers

    async def _exchange(
        self, request: SendRequest, body: bytes, headers: dict[str, str], state: SendState
    ) -> DeliveryReceipt:
        try:
            async with httpx.AsyncClient(
                timeout=request.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                state.possible_commit = True
                async with client.stream(
                    "POST", self._endpoint, content=body, headers=headers
                ) as response:
                    request_id = next(
                        (
                            item
                            for name in ("x-request-id", "request-id", "x-amzn-requestid")
                            if (item := safe_identifier(response.headers.get(name)))
                        ),
                        None,
                    )
                    if response.status_code == 202 and self.profile in {
                        MailProfile.SENDGRID,
                        MailProfile.GRAPH,
                    }:
                        state.receipt = DeliveryReceipt(
                            DeliveryOutcome.ACCEPTED,
                            provider_message_id=safe_identifier(
                                response.headers.get("x-message-id")
                            ),
                            request_id=request_id,
                            status_code=202,
                        )
                        return state.receipt
                    if response.headers.get("content-encoding", "identity").lower() not in {
                        "",
                        "identity",
                    }:
                        return uncertain(state, "MAIL_RESPONSE_INVALID")
                    declared = response.headers.get("content-length")
                    if declared is not None and (
                        not declared.isascii()
                        or not declared.isdecimal()
                        or len(declared) > 20
                        or int(declared) > MAX_MAIL_RESPONSE_BYTES
                    ):
                        return uncertain(state, "MAIL_RESPONSE_LIMIT")
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(chunks) + len(chunk) > MAX_MAIL_RESPONSE_BYTES:
                            return uncertain(state, "MAIL_RESPONSE_LIMIT")
                        chunks.extend(chunk)
                    state.receipt = self._receipt(
                        response.status_code,
                        bytes(chunks),
                        request_id,
                        response.headers.get("content-type", ""),
                    )
                    return state.receipt
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if state.receipt is not None:
                return state.receipt
            return DeliveryReceipt(
                DeliveryOutcome.NOT_ACCEPTED, code="MAIL_CONNECT_FAILED", retryable=True
            )
        except httpx.TimeoutException:
            return uncertain(state, "MAIL_TIMEOUT")
        except httpx.HTTPError:
            return uncertain(state, "MAIL_TRANSPORT_FAILED")

    def _receipt(
        self, status: int, data: bytes, request_id: str | None, media_type: str
    ) -> DeliveryReceipt:
        document: dict[str, Any] | None = None
        with suppress(ValueError, TypeError, UnicodeError, RecursionError):
            document = _decode(data)
        if status == 409 and self.profile == MailProfile.RESEND and document is not None:
            if document.get("name") == "invalid_idempotent_request":
                return DeliveryReceipt(
                    DeliveryOutcome.NOT_ACCEPTED,
                    code="MAIL_IDEMPOTENCY_CONFLICT",
                    status_code=status,
                    request_id=request_id,
                )
            return DeliveryReceipt(
                DeliveryOutcome.INDETERMINATE,
                code="MAIL_IDEMPOTENCY_PENDING",
                status_code=status,
                request_id=request_id,
            )
        if status in {400, 401, 403, 404, 405, 406, 410, 413, 415, 422, 429}:
            return DeliveryReceipt(
                DeliveryOutcome.NOT_ACCEPTED,
                code="MAIL_RATE_LIMITED"
                if status == 429
                else "MAIL_AUTH_FAILED"
                if status in {401, 403}
                else "MAIL_REJECTED",
                request_id=request_id,
                status_code=status,
                retryable=status == 429,
            )
        if status != 200 or document is None:
            return DeliveryReceipt(
                DeliveryOutcome.INDETERMINATE,
                code="MAIL_RESPONSE_INVALID" if status == 200 else "MAIL_STATUS_UNCERTAIN",
                request_id=request_id,
                status_code=status,
            )
        media_type = media_type.split(";", 1)[0].lower()
        if media_type != "application/json" and not media_type.endswith("+json"):
            return DeliveryReceipt(
                DeliveryOutcome.INDETERMINATE, code="MAIL_RESPONSE_INVALID", status_code=status
            )
        if self.profile == MailProfile.POSTMARK:
            error = document.get("ErrorCode")
            if type(error) is not int:
                message_id = None
            elif error in {
                10,
                300,
                402,
                403,
                406,
                410,
                411,
                412,
                413,
                422,
                1235,
                1236,
                1480,
            } and not document.get("MessageID"):
                return DeliveryReceipt(
                    DeliveryOutcome.NOT_ACCEPTED,
                    code="MAIL_REJECTED",
                    request_id=request_id,
                    status_code=status,
                )
            elif error == 0:
                message_id = safe_identifier(document.get("MessageID"))
            else:
                message_id = None
        else:
            field = "MessageId" if self.profile == MailProfile.SES_V2 else "id"
            message_id = safe_identifier(document.get(field))
        return DeliveryReceipt(
            DeliveryOutcome.ACCEPTED if message_id else DeliveryOutcome.INDETERMINATE,
            code=None if message_id else "MAIL_RESPONSE_INVALID",
            provider_message_id=message_id,
            request_id=request_id,
            status_code=status,
        )
