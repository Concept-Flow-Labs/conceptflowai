"""Local TLS SMTP peers capture synthetic bytes without relaying any email."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from typing import Any, Literal, cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from conceptflowai.delivery.mail_types import DeliveryOutcome, DeliveryReceipt
from conceptflowai.delivery.transports import SmtpMailTransport
from conceptflowai.delivery.transports_common import SendState, bounded_send
from tests.unit.test_delivery_transports_http import PAYLOAD, REQUEST


@pytest.fixture(scope="module")
def tls_contexts(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    # Ephemeral test-only key material never enters the repository or tool output.
    root = tmp_path_factory.mktemp("smtp-tls")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.IPAddress(ipaddress.ip_address("::1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    certificate_path, key_path = root / "certificate.pem", root / "ephemeral-key.pem"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.minimum_version = ssl.TLSVersion.TLSv1_2
    server.load_cert_chain(certificate_path, key_path)
    client = ssl.create_default_context(cafile=str(certificate_path))
    return server, client


@dataclass
class LocalSMTP:
    context: ssl.SSLContext
    mode: Literal["tls", "starttls"] = "tls"
    auth_result: int = 235
    rcpt_result: int = 250
    final_result: int = 250
    advertise_starttls: bool = True
    post_tls_auth: bool = True
    disconnect_after_data: bool = False
    hold_after_data: bool = False
    bad_final: bool = False
    slow_greeting: bool = False
    commands: list[bytes] = field(default_factory=list)
    data: bytes | None = None
    tasks: set[asyncio.Task[None]] = field(default_factory=set)

    async def handler(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        current = asyncio.current_task()
        assert current is not None
        self.tasks.add(current)
        secure = self.mode == "tls"
        try:
            if self.slow_greeting:
                for byte in b"220 local SMTP peer\r\n":
                    writer.write(bytes([byte]))
                    await writer.drain()
                    await asyncio.sleep(0.1)
            else:
                writer.write(b"220 local SMTP peer\r\n")
                await writer.drain()
            while line := await reader.readline():
                self.commands.append(line)
                command = line.split(b" ", 1)[0].strip().upper()
                if command == b"EHLO":
                    writer.write(b"250-local\r\n")
                    if not secure and self.advertise_starttls:
                        writer.write(b"250-STARTTLS\r\n")
                    if not secure or self.post_tls_auth:
                        writer.write(b"250-AUTH PLAIN XOAUTH2\r\n")
                    writer.write(b"250 SIZE 1048576\r\n")
                elif command == b"STARTTLS":
                    writer.write(b"220 Start TLS\r\n")
                    await writer.drain()
                    await writer.start_tls(self.context, ssl_handshake_timeout=2)
                    secure = True
                elif command == b"AUTH":
                    writer.write(f"{self.auth_result} Synthetic auth result\r\n".encode())
                elif command == b"MAIL":
                    writer.write(b"250 Sender accepted\r\n")
                elif command == b"RCPT":
                    writer.write(f"{self.rcpt_result} Synthetic recipient result\r\n".encode())
                elif command == b"DATA":
                    writer.write(b"354 End with dot\r\n")
                    await writer.drain()
                    data = bytearray()
                    while body_line := await reader.readline():
                        if body_line == b".\r\n":
                            break
                        data.extend(body_line[1:] if body_line.startswith(b"..") else body_line)
                    self.data = bytes(data)
                    if self.disconnect_after_data:
                        return
                    if self.hold_after_data:
                        await reader.read(1)
                        return
                    writer.write(
                        b"not an SMTP reply\r\n"
                        if self.bad_final
                        else f"{self.final_result} Synthetic final result\r\n".encode()
                    )
                else:
                    writer.write(b"500 Unsupported synthetic command\r\n")
                await writer.drain()
        except (OSError, ValueError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()
            self.tasks.discard(current)


@asynccontextmanager
async def smtp_server(peer: LocalSMTP) -> AsyncIterator[int]:
    server = await asyncio.start_server(
        peer.handler,
        "127.0.0.1",
        0,
        ssl=peer.context if peer.mode == "tls" else None,
        ssl_handshake_timeout=2 if peer.mode == "tls" else None,
    )
    try:
        assert server.sockets
        yield int(server.sockets[0].getsockname()[1])
    finally:
        server.close()
        await server.wait_closed()
        for task in tuple(peer.tasks):
            task.cancel()
        if peer.tasks:
            await asyncio.gather(*peer.tasks, return_exceptions=True)


def adapter(port: int, context: ssl.SSLContext, **kwargs: Any) -> SmtpMailTransport:
    return SmtpMailTransport(
        host="127.0.0.1",
        port=port,
        sender=PAYLOAD.sender,
        allowed_servers=(("127.0.0.1", port),),
        ssl_context=context,
        **kwargs,
    )


@pytest.mark.parametrize("mode", ["tls", "starttls"])
@pytest.mark.parametrize("auth", ["none", "plain", "xoauth2"])
def test_real_tls_smtp_submission_and_fixed_auth_mechanisms(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
    mode: Literal["tls", "starttls"],
    auth: Literal["none", "plain", "xoauth2"],
) -> None:
    async def run() -> None:
        server_context, client_context = tls_contexts
        peer = LocalSMTP(server_context, mode=mode)
        async with smtp_server(peer) as port:
            options: dict[str, Any] = {"security": mode, "auth": auth}
            if auth != "none":
                options.update(
                    username="operator@example.test", credential="synthetic-private-token"
                )
            receipt = await adapter(port, client_context, **options).asend(REQUEST)
        assert receipt.outcome == DeliveryOutcome.ACCEPTED and receipt.status_code == 250
        assert receipt.provider_message_id is None and not receipt.retryable
        assert peer.data is not None
        mime = BytesParser(policy=policy.default).parsebytes(peer.data)
        assert str(mime["From"]) == PAYLOAD.sender and str(mime["To"]) == PAYLOAD.recipient
        assert str(mime["Message-ID"]) == PAYLOAD.message_id
        assert cast(bytes, mime.get_payload(decode=True)).decode() == PAYLOAD.text_body
        commands = [line.split(b" ", 1)[0].strip().upper() for line in peer.commands]
        assert commands.count(b"EHLO") == (2 if mode == "starttls" else 1)
        if mode == "starttls":
            assert commands.index(b"STARTTLS") < commands.index(b"MAIL")
        auth_commands = [line for line in peer.commands if line.startswith(b"AUTH ")]
        assert len(auth_commands) == (0 if auth == "none" else 1)
        if auth_commands:
            _, mechanism, encoded = auth_commands[0].strip().split()
            assert mechanism == (b"PLAIN" if auth == "plain" else b"XOAUTH2")
            cleartext = base64.b64decode(encoded)
            assert cleartext == (
                b"\x00operator@example.test\x00synthetic-private-token"
                if auth == "plain"
                else b"user=operator@example.test\x01auth=Bearer synthetic-private-token\x01\x01"
            )
        assert "synthetic-private-token" not in repr(receipt)

    asyncio.run(run())


def test_starttls_is_required_and_auth_never_leaks_before_tls(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    async def run() -> None:
        peer = LocalSMTP(tls_contexts[0], mode="starttls", advertise_starttls=False)
        async with smtp_server(peer) as port:
            receipt = await adapter(
                port,
                tls_contexts[1],
                security="starttls",
                auth="xoauth2",
                username="operator",
                credential="synthetic-token",
            ).asend(REQUEST)
        assert (
            receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and receipt.code == "MAIL_TLS_REQUIRED"
        )
        assert not any(line.startswith((b"AUTH", b"MAIL", b"DATA")) for line in peer.commands)

    asyncio.run(run())


def test_post_tls_capabilities_replace_pre_tls_auth_advertisements(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    async def run() -> None:
        peer = LocalSMTP(tls_contexts[0], mode="starttls", post_tls_auth=False)
        async with smtp_server(peer) as port:
            receipt = await adapter(
                port,
                tls_contexts[1],
                security="starttls",
                auth="plain",
                username="operator",
                credential="synthetic-token",
            ).asend(REQUEST)
        assert (
            receipt.outcome == DeliveryOutcome.NOT_ACCEPTED
            and receipt.code == "MAIL_AUTH_UNSUPPORTED"
        )
        assert sum(line.startswith(b"EHLO ") for line in peer.commands) == 2
        assert not any(line.startswith((b"AUTH", b"MAIL")) for line in peer.commands)

    asyncio.run(run())


@pytest.mark.parametrize("auth_result", [334, 535])
def test_auth_rejection_does_not_fall_back_or_send_data(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
    auth_result: int,
) -> None:
    async def run() -> None:
        peer = LocalSMTP(tls_contexts[0], auth_result=auth_result)
        async with smtp_server(peer) as port:
            receipt = await adapter(
                port,
                tls_contexts[1],
                security="tls",
                auth="xoauth2",
                username="operator",
                credential="synthetic-token",
            ).asend(REQUEST)
        assert (
            receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and receipt.code == "MAIL_AUTH_FAILED"
        )
        assert sum(line.startswith(b"AUTH ") for line in peer.commands) == 1
        assert peer.data is None

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["rcpt", "final"])
def test_explicit_smtp_negative_replies_are_not_accepted(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
    phase: str,
) -> None:
    async def run() -> None:
        peer = LocalSMTP(
            tls_contexts[0],
            rcpt_result=550 if phase == "rcpt" else 250,
            final_result=451 if phase == "final" else 250,
        )
        async with smtp_server(peer) as port:
            receipt = await adapter(port, tls_contexts[1], security="tls").asend(REQUEST)
        assert receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and receipt.code == "MAIL_REJECTED"
        assert receipt.retryable is (phase == "final")
        assert (peer.data is None) is (phase == "rcpt")

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["disconnect", "bad_reply", "timeout", "cancel"])
def test_uncertain_data_commit_never_claims_rejection_or_retries(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
    failure: str,
) -> None:
    async def run() -> None:
        peer = LocalSMTP(
            tls_contexts[0],
            disconnect_after_data=failure == "disconnect",
            bad_final=failure == "bad_reply",
            hold_after_data=failure in {"timeout", "cancel"},
        )
        async with smtp_server(peer) as port:
            receipt = await adapter(port, tls_contexts[1], security="tls").asend(
                REQUEST, cancelled=(lambda: peer.data is not None) if failure == "cancel" else None
            )
        assert receipt.outcome == DeliveryOutcome.INDETERMINATE and not receipt.retryable
        assert sum(line.startswith(b"DATA") for line in peer.commands) == 1
        assert peer.data is not None

    asyncio.run(run())


def test_untrusted_tls_certificate_is_rejected_before_any_credentials_or_message(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    async def run() -> None:
        peer = LocalSMTP(tls_contexts[0])
        async with smtp_server(peer) as port:
            receipt = await adapter(
                port,
                ssl.create_default_context(),
                security="tls",
                auth="plain",
                username="operator",
                credential="synthetic-token",
            ).asend(REQUEST)
        assert receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and receipt.code == "MAIL_TLS_FAILED"
        assert not peer.commands and peer.data is None

    asyncio.run(run())


def test_slow_drip_greeting_cannot_extend_total_deadline(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    async def run() -> None:
        peer = LocalSMTP(tls_contexts[0], slow_greeting=True)
        async with smtp_server(peer) as port:
            receipt = await adapter(port, tls_contexts[1], security="tls").asend(REQUEST)
        assert receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and receipt.code == "MAIL_TIMEOUT"
        assert not peer.commands

    asyncio.run(run())


def test_insecure_test_trust_context_is_not_accepted_as_production_security() -> None:
    insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    insecure.check_hostname = False
    insecure.verify_mode = ssl.CERT_NONE
    with pytest.raises(ValueError, match="verified TLS"):
        adapter(465, insecure, security="tls")


@pytest.mark.parametrize(
    "options",
    [
        {"security": "plaintext"},
        {"port": 0},
        {"allowed_servers": ()},
        {"auth": "plain", "username": "operator\r\nDATA", "credential": "synthetic-token"},
        {"auth": "none", "credential": "synthetic-token"},
    ],
)
def test_invalid_smtp_operator_configuration_fails_closed(options: dict[str, Any]) -> None:
    values: dict[str, Any] = {
        "host": "localhost",
        "port": 465,
        "sender": PAYLOAD.sender,
        "allowed_servers": (("localhost", 465),),
    }
    with pytest.raises(ValueError) as error:
        SmtpMailTransport(**{**values, **options})
    assert "synthetic-token" not in str(error.value)


def test_confirmed_acceptance_survives_timeout_during_local_cleanup() -> None:
    async def run() -> None:
        state = SendState(possible_commit=True)

        async def completed_then_cleanup() -> DeliveryReceipt:
            state.receipt = DeliveryReceipt(DeliveryOutcome.ACCEPTED, status_code=250)
            await asyncio.sleep(60)
            return state.receipt

        receipt = await bounded_send(
            completed_then_cleanup(), state=state, timeout_seconds=0.01, cancelled=None
        )
        assert receipt.outcome == DeliveryOutcome.ACCEPTED

    asyncio.run(run())
