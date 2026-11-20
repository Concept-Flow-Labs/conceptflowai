"""Readonly implicit-TLS IMAP transport with isolated untrusted MIME parsing.

This is a transport, not a connection/workflow authorization grant. The parent
broker must authorize the selected account/folder and fence publication. EXAMINE
and BODY.PEEK prevent this adapter's mailbox writes; underlying Gmail IMAP OAuth
is still the broad mail.google.com grant, not a narrowly scoped readonly grant.
Source cursors record transport progress only and never claim input consumption.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import imaplib
import ipaddress
import json
import math
import multiprocessing
import os
import re
import resource
import socket
import ssl
import sys
import threading
import time
from collections.abc import Buffer, Callable, Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from typing import Any, TypeVar, cast

import psutil

from conceptflowai.artifacts.formats import XLSX_MEDIA_TYPE
from conceptflowai.connections.source_types import (
    ImapSourcePolicy,
    SourceAttachment,
    SourceCursor,
    SourceError,
    SourceItem,
    SourceLimits,
    SourcePage,
    SourceReceipt,
)
from conceptflowai.process_safety import scrub_environment, silence_output, watch_parent

_Cancelled = Callable[[], bool]
_Result = TypeVar("_Result")
_MIME_REPLY_BYTES = 40 * 1024 * 1024
_UID_SIZE = re.compile(
    rb"[0-9]+ \((?:UID ([0-9]+) RFC822\.SIZE ([0-9]+)|RFC822\.SIZE ([0-9]+) UID ([0-9]+))\)\Z"
)
_BODY = re.compile(rb"[0-9]+ \((?:UID ([0-9]+) )?BODY\[\] \{([0-9]+)\}(?: UID ([0-9]+))?\)\Z")


class _Budget:
    def __init__(self, limits: SourceLimits, cancelled: _Cancelled | None) -> None:
        self.limits, self.cancelled = limits, cancelled
        self.deadline = time.monotonic() + limits.timeout_seconds
        self.wire_bytes = self.requests = 0
        self.allow_literal = False
        self.socket: socket.socket | None = None
        self.stopped = threading.Event()
        self.reason: str | None = None

    def check(self) -> None:
        if self.reason:
            raise SourceError(self.reason)
        try:
            cancelled = self.cancelled is not None and self.cancelled()
        except Exception:
            cancelled = True
        if cancelled:
            self.reason = "SOURCE_CANCELLED"
        elif time.monotonic() >= self.deadline:
            self.reason = "SOURCE_TIMEOUT"
        if self.reason:
            raise SourceError(self.reason)

    def remaining(self) -> float:
        self.check()
        return max(0.001, self.deadline - time.monotonic())

    def account(self, size: int) -> None:
        self.check()
        self.wire_bytes += size
        if self.wire_bytes > self.limits.max_wire_bytes:
            raise SourceError("SOURCE_PROVIDER_LIMIT")

    def close_socket(self) -> None:
        if self.socket is not None:
            with contextlib.suppress(OSError):
                self.socket.shutdown(socket.SHUT_RDWR)
            self.socket.close()

    def watch(self) -> None:
        while not self.stopped.wait(0.01):
            try:
                self.check()
            except SourceError:
                self.close_socket()
                return


def _addresses(host: str, port: int, budget: _Budget, local: bool) -> list[Any]:
    # DNS cancellation cannot interrupt the operating system resolver. A detached
    # resolver thread holds no credential and can never open a later connection.
    completed = threading.Event()
    results: list[Any] = []
    failed: list[bool] = []

    def resolve() -> None:
        try:
            results.extend(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError:
            failed.append(True)
        finally:
            completed.set()

    threading.Thread(target=resolve, daemon=True).start()
    while not completed.wait(0.01):
        budget.check()
    budget.check()
    if failed or not results:
        raise SourceError("SOURCE_UNAVAILABLE")
    for family, _, _, _, address in results:
        if family not in {socket.AF_INET, socket.AF_INET6}:
            raise SourceError("SOURCE_ENDPOINT_REJECTED")
        parsed = ipaddress.ip_address(address[0])
        if not (parsed.is_loopback if local else parsed.is_global):
            raise SourceError("SOURCE_ENDPOINT_REJECTED")
    return results


class _BoundedIMAP(imaplib.IMAP4_SSL):
    def __init__(self, policy: ImapSourcePolicy, context: ssl.SSLContext, budget: _Budget) -> None:
        self._budget, self._local = budget, policy.local_fixture
        super().__init__(policy.host, policy.port, ssl_context=context, timeout=budget.remaining())
        self.debug = 0

    def open(self, host: str = "", port: int | None = 993, timeout: float | None = None) -> None:
        self.host = host
        self.port = 993 if port is None else port
        self.sock = self._create_socket(timeout)
        # A line and its following literal may arrive in the same TLS record.
        # Own one buffered reader for both across imaplib implementations.
        self._reader = self.sock.makefile("rb")

    def shutdown(self) -> None:
        try:
            self._budget.close_socket()
        finally:
            self._reader.close()

    def _create_socket(self, timeout: float | None) -> socket.socket:
        del timeout
        for family, kind, protocol, _, address in _addresses(
            self.host, self.port, self._budget, self._local
        ):
            self._budget.check()
            plain = socket.socket(family, kind, protocol)
            self._budget.socket = plain
            try:
                plain.settimeout(self._budget.remaining())
                plain.connect(address)
                secure = cast(ssl.SSLContext, self.ssl_context).wrap_socket(
                    plain, server_hostname=self.host, do_handshake_on_connect=False
                )
                self._budget.socket = secure
                secure.settimeout(self._budget.remaining())
                secure.do_handshake()
                return secure
            except ssl.SSLError:
                self._budget.close_socket()
                raise
            except OSError:
                self._budget.close_socket()
                self._budget.check()
        raise SourceError("SOURCE_UNAVAILABLE")

    def _command(self, name: str, *args: Any) -> bytes:
        self._budget.check()
        self._budget.requests += 1
        if self._budget.requests > self._budget.limits.max_requests:
            raise SourceError("SOURCE_PROVIDER_LIMIT")
        operation = "_command"  # Required imaplib override point, absent from its public stub.
        return cast(bytes, getattr(super(), operation)(name, *args))

    def read(self, size: int) -> bytes:
        self._budget.check()
        if not self._budget.allow_literal:
            raise SourceError("SOURCE_PROTOCOL_INVALID")
        if (
            not 0 <= size <= self._budget.limits.max_message_bytes
            or self._budget.wire_bytes + size > self._budget.limits.max_wire_bytes
        ):
            raise SourceError("SOURCE_PROVIDER_LIMIT")
        chunks: list[bytes] = []
        remaining = size
        while remaining:
            chunk = self._reader.read(min(remaining, 65_536))
            self._budget.account(len(chunk))
            if not chunk:
                raise SourceError("SOURCE_TRUNCATED")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def readline(self) -> bytes:
        self._budget.check()
        limit = min(
            self._budget.limits.max_line_bytes,
            self._budget.limits.max_wire_bytes - self._budget.wire_bytes,
        )
        line = self._reader.readline(max(0, limit) + 1)
        self._budget.account(len(line))
        if len(line) > limit:
            raise SourceError("SOURCE_PROVIDER_LIMIT")
        if not line.endswith(b"\n"):
            raise SourceError("SOURCE_TRUNCATED")
        return line

    def send(self, data: Buffer) -> None:
        payload = bytes(data)
        self._budget.account(len(payload))
        self.sock.settimeout(self._budget.remaining())
        self.sock.sendall(payload)

    def _log(self, line: str) -> None:
        # imaplib's diagnostic ring otherwise retains raw AUTH continuation data.
        del line

    def _mesg(self, s: str, secs: float | None = None) -> None:
        del s, secs


def _secure_context(context: ssl.SSLContext | None) -> ssl.SSLContext:
    selected = context or ssl.create_default_context()
    if (
        not selected.check_hostname
        or selected.verify_mode != ssl.CERT_REQUIRED
        or selected.minimum_version < ssl.TLSVersion.TLSv1_2
    ):
        raise ValueError("IMAP requires certificate and hostname verified TLS1.2 or newer")
    return selected


def _mailbox(value: str) -> str:
    # IMAP4rev1 modified UTF7; no implicit folder search, SELECT fallback or
    # ENABLE that would change the account/session interpretation.
    result: list[str] = []
    encoded: list[str] = []

    def flush() -> None:
        if encoded:
            text = base64.b64encode("".join(encoded).encode("utf-16-be")).decode().rstrip("=")
            result.append("&" + text.replace("/", ",") + "-")
            encoded.clear()

    for char in value:
        if 32 <= ord(char) <= 126:
            flush()
            result.append("&-" if char == "&" else char)
        else:
            encoded.append(char)
    flush()
    return '"' + "".join(result).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _response_number(client: _BoundedIMAP, name: str) -> int:
    _, data = client.response(name)
    if (
        len(data) != 1
        or not isinstance(data[0], bytes)
        or not re.fullmatch(rb"[0-9]{1,10}", data[0])
    ):
        raise SourceError("SOURCE_PROTOCOL_INVALID")
    value = int(data[0])
    if not 1 <= value <= 4_294_967_295:
        raise SourceError("SOURCE_PROTOCOL_INVALID")
    return value


class ImapSource:
    def __init__(
        self,
        policy: ImapSourcePolicy,
        limits: SourceLimits | None = None,
        *,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._policy, self._limits = policy, limits or SourceLimits()
        self._context = _secure_context(ssl_context)
        self.source_identity = hashlib.sha256(
            json.dumps(
                {
                    "host": policy.host,
                    "port": policy.port,
                    "folder": policy.folder,
                    "account_identity": policy.account_identity,
                    "username": policy.username,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    @contextmanager
    def _session(self, budget: _Budget) -> Iterator[tuple[_BoundedIMAP, int, int]]:
        client: _BoundedIMAP | None = None
        watcher = threading.Thread(target=budget.watch, daemon=True)
        watcher.start()
        try:
            budget.check()
            client = _BoundedIMAP(self._policy, self._context, budget)
            mechanism = "PLAIN" if self._policy.auth == "plain" else "XOAUTH2"
            if f"AUTH={mechanism}" not in client.capabilities:
                raise SourceError("AUTH_REQUIRED")
            secret = self._policy.credential.get_secret_value()
            username = self._policy.username
            response = (
                ("\x00" + username + "\x00" + secret).encode()
                if mechanism == "PLAIN"
                else ("user=" + username + "\x01auth=Bearer " + secret + "\x01\x01").encode()
            )
            used = False

            def auth_response(challenge: bytes) -> bytes:
                nonlocal used
                del challenge
                if used:
                    return b""
                used = True
                return response

            try:
                client.authenticate(mechanism, auth_response)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                raise SourceError("RECONNECT_REQUIRED") from None
            status, _ = client.select(_mailbox(self._policy.folder), readonly=True)
            if status != "OK":
                raise SourceError("SOURCE_FOLDER_UNAVAILABLE")
            if "READ-ONLY" not in client.untagged_responses:
                raise SourceError("SOURCE_READONLY_REQUIRED")
            validity = _response_number(client, "UIDVALIDITY")
            next_uid = _response_number(client, "UIDNEXT")
            yield client, validity, next_uid
            changed = client.untagged_responses.get("UIDVALIDITY")
            if changed and any(value != str(validity).encode() for value in changed):
                raise SourceError("UIDVALIDITY_CHANGED")
            budget.check()
        except SourceError:
            raise
        except ssl.SSLCertVerificationError:
            raise SourceError("SOURCE_TLS_INVALID") from None
        except ssl.SSLError:
            budget.check()
            raise SourceError("SOURCE_TLS_INVALID") from None
        except (OSError, EOFError, imaplib.IMAP4.abort):
            budget.check()
            raise SourceError("SOURCE_UNAVAILABLE") from None
        except (imaplib.IMAP4.error, UnicodeError, ValueError, TypeError):
            budget.check()
            raise SourceError("SOURCE_PROTOCOL_INVALID") from None
        finally:
            budget.stopped.set()
            if client is None:
                budget.close_socket()
            else:
                client.shutdown()
            watcher.join(timeout=0.2)

    def _bound(self, identity: str) -> None:
        if identity != self.source_identity:
            raise SourceError("SOURCE_BINDING_MISMATCH")

    @staticmethod
    def _sizes(client: _BoundedIMAP, uids: list[int], limits: SourceLimits) -> dict[int, int]:
        status, rows = client.uid("FETCH", ",".join(map(str, uids)), "(UID RFC822.SIZE)")
        if status != "OK":
            raise SourceError("SOURCE_UNAVAILABLE")
        result: dict[int, int] = {}
        for row in rows:
            if row is None:
                continue
            match = _UID_SIZE.fullmatch(row) if isinstance(row, bytes) else None
            if match is None:
                raise SourceError("SOURCE_PROTOCOL_INVALID")
            uid, size = (
                (int(match[1]), int(match[2])) if match[1] else (int(match[4]), int(match[3]))
            )
            if uid not in uids or uid in result:
                raise SourceError("SOURCE_PROTOCOL_INVALID")
            if size > limits.max_message_bytes:
                raise SourceError("SOURCE_PROVIDER_LIMIT")
            result[uid] = size
        return result

    def capture_cursor(self, *, cancelled: _Cancelled | None = None) -> SourceCursor:
        """Capture the first new-mail UID without searching or fetching old mail.

        This is a readonly account/folder epoch watermark, not consumption or a
        grant. The parent persists it only under reviewed ``new_only`` authority.
        """
        budget = _Budget(self._limits, cancelled)
        with self._session(budget) as (_, validity, next_uid):
            return SourceCursor(self.source_identity, validity, next_uid)

    def list_page(
        self,
        cursor: SourceCursor | None = None,
        *,
        limit: int = 100,
        cancelled: _Cancelled | None = None,
    ) -> SourcePage:
        if type(limit) is not int or not 1 <= limit <= self._limits.max_page_items:
            raise SourceError("SOURCE_ARGUMENT_INVALID")
        if cursor is not None:
            self._bound(cursor.source_identity)
        budget = _Budget(self._limits, cancelled)
        with self._session(budget) as (client, validity, next_uid):
            if cursor is not None and cursor.uidvalidity != validity:
                raise SourceError("UIDVALIDITY_CHANGED")
            lower = cursor.next_uid if cursor is not None else 1
            snapshot_upper = (
                cursor.scan_upper_uid
                if cursor and cursor.scan_upper_uid is not None
                else next_uid - 1
            )
            if lower > snapshot_upper:
                return SourcePage(
                    (), SourceCursor(self.source_identity, validity, lower), snapshot_upper
                )
            upper = min(snapshot_upper, lower + self._limits.max_uid_window - 1)
            status, rows = client.uid("SEARCH", "UID", f"{lower}:{upper}")
            if status != "OK" or len(rows) != 1 or not isinstance(rows[0], bytes):
                raise SourceError("SOURCE_PROTOCOL_INVALID")
            tokens = rows[0].split()
            if len(tokens) > self._limits.max_uid_window:
                raise SourceError("SOURCE_PROVIDER_LIMIT")
            if any(re.fullmatch(rb"[0-9]{1,10}", token) is None for token in tokens):
                raise SourceError("SOURCE_PROTOCOL_INVALID")
            uids = [int(token) for token in tokens]
            if len(set(uids)) != len(uids) or any(not lower <= uid <= upper for uid in uids):
                raise SourceError("SOURCE_PROTOCOL_INVALID")
            selected = sorted(uids)[:limit]
            sizes = self._sizes(client, selected, self._limits) if selected else {}
            following = selected[-1] + 1 if len(uids) > len(selected) else upper + 1
            next_cursor = SourceCursor(
                self.source_identity,
                validity,
                following,
                snapshot_upper if following <= snapshot_upper else None,
            )
            return SourcePage(
                tuple(
                    SourceItem(self.source_identity, validity, uid, sizes[uid])
                    for uid in selected
                    if uid in sizes
                ),
                next_cursor,
                snapshot_upper,
            )

    def read_item(
        self, item: SourceItem, *, cancelled: _Cancelled | None = None
    ) -> tuple[SourceAttachment, ...]:
        """Fetch immutable source bytes; artifact format validation is still required."""
        self._bound(item.source_identity)
        if item.size_bytes > self._limits.max_message_bytes:
            raise SourceError("SOURCE_PROVIDER_LIMIT")
        budget = _Budget(self._limits, cancelled)
        with self._session(budget) as (client, validity, _):
            if item.uidvalidity != validity:
                raise SourceError("UIDVALIDITY_CHANGED")
            sizes = self._sizes(client, [item.uid], self._limits)
            if item.uid not in sizes:
                raise SourceError("SOURCE_GONE")
            if sizes[item.uid] != item.size_bytes:
                raise SourceError("SOURCE_CHANGED")
            budget.allow_literal = True
            status, rows = client.uid("FETCH", str(item.uid), "(UID BODY.PEEK[])")
            if status != "OK":
                raise SourceError("SOURCE_UNAVAILABLE")
            literals = [row for row in rows if isinstance(row, tuple)]
            trailers = [row for row in rows if isinstance(row, bytes)]
            if len(literals) != 1 or len(trailers) > 1:
                raise SourceError("SOURCE_TRUNCATED")
            header, data = literals[0]
            match = _BODY.fullmatch(header + b"".join(trailers))
            if match is None or int(match[1] or match[3] or b"0") != item.uid:
                raise SourceError("SOURCE_PROTOCOL_INVALID")
            if len(data) != item.size_bytes or int(match[2]) != len(data):
                raise SourceError("SOURCE_TRUNCATED")
        decoded = _mime_process(data, self._limits, budget)
        result: list[SourceAttachment] = []
        total = 0
        seen_parts: set[str] = set()
        for entry in decoded:
            if set(entry) != {"filename", "media_type", "part", "data"}:
                raise SourceError("SOURCE_MIME_INVALID")
            filename, media, part, content = (
                entry[key] for key in ("filename", "media_type", "part", "data")
            )
            if not all(isinstance(value, str) for value in (filename, media, part, content)):
                raise SourceError("SOURCE_MIME_INVALID")
            _attachment_name(filename, media)
            if (
                len(part) > 32
                or part in seen_parts
                or re.fullmatch(r"[1-9][0-9]*(?:\.[1-9][0-9]*){0,7}", part) is None
                or any(int(index) > self._limits.max_mime_parts for index in part.split("."))
            ):
                raise SourceError("SOURCE_MIME_INVALID")
            seen_parts.add(part)
            if len(content) > 4 * ((self._limits.max_attachment_bytes + 2) // 3):
                raise SourceError("SOURCE_ATTACHMENT_LIMIT")
            try:
                attachment = base64.b64decode(content, validate=True)
            except ValueError:
                raise SourceError("SOURCE_MIME_INVALID") from None
            total += len(attachment)
            if (
                len(attachment) > self._limits.max_attachment_bytes
                or total > self._limits.max_total_attachment_bytes
            ):
                raise SourceError("SOURCE_ATTACHMENT_LIMIT")
            result.append(
                SourceAttachment(
                    filename,
                    media,
                    attachment,
                    SourceReceipt(
                        self.source_identity,
                        self._policy.account_identity,
                        self._policy.folder,
                        item.uidvalidity,
                        item.uid,
                        part,
                        hashlib.sha256(attachment).hexdigest(),
                        len(attachment),
                    ),
                )
            )
        if not result:
            raise SourceError("SOURCE_NO_SUPPORTED_ATTACHMENTS")
        if len(result) > self._limits.max_attachments:
            raise SourceError("SOURCE_ATTACHMENT_LIMIT")
        budget.check()
        return tuple(result)


def _attachment_name(filename: str, media: str) -> None:
    if (
        not 1 <= len(filename) <= 200
        or filename in {".", ".."}
        or any(char in filename for char in ("/", "\\"))
        or re.match(r"^[A-Za-z]:", filename)
        or any(ord(char) < 32 or ord(char) == 127 for char in filename)
    ):
        raise SourceError("SOURCE_FILENAME_INVALID")
    expected = (
        "text/csv"
        if filename.lower().endswith(".csv")
        else XLSX_MEDIA_TYPE
        if filename.lower().endswith(".xlsx")
        else None
    )
    if media != expected or expected is None:
        raise SourceError("SOURCE_ATTACHMENT_TYPE_MISMATCH")


def _parse_mime(data: bytes, caps: SourceLimits) -> list[dict[str, str]]:
    from email import policy
    from email.parser import BytesParser

    if len(data) > caps.max_message_bytes:
        raise SourceError("SOURCE_PROVIDER_LIMIT")
    message = BytesParser(policy=policy.default).parsebytes(data)
    stack: list[tuple[Any, str, int]] = [(message, "", 1)]
    parts = headers = total = 0
    result: list[dict[str, str]] = []
    while stack:
        current, part, depth = stack.pop()
        parts += 1
        if parts > caps.max_mime_parts or depth > caps.max_mime_depth:
            raise SourceError("SOURCE_MIME_LIMIT")
        headers += sum(
            len(name.encode()) + len(str(value).encode()) + 4 for name, value in current.items()
        )
        if headers > caps.max_header_bytes:
            raise SourceError("SOURCE_MIME_LIMIT")
        if current.defects or any(getattr(value, "defects", ()) for value in current.values()):
            raise SourceError("SOURCE_MIME_INVALID")
        if any(
            len(current.get_all(name, [])) > 1
            for name in (
                "Content-Type",
                "Content-Disposition",
                "Content-Transfer-Encoding",
                "MIME-Version",
            )
        ):
            raise SourceError("SOURCE_MIME_INVALID")
        if current.get_content_type() == "message/rfc822":
            raise SourceError("SOURCE_MIME_UNSUPPORTED")
        if current.is_multipart():
            children = list(current.iter_parts())
            stack.extend(
                (child, f"{part}.{index}" if part else str(index), depth + 1)
                for index, child in reversed(list(enumerate(children, 1)))
            )
            continue
        filename = current.get_filename()
        if current.get_content_disposition() != "attachment" or filename is None:
            continue
        if not filename.lower().endswith((".csv", ".xlsx")):
            continue
        media = current.get_content_type()
        _attachment_name(filename, media)
        transfer = current.get("Content-Transfer-Encoding", "7bit").lower()
        if transfer not in {"base64", "quoted-printable", "7bit", "8bit", "binary"}:
            raise SourceError("SOURCE_MIME_UNSUPPORTED")
        raw_payload = current.get_payload()
        if transfer in {"base64", "quoted-printable"}:
            if not isinstance(raw_payload, str):
                raise SourceError("SOURCE_MIME_INVALID")
            try:
                raw_encoded = raw_payload.encode("ascii")
                if transfer == "base64":
                    normalized = re.sub(rb"[ \t\r\n]", b"", raw_encoded)
                    base64.b64decode(normalized, validate=True)
                elif re.search(rb"=(?![0-9A-Fa-f]{2}|\r?\n)", raw_encoded):
                    raise SourceError("SOURCE_MIME_INVALID")
            except (ValueError, UnicodeError):
                raise SourceError("SOURCE_MIME_INVALID") from None
        content = current.get_payload(decode=True)
        if not isinstance(content, bytes) or current.defects:
            raise SourceError("SOURCE_MIME_INVALID")
        total += len(content)
        if len(content) > caps.max_attachment_bytes or total > caps.max_total_attachment_bytes:
            raise SourceError("SOURCE_ATTACHMENT_LIMIT")
        result.append(
            {
                "filename": filename,
                "media_type": media,
                "part": part or "1",
                "data": base64.b64encode(content).decode(),
            }
        )
        if len(result) > caps.max_attachments:
            raise SourceError("SOURCE_ATTACHMENT_LIMIT")
    return result


def _mime_child(connection: Connection, parent_pid: int) -> None:
    scrub_environment()
    silence_output()
    threading.Thread(target=watch_parent, args=(parent_pid,), daemon=True).start()
    try:
        caps = SourceLimits(**json.loads(connection.recv_bytes(4096)))
        if sys.platform.startswith("linux"):
            resource.setrlimit(
                resource.RLIMIT_AS, (caps.parser_memory_bytes, caps.parser_memory_bytes)
            )
        cpu = max(1, math.ceil(caps.timeout_seconds) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        data = connection.recv_bytes(caps.max_message_bytes)
        result = _parse_mime(data, caps)
        encoded = json.dumps({"ok": True, "attachments": result}, ensure_ascii=False).encode()
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if (peak if sys.platform == "darwin" else peak * 1024) > caps.parser_memory_bytes:
            raise SourceError("SOURCE_MIME_MEMORY_LIMIT")
        if len(encoded) > _MIME_REPLY_BYTES:
            raise SourceError("SOURCE_ATTACHMENT_LIMIT")
        connection.send_bytes(encoded)
    except SourceError as error:
        connection.send_bytes(json.dumps({"ok": False, "code": error.code}).encode())
    except MemoryError:
        connection.send_bytes(b'{"ok":false,"code":"SOURCE_MIME_MEMORY_LIMIT"}')
    except BaseException:
        with contextlib.suppress(OSError, ValueError):
            connection.send_bytes(b'{"ok":false,"code":"SOURCE_MIME_INVALID"}')
    finally:
        connection.close()


def _mime_process(data: bytes, caps: SourceLimits, budget: _Budget) -> list[dict[str, str]]:
    budget.check()
    if len(data) > caps.max_message_bytes:
        raise SourceError("SOURCE_PROVIDER_LIMIT")
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_mime_child, args=(child, os.getpid()), daemon=True)
    finished = threading.Event()
    failures: list[str] = []
    try:
        process.start()
    except (OSError, ValueError, AssertionError):
        parent.close()
        child.close()
        process.close()
        raise SourceError("SOURCE_PARSER_UNAVAILABLE") from None
    child.close()

    def monitor() -> None:
        try:
            assert process.pid is not None
            observed = psutil.Process(process.pid)
            while not finished.wait(0.01):
                budget.check()
                try:
                    rss = observed.memory_info().rss
                except psutil.NoSuchProcess:
                    return
                if rss > caps.parser_memory_bytes:
                    raise SourceError("SOURCE_MIME_MEMORY_LIMIT")
        except SourceError as error:
            failures.append(error.code)
            if process.is_alive():
                process.kill()
        except (psutil.Error, OSError, ValueError):
            failures.append("SOURCE_MIME_MONITOR_FAILED")
            if process.is_alive():
                process.kill()

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    try:
        parent.send_bytes(json.dumps(caps.numeric_caps()).encode())
        parent.send_bytes(data)
        reply = json.loads(parent.recv_bytes(_MIME_REPLY_BYTES))
        if failures:
            raise SourceError(failures[0])
        if reply.get("ok") is not True:
            raise SourceError(reply.get("code", "SOURCE_MIME_INVALID"))
        result = reply.get("attachments")
        if (
            not isinstance(result, list)
            or len(result) > caps.max_attachments
            or any(not isinstance(item, dict) for item in result)
        ):
            raise SourceError("SOURCE_MIME_INVALID")
        budget.check()
        return cast(list[dict[str, str]], result)
    except (OSError, EOFError, ValueError, TypeError):
        raise SourceError(failures[0] if failures else "SOURCE_MIME_INVALID") from None
    finally:
        finished.set()
        parent.close()
        watcher.join(timeout=0.2)
        process.join(timeout=0.2)
        if process.is_alive():
            process.kill()
            process.join(timeout=1)
        process.close()
