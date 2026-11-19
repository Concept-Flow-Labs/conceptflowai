"""Local operator erasure journal, authenticated independently of restored metadata.

HMAC authenticates records to an operator-held key. A trusted latest watermark
must be retained outside application backups to detect rollback/truncation.
This local adapter is not a cloud immutable log or a key-management service.
"""

import fcntl
import hashlib
import hmac
import json
import os
import re
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from conceptflowai.operations.backup import BackupError, _directory

ZERO = "0" * 64
MAX_RECORDS = 10_000
MAX_BYTES = 8_388_608
FORMAT = "conceptflowai-erasure-v1"


class ErasureJournalError(Exception):
    pass


@dataclass(frozen=True)
class JournalWatermark:
    sequence: int = 0
    head_hash: str = ZERO

    def __post_init__(self) -> None:
        if (
            type(self.sequence) is not int
            or not 0 <= self.sequence <= MAX_RECORDS
            or not isinstance(self.head_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", self.head_hash) is None
            or (self.sequence == 0) != (self.head_hash == ZERO)
        ):
            raise ErasureJournalError("ERASURE_WATERMARK_INVALID")


@dataclass(frozen=True)
class ErasureEvent:
    workspace_id: UUID
    deletion_job_id: UUID
    generation: UUID
    requested_at: datetime

    def __post_init__(self) -> None:
        if (
            any(
                not isinstance(item, UUID)
                for item in (self.workspace_id, self.deletion_job_id, self.generation)
            )
            or not isinstance(self.requested_at, datetime)
            or self.requested_at.utcoffset() is None
        ):
            raise ErasureJournalError("ERASURE_EVENT_INVALID")

    def payload(self) -> dict[str, str]:
        return {
            "workspace_id": str(self.workspace_id),
            "deletion_job_id": str(self.deletion_job_id),
            "generation": str(self.generation),
            "requested_at": self.requested_at.astimezone(UTC).isoformat(),
        }


@dataclass(frozen=True)
class JournalReceipt:
    event: ErasureEvent
    watermark: JournalWatermark
    entry_hash: str
    key_id: str


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in values}) != len(values):
        raise ErasureJournalError("ERASURE_JOURNAL_INVALID")
    return dict(values)


def _private_file(descriptor: int) -> None:
    details = os.fstat(descriptor)
    if (
        not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or details.st_uid != os.getuid()
        or stat.S_IMODE(details.st_mode) != 0o600
    ):
        raise ErasureJournalError("ERASURE_FILE_PERMISSIONS")


class FileErasureJournal:
    def __init__(self, directory: Path, key_path: Path, key_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", key_id):
            raise ErasureJournalError("ERASURE_KEY_ID_INVALID")
        self.directory, self.key_path, self.key_id = directory, key_path, key_id

    def _key(self) -> bytes:
        try:
            with _directory(self.key_path.parent) as parent:
                descriptor = os.open(
                    self.key_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
                )
                try:
                    _private_file(descriptor)
                    data = os.read(descriptor, 33)
                    if len(data) != 32:
                        raise ErasureJournalError("ERASURE_KEY_INVALID")
                    return data
                finally:
                    os.close(descriptor)
        except (OSError, BackupError):
            raise ErasureJournalError("ERASURE_KEY_UNAVAILABLE") from None

    @contextmanager
    def _locked(self, *, create: bool = False) -> Iterator[tuple[int, int]]:
        descriptor = -1
        try:
            with _directory(self.directory) as parent:
                details = os.fstat(parent)
                if details.st_uid != os.getuid() or stat.S_IMODE(details.st_mode) != 0o700:
                    raise ErasureJournalError("ERASURE_DIRECTORY_PERMISSIONS")
                flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_CREAT if create else 0)
                descriptor = os.open("erasure.jsonl", flags, 0o600, dir_fd=parent)
                _private_file(descriptor)
                deadline = time.monotonic() + 2
                while True:
                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise ErasureJournalError("ERASURE_JOURNAL_BUSY") from None
                        time.sleep(0.01)
                yield descriptor, parent
        except (OSError, BackupError):
            raise ErasureJournalError("ERASURE_JOURNAL_UNAVAILABLE") from None
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def _read(self, descriptor: int, key: bytes) -> list[JournalReceipt]:
        if os.fstat(descriptor).st_size > MAX_BYTES:
            raise ErasureJournalError("ERASURE_JOURNAL_LIMIT")
        os.lseek(descriptor, 0, os.SEEK_SET)
        data = bytearray()
        while chunk := os.read(descriptor, min(65_536, MAX_BYTES + 1 - len(data))):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ErasureJournalError("ERASURE_JOURNAL_LIMIT")
        if data and not data.endswith(b"\n"):
            raise ErasureJournalError("ERASURE_JOURNAL_INCOMPLETE")
        lines = data.splitlines()
        if len(lines) > MAX_RECORDS:
            raise ErasureJournalError("ERASURE_JOURNAL_LIMIT")
        current, receipts = JournalWatermark(), []
        generations: set[UUID] = set()
        for line in lines:
            try:
                if len(line) > 1024:
                    raise ValueError
                row = json.loads(line, object_pairs_hook=_pairs)
                if set(row) != {"format", "sequence", "previous_hash", "key_id", "event", "mac"}:
                    raise ValueError
                body = {name: value for name, value in row.items() if name != "mac"}
                if (
                    row["format"] != FORMAT
                    or row["sequence"] != current.sequence + 1
                    or type(row["sequence"]) is not int
                    or row["previous_hash"] != current.head_hash
                    or row["key_id"] != self.key_id
                    or not isinstance(row["mac"], str)
                    or not hmac.compare_digest(
                        row["mac"], hmac.new(key, _canonical(body), hashlib.sha256).hexdigest()
                    )
                ):
                    raise ValueError
                fields = row["event"]
                if set(fields) != {"workspace_id", "deletion_job_id", "generation", "requested_at"}:
                    raise ValueError
                event = ErasureEvent(
                    UUID(fields["workspace_id"]),
                    UUID(fields["deletion_job_id"]),
                    UUID(fields["generation"]),
                    datetime.fromisoformat(fields["requested_at"]),
                )
                if (
                    event.payload() != fields
                    or event.generation in generations
                    or _canonical(row) != line
                ):
                    raise ValueError
                generations.add(event.generation)
                digest = hashlib.sha256(line).hexdigest()
                current = JournalWatermark(row["sequence"], digest)
                receipts.append(JournalReceipt(event, current, digest, self.key_id))
            except (
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                OverflowError,
                RecursionError,
                UnicodeDecodeError,
            ):
                raise ErasureJournalError("ERASURE_JOURNAL_INVALID") from None
        return receipts

    def verified(self, expected: JournalWatermark) -> tuple[JournalReceipt, ...]:
        key = self._key()
        with self._locked() as (descriptor, _):
            rows = self._read(descriptor, key)
            current = rows[-1].watermark if rows else JournalWatermark()
            if current != expected:
                raise ErasureJournalError("ERASURE_WATERMARK_MISMATCH")
            return tuple(rows)

    def append(self, event: ErasureEvent, expected: JournalWatermark) -> JournalReceipt:
        key = self._key()
        with self._locked(create=True) as (descriptor, parent):
            rows = self._read(descriptor, key)
            current = rows[-1].watermark if rows else JournalWatermark()
            existing = next((row for row in rows if row.event.generation == event.generation), None)
            if existing is not None:
                # Recover only the exact last append whose response was lost.
                previous = rows[-2].watermark if len(rows) > 1 else JournalWatermark()
                if (
                    existing.event != event
                    or existing != rows[-1]
                    or (current != expected and not (existing == rows[-1] and previous == expected))
                ):
                    raise ErasureJournalError("ERASURE_EVENT_CONFLICT")
                return existing
            if current != expected:
                raise ErasureJournalError("ERASURE_WATERMARK_MISMATCH")
            if len(rows) >= MAX_RECORDS:
                raise ErasureJournalError("ERASURE_JOURNAL_LIMIT")
            body = {
                "format": FORMAT,
                "sequence": current.sequence + 1,
                "previous_hash": current.head_hash,
                "key_id": self.key_id,
                "event": event.payload(),
            }
            row = {**body, "mac": hmac.new(key, _canonical(body), hashlib.sha256).hexdigest()}
            encoded = _canonical(row)
            if os.fstat(descriptor).st_size + len(encoded) + 1 > MAX_BYTES:
                raise ErasureJournalError("ERASURE_JOURNAL_LIMIT")
            os.lseek(descriptor, 0, os.SEEK_END)
            remaining = memoryview(encoded + b"\n")
            while remaining:
                written = os.write(descriptor, remaining)
                if written <= 0:
                    raise ErasureJournalError("ERASURE_JOURNAL_UNAVAILABLE")
                remaining = remaining[written:]
            os.fsync(descriptor)
            os.fsync(parent)
            digest = hashlib.sha256(encoded).hexdigest()
            return JournalReceipt(
                event, JournalWatermark(current.sequence + 1, digest), digest, self.key_id
            )
