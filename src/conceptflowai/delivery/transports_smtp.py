"""TLS-only SMTP submission with bounded replies and explicit SASL mechanisms.

RFC 5321 final DATA replies establish acceptance; Message-ID is only tracing.
RFC 3207 requires discarding pre-TLS capabilities and issuing EHLO again.
XOAUTH2 follows Google and Microsoft documented SMTP SASL initial responses.
"""

from __future__ import annotations

import asyncio
import base64
import re
import ssl
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from conceptflowai.delivery.mail_types import (
    DeliveryOutcome,
    DeliveryReceipt,
    SendRequest,
    TransportCapabilities,
)
from conceptflowai.delivery.transports_common import SendState, bounded_send, sync_send, uncertain
from conceptflowai.delivery.transports_message import (
    MailValidationError,
    mime_message,
    validate_address,
)

_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?$")


class _ProtocolError(Exception):
    pass


class _Rejected(Exception):
    def __init__(self, code: int, *, auth: bool = False) -> None:
        self.code, self.auth = code, auth


@dataclass(frozen=True)
class _Reply:
    code: int
    lines: tuple[bytes, ...]


async def _reply(reader: asyncio.StreamReader) -> _Reply:
    code: int | None = None
    lines: list[bytes] = []
    size = 0
    for _ in range(64):
        try:
            line = await reader.readline()
        except (ValueError, asyncio.LimitOverrunError):
            raise _ProtocolError from None
        size += len(line)
        if len(line) < 6 or len(line) > 8192 or size > 65_536 or not line.endswith(b"\r\n"):
            raise _ProtocolError
        if not line[:3].isdigit() or line[3:4] not in {b"-", b" "}:
            raise _ProtocolError
        current = int(line[:3])
        if not 200 <= current <= 599 or (code is not None and current != code):
            raise _ProtocolError
        code = current
        lines.append(line[4:-2])
        if line[3:4] == b" ":
            return _Reply(code, tuple(lines))
    raise _ProtocolError


def _require(reply: _Reply, allowed: tuple[int, ...], *, auth: bool = False) -> None:
    if reply.code in allowed:
        return
    if 400 <= reply.code <= 599:
        raise _Rejected(reply.code, auth=auth)
    raise _ProtocolError


async def _command(
    writer: asyncio.StreamWriter, reader: asyncio.StreamReader, value: str
) -> _Reply:
    writer.write(value.encode("ascii") + b"\r\n")
    await writer.drain()
    return await _reply(reader)


def _secure_context(context: ssl.SSLContext | None) -> ssl.SSLContext:
    selected = context or ssl.create_default_context()
    if (
        not selected.check_hostname
        or selected.verify_mode != ssl.CERT_REQUIRED
        or selected.minimum_version < ssl.TLSVersion.TLSv1_2
    ):
        raise ValueError("SMTP requires verified TLS 1.2 or newer")
    return selected


class SmtpMailTransport:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        sender: str,
        allowed_servers: tuple[tuple[str, int], ...],
        security: Literal["tls", "starttls"] = "starttls",
        auth: Literal["none", "plain", "xoauth2"] = "none",
        username: str | None = None,
        credential: str | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        try:
            validate_address(sender)
        except MailValidationError:
            raise ValueError("Configure one valid SMTP sender") from None
        if (
            not isinstance(host, str)
            or len(host) > 253
            or (not _HOST.fullmatch(host) and host != "::1")
            or type(port) is not int
            or not 1 <= port <= 65_535
            or not allowed_servers
            or len(allowed_servers) > 20
            or (host, port) not in allowed_servers
            or security not in {"tls", "starttls"}
            or auth not in {"none", "plain", "xoauth2"}
        ):
            raise ValueError("Configure an explicit allowed SMTP TLS server")
        if auth == "none":
            if username is not None or credential is not None:
                raise ValueError("Choose an explicit SMTP authentication mechanism")
        elif (
            not isinstance(username, str)
            or not 1 <= len(username) <= 254
            or any(not 32 < ord(character) < 127 for character in username)
            or not isinstance(credential, str)
            or not 1 <= len(credential) <= 8192
            or any(not 32 <= ord(character) < 127 for character in credential)
        ):
            raise ValueError("Configure bounded SMTP authentication credentials")
        self._host, self._port, self._sender = host, port, sender
        self._security, self._auth = security, auth
        self._username, self._credential = username, credential
        self._context = _secure_context(ssl_context)

    @property
    def capabilities(self) -> TransportCapabilities:
        return TransportCapabilities()

    def send(
        self, request: SendRequest, *, cancelled: Callable[[], bool] | None = None
    ) -> DeliveryReceipt:
        return sync_send(self.asend(request, cancelled=cancelled))

    async def asend(
        self, request: SendRequest, *, cancelled: Callable[[], bool] | None = None
    ) -> DeliveryReceipt:
        try:
            mime = mime_message(request, self._sender)
        except MailValidationError as error:
            return DeliveryReceipt(DeliveryOutcome.NOT_ACCEPTED, code=error.code)
        state = SendState()
        return await bounded_send(
            self._exchange(request, mime, state),
            state=state,
            timeout_seconds=request.timeout_seconds,
            cancelled=cancelled,
        )

    async def _exchange(
        self, request: SendRequest, mime: bytes, state: SendState
    ) -> DeliveryReceipt:
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.open_connection(
                self._host,
                self._port,
                limit=8193,
                ssl=self._context if self._security == "tls" else None,
                server_hostname=self._host if self._security == "tls" else None,
                ssl_handshake_timeout=min(request.timeout_seconds, 10)
                if self._security == "tls"
                else None,
            )
            _require(await _reply(reader), (220,))
            greeting = await _command(writer, reader, "EHLO conceptflowai.local")
            _require(greeting, (250,))
            if self._security == "starttls":
                if not any(line.upper() == b"STARTTLS" for line in greeting.lines):
                    return DeliveryReceipt(DeliveryOutcome.NOT_ACCEPTED, code="MAIL_TLS_REQUIRED")
                _require(await _command(writer, reader, "STARTTLS"), (220,))
                await writer.start_tls(
                    self._context,
                    server_hostname=self._host,
                    ssl_handshake_timeout=min(request.timeout_seconds, 10),
                )
                greeting = await _command(writer, reader, "EHLO conceptflowai.local")
                _require(greeting, (250,))
            if self._auth != "none":
                mechanisms = {
                    name.decode("ascii", errors="ignore").upper()
                    for line in greeting.lines
                    if line.upper().startswith(b"AUTH ")
                    for name in line.split()[1:]
                }
                mechanism = "XOAUTH2" if self._auth == "xoauth2" else "PLAIN"
                if mechanism not in mechanisms:
                    return DeliveryReceipt(
                        DeliveryOutcome.NOT_ACCEPTED, code="MAIL_AUTH_UNSUPPORTED"
                    )
                assert self._username is not None and self._credential is not None
                value = (
                    f"user={self._username}\x01auth=Bearer {self._credential}\x01\x01"
                    if self._auth == "xoauth2"
                    else f"\x00{self._username}\x00{self._credential}"
                )
                encoded = base64.b64encode(value.encode("ascii")).decode("ascii")
                reply = await _command(writer, reader, f"AUTH {mechanism} {encoded}")
                if reply.code == 334:
                    return DeliveryReceipt(
                        DeliveryOutcome.NOT_ACCEPTED, code="MAIL_AUTH_FAILED", status_code=334
                    )
                _require(reply, (235,), auth=True)
            _require(
                await _command(writer, reader, f"MAIL FROM:<{request.payload.sender}>"), (250,)
            )
            _require(
                await _command(writer, reader, f"RCPT TO:<{request.payload.recipient}>"), (250, 251)
            )
            _require(await _command(writer, reader, "DATA"), (354,))
            # Once DATA bytes and the terminator may reach the peer, only an
            # explicit final reply can distinguish acceptance from uncertainty.
            state.possible_commit = True
            data = mime.replace(b"\r\n.", b"\r\n..")
            if not data.endswith(b"\r\n"):
                data += b"\r\n"
            writer.write(data + b".\r\n")
            await writer.drain()
            final = await _reply(reader)
            _require(final, (250,))
            state.receipt = DeliveryReceipt(DeliveryOutcome.ACCEPTED, status_code=250)
            return state.receipt
        except _Rejected as error:
            return DeliveryReceipt(
                DeliveryOutcome.NOT_ACCEPTED,
                code="MAIL_AUTH_FAILED" if error.auth else "MAIL_REJECTED",
                status_code=error.code,
                retryable=400 <= error.code < 500,
            )
        except (ssl.SSLError, ssl.CertificateError):
            return uncertain(state, "MAIL_TLS_FAILED")
        except (OSError, EOFError, ConnectionError):
            return uncertain(state, "MAIL_TRANSPORT_FAILED")
        except _ProtocolError:
            return uncertain(state, "MAIL_PROTOCOL_ERROR")
        finally:
            if writer is not None:
                writer.close()
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await writer.wait_closed()
