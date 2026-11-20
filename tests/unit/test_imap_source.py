"""Actual local verified TLS IMAP peers; no external account or mailbox."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import imaplib
import json
import multiprocessing
import os
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import psutil
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pydantic import SecretStr, ValidationError

from conceptflowai.artifacts.formats import XLSX_MEDIA_TYPE
from conceptflowai.connections import imap
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.source_types import (
    ImapSourcePolicy,
    SourceCursor,
    SourceError,
    SourceLimits,
)

SECRET = "synthetic-imap-credential-only"


def _message(
    filename: str = "sales.csv",
    media: str = "text/csv",
    data: bytes = b"region,revenue\nNorth,1.25\n",
) -> bytes:
    message = EmailMessage()
    message["From"] = "synthetic@example.test"
    message["To"] = "fixture@example.test"
    message["Subject"] = "Synthetic report source"
    message.set_content("This body is never sent to a model or saved as an attachment.")
    main, subtype = media.split("/", 1)
    message.add_attachment(data, maintype=main, subtype=subtype, filename=filename)
    # Keep the long XLSX subtype as a single MIME token on the wire.
    return message.as_bytes(policy=policy.default.clone(max_line_length=998))


def _contexts(
    root: Path, *, name: str = "localhost", expired: bool = False
) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now - timedelta(days=1) if expired else now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    certificate_path, key_path = root / "cert.pem", root / "key.pem"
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
    return server, ssl.create_default_context(cafile=str(certificate_path))


@pytest.fixture(scope="module")
def tls_contexts(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    return _contexts(tmp_path_factory.mktemp("imap-tls"))


@dataclass
class Peer:
    context: ssl.SSLContext
    messages: dict[int, bytes] = field(
        default_factory=lambda: {1: _message(), 5: _message("later.csv")}
    )
    validity: int = 11
    uidnext: int = 6
    auth_ok: bool = True
    auth_capabilities: bytes = b"AUTH=PLAIN AUTH=XOAUTH2"
    folder_ok: bool = True
    readonly: bool = True
    disconnect_body: bool = False
    hold_body: bool = False
    huge_literal: int | None = None
    search_reply: bytes | None = None
    body_uid_after: bool = False
    coalesced_fetch: bool = False
    change_validity_after_body: bool = False
    commands: list[bytes] = field(default_factory=list)
    auth_values: list[bytes] = field(default_factory=list, repr=False)
    body_started: threading.Event = field(default_factory=threading.Event)
    body_bytes_sent: int = 0

    def handler(self, connection: socket.socket) -> None:
        connection.settimeout(3)
        with connection, connection.makefile("rwb", buffering=0) as stream:
            stream.write(b"* OK synthetic peer\r\n")
            while line := stream.readline():
                tag, command = line.rstrip(b"\r\n").split(b" ", 1)
                self.commands.append(command)  # Never record AUTH continuation values as logs.
                if command == b"CAPABILITY":
                    stream.write(
                        b"* CAPABILITY IMAP4rev1 "
                        + self.auth_capabilities
                        + b"\r\n"
                        + tag
                        + b" OK capabilities\r\n"
                    )
                elif command.startswith(b"AUTHENTICATE "):
                    stream.write(b"+ \r\n")
                    self.auth_values.append(base64.b64decode(stream.readline().strip()))
                    stream.write(
                        tag
                        + (b" OK authenticated\r\n" if self.auth_ok else b" NO invalid account\r\n")
                    )
                elif command.startswith(b"EXAMINE "):
                    if not self.folder_ok:
                        stream.write(tag + b" NO no such folder\r\n")
                        continue
                    response = (
                        f"* {len(self.messages)} EXISTS\r\n"
                        f"* OK [UIDVALIDITY {self.validity}] immutable group\r\n"
                        f"* OK [UIDNEXT {self.uidnext}] next uid\r\n"
                    ).encode()
                    stream.write(
                        response
                        + tag
                        + (
                            b" OK [READ-ONLY] selected\r\n"
                            if self.readonly
                            else b" OK [READ-WRITE] selected\r\n"
                        )
                    )
                elif command.startswith(b"UID SEARCH UID "):
                    lower, upper = map(int, command.rsplit(b" ", 1)[1].split(b":"))
                    values = (
                        self.search_reply
                        if self.search_reply is not None
                        else b" ".join(
                            str(uid).encode() for uid in self.messages if lower <= uid <= upper
                        )
                    )
                    stream.write(b"* SEARCH " + values + b"\r\n" + tag + b" OK searched\r\n")
                elif command.startswith(b"UID FETCH "):
                    selected = [int(value) for value in command.split(b" ")[2].split(b",")]
                    if b"BODY.PEEK[]" in command:
                        self.body_started.set()
                        uid = selected[0]
                        data = self.messages.get(uid)
                        if data is None:
                            stream.write(tag + b" OK absent\r\n")
                            continue
                        count = self.huge_literal if self.huge_literal is not None else len(data)
                        prefix = b"" if self.body_uid_after else f"UID {uid} ".encode()
                        header = b"* 1 FETCH (" + prefix + f"BODY[] {{{count}}}\r\n".encode()
                        if self.huge_literal is not None or self.hold_body:
                            stream.write(header)
                            stream.read(
                                1
                            )  # The bounded client must close without allocating/reading.
                            return
                        if self.disconnect_body:
                            stream.write(header + data[: len(data) // 2])
                            return
                        self.body_bytes_sent += len(data)
                        trailer = f" UID {uid})\r\n".encode() if self.body_uid_after else b")\r\n"
                        if self.coalesced_fetch:
                            stream.write(header + data + trailer)
                        else:
                            stream.write(header)
                            stream.write(data)
                            stream.write(trailer)
                        if self.change_validity_after_body:
                            stream.write(
                                f"* OK [UIDVALIDITY {self.validity + 1}] changed\r\n".encode()
                            )
                    else:
                        for sequence, uid in enumerate(selected, 1):
                            if uid in self.messages:
                                stream.write(
                                    (
                                        f"* {sequence} FETCH (UID {uid} "
                                        f"RFC822.SIZE {len(self.messages[uid])})\r\n"
                                    ).encode()
                                )
                    stream.write(tag + b" OK fetched\r\n")
                else:
                    stream.write(tag + b" BAD unsupported\r\n")


@contextmanager
def _server(peer: Peer) -> Iterator[int]:
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

        def get_request(self) -> tuple[socket.socket, Any]:
            connection, address = super().get_request()
            connection.settimeout(3)
            return peer.context.wrap_socket(connection, server_side=True), address

        def handle_error(self, request: Any, client_address: Any) -> None:
            del request, client_address

    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            with contextlib.suppress(OSError, ValueError):
                peer.handler(self.request)

    with Server(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        worker.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            worker.join(timeout=3)


def _policy(port: int, **changes: Any) -> ImapSourcePolicy:
    return ImapSourcePolicy(
        **{
            "host": "localhost",
            "port": port,
            "folder": "Reports",
            "account_identity": "synthetic-account",
            "username": "fixture@example.test",
            "credential": SecretStr(SECRET),
            "auth": "plain",
            "allowed_servers": (("localhost", port),),
            "local_fixture": True,
            **changes,
        }
    )


@pytest.mark.parametrize("historical_size", [0, 26_214_401])
def test_new_only_watermark_never_searches_or_fetches_historical_mail(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], historical_size: int
) -> None:
    peer = Peer(
        tls_contexts[0],
        messages={1: b"x" * historical_size} if historical_size else {},
        uidnext=2 if historical_size else 1,
    )
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        cursor = source.capture_cursor()
    assert cursor == SourceCursor(source.source_identity, peer.validity, peer.uidnext)
    assert b'EXAMINE "Reports"' in peer.commands
    assert not any(command.startswith((b"UID SEARCH", b"UID FETCH")) for command in peer.commands)
    assert peer.body_bytes_sent == 0


@pytest.mark.parametrize("coalesced_fetch", [False, True])
def test_actual_tls_list_and_read_are_readonly_bounded_and_private(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    coalesced_fetch: bool,
) -> None:
    peer = Peer(tls_contexts[0], coalesced_fetch=coalesced_fetch)
    monkeypatch.setattr(imaplib, "Debug", 5)
    with _server(peer) as port:
        policy = _policy(port)
        source = ImapSource(policy, ssl_context=tls_contexts[1])
        page = source.list_page(limit=1)
        assert [item.uid for item in page.items] == [1]
        assert page.next_cursor.next_uid == 2 and page.next_cursor.scan_upper_uid == 5
        attachments = source.read_item(page.items[0])
        assert len(attachments) == 1
        item = attachments[0]
        assert item.filename == "sales.csv" and item.media_type == "text/csv"
        assert item.data == b"region,revenue\nNorth,1.25\n"
        assert item.receipt.sha256 == hashlib.sha256(item.data).hexdigest()
        assert item.receipt.uid == 1 and item.receipt.uidvalidity == 11
        assert (
            item.receipt.account_identity == "synthetic-account"
            and item.receipt.folder == "Reports"
        )
        assert item.receipt.part == "2"
        assert peer.auth_values == [b"\x00fixture@example.test\x00" + SECRET.encode()] * 2
        assert SECRET not in repr(policy) + repr(source) + repr(item)
        assert "North" not in repr(item) and "sales.csv" not in repr(item)
        assert all(
            not command.startswith(
                (b"SELECT", b"STORE", b"APPEND", b"COPY", b"MOVE", b"CLOSE", b"EXPUNGE")
            )
            for command in peer.commands
        )
        assert b'EXAMINE "Reports"' in peer.commands
        assert b"UID FETCH 1 (UID BODY.PEEK[])" in peer.commands
    output = capfd.readouterr()
    assert SECRET not in output.out + output.err and "North" not in output.out + output.err


def test_xoauth2_uses_exact_sasl_payload_and_uid_after_body_is_supported(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0], body_uid_after=True)
    with _server(peer) as port:
        source = ImapSource(_policy(port, auth="xoauth2"), ssl_context=tls_contexts[1])
        item = source.list_page().items[0]
        assert source.read_item(item)[0].filename == "sales.csv"
    assert (
        peer.auth_values[0]
        == b"user=fixture@example.test\x01auth=Bearer " + SECRET.encode() + b"\x01\x01"
    )


def test_uid_window_and_snapshot_upper_prevent_scope_expansion(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0])
    with _server(peer) as port:
        source = ImapSource(
            _policy(port), SourceLimits(max_uid_window=2), ssl_context=tls_contexts[1]
        )
        first = source.list_page()
        assert first.next_cursor == SourceCursor(source.source_identity, 11, 3, 5)
        peer.messages[7] = _message("new.csv")
        peer.uidnext = 8
        second = source.list_page(first.next_cursor)
        assert second.items == () and second.next_cursor.next_uid == 5
        third = source.list_page(second.next_cursor)
        assert [item.uid for item in third.items] == [5]
        assert third.next_cursor == SourceCursor(source.source_identity, 11, 6)
        fourth = source.list_page(third.next_cursor)
        assert [item.uid for item in fourth.items] == [7]
    assert [command for command in peer.commands if command.startswith(b"UID SEARCH")] == [
        b"UID SEARCH UID 1:2",
        b"UID SEARCH UID 3:4",
        b"UID SEARCH UID 5:5",
        b"UID SEARCH UID 6:7",
    ]


def test_empty_or_exhausted_mailbox_never_searches_reversed_uid_range(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0], messages={}, uidnext=1)
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        page = source.list_page()
        assert page.items == () and page.scan_upper_uid == 0 and page.next_cursor.next_uid == 1
        source.list_page(SourceCursor(source.source_identity, 11, 100))
    assert not any(command.startswith(b"UID SEARCH") for command in peer.commands)


@pytest.mark.parametrize(
    "field,value",
    [
        ("folder", "Other"),
        ("account_identity", "other-account"),
        ("username", "other@example.test"),
    ],
)
def test_items_and_cursors_are_bound_to_exact_account_folder_policy(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], field: str, value: str
) -> None:
    peer = Peer(tls_contexts[0])
    with _server(peer) as port:
        original = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        page = original.list_page()
        changed = ImapSource(_policy(port, **{field: value}), ssl_context=tls_contexts[1])
        with pytest.raises(SourceError, match="SOURCE_BINDING_MISMATCH"):
            changed.list_page(page.next_cursor)
        with pytest.raises(SourceError, match="SOURCE_BINDING_MISMATCH"):
            changed.read_item(page.items[0])


def test_secret_rotation_preserves_exact_source_identity(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    first = ImapSource(_policy(993), ssl_context=tls_contexts[1])
    second = ImapSource(
        _policy(993, credential=SecretStr("rotated-synthetic")), ssl_context=tls_contexts[1]
    )
    assert first.source_identity == second.source_identity


@pytest.mark.parametrize("target", ["cursor", "item", "during_body"])
def test_uidvalidity_changes_require_explicit_reconciliation(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], target: str
) -> None:
    peer = Peer(tls_contexts[0])
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        page = source.list_page()
        if target == "during_body":
            peer.change_validity_after_body = True
        else:
            peer.validity = 12
        with pytest.raises(SourceError, match="UIDVALIDITY_CHANGED"):
            source.list_page(page.next_cursor) if target == "cursor" else source.read_item(
                page.items[0]
            )


@pytest.mark.parametrize(
    "option,code",
    [
        ("auth_ok", "RECONNECT_REQUIRED"),
        ("folder_ok", "SOURCE_FOLDER_UNAVAILABLE"),
        ("readonly", "SOURCE_READONLY_REQUIRED"),
    ],
)
def test_auth_folder_and_readonly_failures_have_fixed_errors(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], option: str, code: str
) -> None:
    peer = Peer(tls_contexts[0])
    setattr(peer, option, False)
    with _server(peer) as port:
        with pytest.raises(SourceError) as caught:
            ImapSource(_policy(port), ssl_context=tls_contexts[1]).list_page()
        assert caught.value.code == code
        assert "localhost" not in str(caught.value) and SECRET not in str(caught.value)


def test_oversized_literal_is_rejected_before_any_literal_body_is_read(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0], huge_literal=2**40)
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        item = source.list_page().items[0]
        started = time.monotonic()
        with pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
            source.read_item(item)
        assert time.monotonic() - started < 2
    assert peer.body_bytes_sent == 0


def test_disconnect_during_literal_is_truncated_not_a_success(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0], disconnect_body=True)
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        with pytest.raises(SourceError, match="SOURCE_TRUNCATED"):
            source.read_item(source.list_page().items[0])


@pytest.mark.parametrize("cancel", [False, True])
def test_stalled_literal_is_interrupted_by_deadline_or_cancellation(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], cancel: bool
) -> None:
    peer = Peer(tls_contexts[0], hold_body=True)
    with _server(peer) as port:
        source = ImapSource(
            _policy(port), SourceLimits(timeout_seconds=0.3), ssl_context=tls_contexts[1]
        )
        item = source.list_page().items[0]
        started = time.monotonic()
        with pytest.raises(SourceError, match="SOURCE_CANCELLED" if cancel else "SOURCE_TIMEOUT"):
            source.read_item(item, cancelled=peer.body_started.is_set if cancel else None)
        assert time.monotonic() - started < 2


@pytest.mark.parametrize("bad", ["expired", "hostname", "untrusted"])
def test_tls_verification_cannot_be_bypassed(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], tmp_path: Path, bad: str
) -> None:
    contexts = _contexts(
        tmp_path,
        name="wrong.example.test" if bad == "hostname" else "localhost",
        expired=bad == "expired",
    )
    peer = Peer(contexts[0])
    with _server(peer) as port:
        source = ImapSource(
            _policy(port), ssl_context=tls_contexts[1] if bad == "untrusted" else contexts[1]
        )
        with pytest.raises(SourceError, match="SOURCE_TLS_INVALID"):
            source.list_page()


@pytest.mark.parametrize("relax", ["certificate", "hostname", "tls_version"])
def test_context_injection_still_requires_verified_tls(relax: str) -> None:
    context = ssl.create_default_context()
    if relax == "certificate":
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    elif relax == "hostname":
        context.check_hostname = False
    else:
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    with pytest.raises(ValueError, match="verified TLS"):
        ImapSource(_policy(993), ssl_context=context)


@pytest.mark.parametrize(
    "changes",
    [
        {"local_fixture": False},
        {"allowed_servers": ()},
        {"folder": "Reports\r\nSTORE"},
        {"username": "user\x01bad"},
        {"credential": SecretStr("bad\nsecret")},
        {
            "host": "169.254.169.254",
            "allowed_servers": (("169.254.169.254", 993),),
            "local_fixture": False,
        },
        {
            "host": "imap.gmail.com",
            "allowed_servers": (("imap.gmail.com", 993),),
            "local_fixture": True,
        },
    ],
)
def test_operator_policy_cannot_widen_endpoint_or_inject_commands(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _policy(993, **changes)


@pytest.mark.parametrize("reply", [b"0", b"1 1", b"4294967296", b"99", b"-1", b"1 bad"])
def test_search_response_must_stay_inside_exact_uid_window(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext], reply: bytes
) -> None:
    peer = Peer(tls_contexts[0], search_reply=reply)
    with _server(peer) as port, pytest.raises(SourceError, match="SOURCE_PROTOCOL_INVALID"):
        ImapSource(_policy(port), ssl_context=tls_contexts[1]).list_page()


def test_oversize_size_metadata_wire_request_and_line_caps(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    for limits in (
        SourceLimits(max_message_bytes=10),
        SourceLimits(max_requests=1),
        SourceLimits(max_wire_bytes=20),
        SourceLimits(max_line_bytes=10),
    ):
        peer = Peer(tls_contexts[0])
        with _server(peer) as port, pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
            ImapSource(_policy(port), limits, ssl_context=tls_contexts[1]).list_page()


def test_unicode_folder_is_quoted_modified_utf7_without_fallback(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0])
    with _server(peer) as port:
        ImapSource(
            _policy(port, folder='Reports & "旅行"'), ssl_context=tls_contexts[1]
        ).list_page()
    assert b'EXAMINE "Reports &- \\"&ZcWITA-\\""' in peer.commands


@pytest.mark.parametrize("filename", ["../sales.csv", "/sales.csv", "C:evil.csv", "dir\\sales.csv"])
def test_mime_paths_are_rejected_without_extraction(filename: str) -> None:
    with pytest.raises(SourceError, match="SOURCE_FILENAME_INVALID"):
        imap._parse_mime(_message(filename), SourceLimits())


def test_only_exact_csv_xlsx_media_types_are_admitted_and_html_is_inert() -> None:
    for name, media in (("sales.csv", "text/csv"), ("sales.xlsx", XLSX_MEDIA_TYPE)):
        result = imap._parse_mime(
            _message(name, media, b"bytes pending actual artifact scan"), SourceLimits()
        )
        assert result[0]["filename"] == name and result[0]["media_type"] == media
    with pytest.raises(SourceError, match="SOURCE_ATTACHMENT_TYPE_MISMATCH"):
        imap._parse_mime(
            _message("sales.csv", "text/html", b"<script>inert</script>"), SourceLimits()
        )
    assert imap._parse_mime(_message("ignore.html", "text/html"), SourceLimits()) == []


def test_encoded_word_is_rejected_inside_a_mime_subtype() -> None:
    data = (
        b"Content-Type: text/=?utf-8?q?csv?=\r\n"
        b'Content-Disposition: attachment; filename="sales.csv"\r\n\r\n'
        b"region,revenue\r\nNorth,1.25\r\n"
    )
    with pytest.raises(SourceError, match="SOURCE_MIME_INVALID"):
        imap._parse_mime(data, SourceLimits())


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"max_attachment_bytes": 1}, "SOURCE_ATTACHMENT_LIMIT"),
        ({"max_total_attachment_bytes": 1}, "SOURCE_ATTACHMENT_LIMIT"),
        ({"max_mime_parts": 1}, "SOURCE_MIME_LIMIT"),
        ({"max_mime_depth": 1}, "SOURCE_MIME_LIMIT"),
        ({"max_header_bytes": 1}, "SOURCE_MIME_LIMIT"),
    ],
)
def test_mime_caps_are_independent(changes: dict[str, int], code: str) -> None:
    with pytest.raises(SourceError, match=code):
        imap._parse_mime(_message(), SourceLimits(**changes))


def test_mime_attachment_count_and_nested_message_are_bounded() -> None:
    message = EmailMessage()
    message.set_content("inert")
    for index in range(3):
        message.add_attachment(b"x", maintype="text", subtype="csv", filename=f"file{index}.csv")
    with pytest.raises(SourceError, match="SOURCE_ATTACHMENT_LIMIT"):
        imap._parse_mime(message.as_bytes(), SourceLimits(max_attachments=2))
    nested = EmailMessage()
    nested.set_content("outer")
    nested.add_attachment(message)
    with pytest.raises(SourceError, match="SOURCE_MIME_UNSUPPORTED"):
        imap._parse_mime(nested.as_bytes(), SourceLimits())


def test_bad_base64_is_rejected_instead_of_silently_changing_payload() -> None:
    data = _message()
    encoded = base64.encodebytes(b"region,revenue\nNorth,1.25\n").strip()
    assert encoded in data
    with pytest.raises(SourceError, match="SOURCE_MIME_INVALID"):
        imap._parse_mime(data.replace(encoded, b"!!!" + encoded), SourceLimits())


def test_mime_isolation_receives_no_policy_or_credential_and_reaps_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EXTERNAL_API_KEY", SECRET)
    before = {child.pid for child in multiprocessing.active_children()}
    caps = SourceLimits()
    result = imap._mime_process(_message(), caps, imap._Budget(caps, None))
    assert result[0]["filename"] == "sales.csv"
    assert SECRET not in json.dumps(result)
    assert {child.pid for child in multiprocessing.active_children()} == before


def test_mime_process_memory_guard_is_real_and_reaps_child() -> None:
    caps = SourceLimits(parser_memory_bytes=1)
    before = {child.pid for child in multiprocessing.active_children()}
    with pytest.raises(SourceError, match="SOURCE_MIME_MEMORY_LIMIT"):
        imap._mime_process(_message(), caps, imap._Budget(caps, None))
    assert {child.pid for child in multiprocessing.active_children()} == before


def test_missing_requested_auth_mechanism_is_explicit(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0], auth_capabilities=b"")
    with _server(peer) as port, pytest.raises(SourceError, match="AUTH_REQUIRED"):
        ImapSource(_policy(port), ssl_context=tls_contexts[1]).list_page()
    assert not peer.auth_values


def test_changed_or_expunged_message_is_not_replaced_by_another(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0])
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        item = source.list_page().items[0]
        peer.messages[item.uid] = _message(data=b"changed bytes")
        with pytest.raises(SourceError, match="SOURCE_CHANGED"):
            source.read_item(item)
        del peer.messages[item.uid]
        with pytest.raises(SourceError, match="SOURCE_GONE"):
            source.read_item(item)
    assert not peer.body_started.is_set()


def test_message_without_supported_attachment_is_actionable(
    tls_contexts: tuple[ssl.SSLContext, ssl.SSLContext],
) -> None:
    peer = Peer(tls_contexts[0], messages={1: _message("ignored.html", "text/html")})
    with _server(peer) as port:
        source = ImapSource(_policy(port), ssl_context=tls_contexts[1])
        with pytest.raises(SourceError, match="SOURCE_NO_SUPPORTED_ATTACHMENTS"):
            source.read_item(source.list_page().items[0])


def test_duplicate_transfer_headers_and_invalid_quoted_printable_are_rejected() -> None:
    data = _message().replace(
        b"Content-Transfer-Encoding: base64",
        b"Content-Transfer-Encoding: base64\nContent-Transfer-Encoding: binary",
    )
    with pytest.raises(SourceError, match="SOURCE_MIME_INVALID"):
        imap._parse_mime(data, SourceLimits())
    headers = (
        b'Content-Type: text/csv\nContent-Disposition: attachment; filename="a.csv"\n'
        b"Content-Transfer-Encoding: quoted-printable\n\n"
    )
    with pytest.raises(SourceError, match="SOURCE_MIME_INVALID"):
        imap._parse_mime(headers + b"a=GG\n", SourceLimits())
    result = imap._parse_mime(headers + b"a\n1=2E25\n", SourceLimits())
    assert base64.b64decode(result[0]["data"]) == b"a\n1.25\n"


def test_endpoint_dns_cannot_redirect_public_policy_to_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 993))
        ],
    )
    policy = _policy(
        993,
        host="imap.example.com",
        allowed_servers=(("imap.example.com", 993),),
        local_fixture=False,
    )
    with pytest.raises(SourceError, match="SOURCE_ENDPOINT_REJECTED"):
        ImapSource(policy).list_page()


def test_stalled_dns_deadline_never_opens_a_late_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    resolved = threading.Event()
    opened: list[bool] = []

    def resolver(*args: Any, **kwargs: Any) -> list[Any]:
        release.wait(2)
        resolved.set()
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 993))]

    def forbidden_socket(*args: Any, **kwargs: Any) -> Any:
        opened.append(True)
        raise AssertionError("No connection after deadline")

    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    monkeypatch.setattr(socket, "socket", forbidden_socket)
    policy = _policy(
        993,
        host="imap.example.com",
        allowed_servers=(("imap.example.com", 993),),
        local_fixture=False,
    )
    try:
        with pytest.raises(SourceError, match="SOURCE_TIMEOUT"):
            ImapSource(policy, SourceLimits(timeout_seconds=0.05)).list_page()
    finally:
        release.set()
    assert resolved.wait(1) and opened == []


def _slow_mime_parse(data: bytes, caps: SourceLimits) -> list[dict[str, str]]:
    del data, caps
    marker = os.environ.get("CFA_IMAP_TEST_CHILD_PID")
    if marker:
        Path(marker).write_text(str(os.getpid()))
    while True:
        time.sleep(0.02)


def _mime_child_with_test_callback(connection: Any, parent_pid: int) -> None:
    from conceptflowai.process_safety import scrub_environment, silence_output

    scrub_environment()
    silence_output()
    imap._parse_mime = _slow_mime_parse
    imap._mime_child(connection, parent_pid)


def test_stalled_mime_parser_is_killed_at_deadline_and_reaped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = {child.pid for child in multiprocessing.active_children()}
    monkeypatch.setattr(imap, "_mime_child", _mime_child_with_test_callback)
    caps = SourceLimits(timeout_seconds=0.2)
    with pytest.raises(SourceError, match="SOURCE_TIMEOUT"):
        imap._mime_process(_message(), caps, imap._Budget(caps, None))
    assert {child.pid for child in multiprocessing.active_children()} == before


def _orphan_mime_probe() -> None:
    imap._mime_child = _mime_child_with_test_callback
    caps = SourceLimits()
    imap._mime_process(_message(), caps, imap._Budget(caps, None))


def _running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def test_killed_connector_parent_cannot_leave_mime_parser_running(tmp_path: Path) -> None:
    marker = tmp_path / "mime-child.pid"
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from tests.unit.test_imap_source import _orphan_mime_probe; _orphan_mime_probe()",
        ],
        env=dict(os.environ, CFA_IMAP_TEST_CHILD_PID=str(marker)),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child_pid: int | None = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not marker.exists() and process.poll() is None:
            time.sleep(0.025)
        assert marker.exists()
        child_pid = int(marker.read_text())
        assert _running(child_pid)
        process.kill()
        process.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _running(child_pid):
            time.sleep(0.025)
        assert not _running(child_pid)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if child_pid is not None and _running(child_pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)
