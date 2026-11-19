"""Read-only checks for an operator-supplied, versioned backup manifest.

Run ``python -m conceptflowai.operations.backup /absolute/path/manifest.json``.
Archive hashing does not prove encryption, key recovery, database consistency,
inventory completeness or restorability. Those remain explicit unverified gates.
No archive is extracted, no external location is contacted, and no key is read.
The cooperative I/O time budget is for local regular files: an operating-system
read on an unsupported stalled network/FUSE filesystem can outlast that budget.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

FORMAT_VERSION = "conceptflowai-backup-v1"
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_ARTIFACTS = 10_000
MAX_ARCHIVE_BYTES = 128 * 1024**3
MAX_TOTAL_ARCHIVE_BYTES = 256 * 1024**3
MAX_ARTIFACT_BYTES = 26_214_400
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
_VERSION = re.compile(r"^[A-Za-z0-9._+~=/\-]{1,1024}$")
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_PATH_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class BackupError(RuntimeError):
    """Safe classified error, never containing manifest values or local paths."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _uuid(value: object) -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise ValueError("A canonical UUID is required.")
    parsed = UUID(value)
    if str(parsed) != value:
        raise ValueError("A canonical UUID is required.")
    return parsed


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("An explicit UTC timestamp is required.")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.year < 1970:
        raise ValueError("The timestamp is outside the supported horizon.")
    return parsed


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError("An opaque operator identifier is required.")
    return value


def _digest(value: str) -> str:
    if not _SHA256.fullmatch(value):
        raise ValueError("A SHA256 fingerprint is required.")
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class ImageFingerprint(_Model):
    component: Literal["application", "postgresql", "objectstore"]
    image_ref: str = Field(repr=False)
    sha256: str

    @field_validator("image_ref")
    @classmethod
    def image(cls, value: str) -> str:
        reference, separator, digest = value.partition("@")
        last = reference.rsplit("/", 1)[-1]
        if (
            not _IMAGE.fullmatch(reference)
            or "://" in value
            or (not separator and (":" not in last or last.endswith((":latest", ":"))))
            or (separator and not re.fullmatch(r"sha256:[0-9a-f]{64}", digest))
            or any(part in {"", ".", ".."} for part in reference.split("/"))
        ):
            raise ValueError("A pinned image reference is required.")
        return value

    _digest = field_validator("sha256")(_digest)

    @model_validator(mode="after")
    def matching_digest(self) -> Self:
        if "@" in self.image_ref and self.image_ref.rsplit("@", 1)[-1] != "sha256:" + self.sha256:
            raise ValueError("The image digest does not match its fingerprint.")
        return self


class KeyReference(_Model):
    """An alias in a separately administered key registry, never key material."""

    reference_id: UUID
    version: str = Field(repr=False)
    purpose: Literal["archive-decryption", "objectstore-decryption", "credential-decryption"]

    _canonical_id = field_validator("reference_id", mode="before")(_uuid)
    _opaque_version = field_validator("version")(_identifier)


class Archive(_Model):
    kind: Literal["postgresql-custom", "silo-native-volume"]
    relative_path: str = Field(min_length=1, max_length=512, repr=False)
    size_bytes: Annotated[int, Field(ge=1, le=MAX_ARCHIVE_BYTES)]
    sha256: str
    externally_encrypted: bool
    key_reference_id: UUID | None

    @field_validator("key_reference_id", mode="before")
    @classmethod
    def key_id(cls, value: object) -> UUID | None:
        return None if value is None else _uuid(value)

    @field_validator("relative_path")
    @classmethod
    def path(cls, value: str) -> str:
        parts = value.split("/")
        if len(parts) > 8 or any(
            part in {".", ".."} or not _PATH_PART.fullmatch(part) for part in parts
        ):
            raise ValueError("A safe relative archive path is required.")
        return value

    _digest = field_validator("sha256")(_digest)

    @model_validator(mode="after")
    def encryption_reference(self) -> Self:
        if self.externally_encrypted != (self.key_reference_id is not None):
            raise ValueError("External encryption requires a separate key reference.")
        return self


class RetainedArtifact(_Model):
    key: str = Field(min_length=1, max_length=100, repr=False)
    version_id: str = Field(repr=False)
    sha256: str
    size_bytes: Annotated[int, Field(ge=1, le=MAX_ARTIFACT_BYTES)]

    @field_validator("key")
    @classmethod
    def artifact_key(cls, value: str) -> str:
        parts = value.split("/")
        if len(parts) != 3 or parts[0] != "artifacts":
            raise ValueError("An exact private artifact key is required.")
        _uuid(parts[1])
        _uuid(parts[2])
        return value

    @field_validator("version_id")
    @classmethod
    def version(cls, value: str) -> str:
        if not _VERSION.fullmatch(value) or value in {"null", ".", ".."} or value.startswith("//"):
            raise ValueError("A non-null opaque object version is required.")
        return value

    _digest = field_validator("sha256")(_digest)


class BackupManifest(_Model):
    """Declarations are validated, not independently authenticated or attested."""

    format_version: Literal["conceptflowai-backup-v1"]
    backup_id: UUID
    deployment_id: UUID
    snapshot_at: datetime
    completed_at: datetime
    migration_head: str
    images: Annotated[tuple[ImageFingerprint, ...], Field(min_length=1, max_length=3)]
    archives: Annotated[tuple[Archive, ...], Field(min_length=1, max_length=2)]
    required_artifacts: Annotated[tuple[RetainedArtifact, ...], Field(max_length=MAX_ARTIFACTS)]
    required_artifact_count: Annotated[int, Field(ge=0, le=MAX_ARTIFACTS)]
    required_inventory_complete: bool
    storage_quiesced: bool
    key_references: Annotated[tuple[KeyReference, ...], Field(max_length=32)]

    _canonical_ids = field_validator("backup_id", "deployment_id", mode="before")(_uuid)
    _utc_dates = field_validator("snapshot_at", "completed_at", mode="before")(_timestamp)
    _migration = field_validator("migration_head")(_identifier)

    @field_validator("images", "archives", "required_artifacts", "key_references", mode="before")
    @classmethod
    def arrays(cls, value: object) -> object:
        # JSON arrays have one canonical representation; strict models avoid coercion elsewhere.
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def cross_references(self) -> Self:
        if self.snapshot_at > self.completed_at:
            raise ValueError("The snapshot must precede completion.")
        if len({image.component for image in self.images}) != len(self.images):
            raise ValueError("Duplicate image component.")
        if len({archive.kind for archive in self.archives}) != len(self.archives):
            raise ValueError("Duplicate archive kind.")
        if len({archive.relative_path for archive in self.archives}) != len(self.archives):
            raise ValueError("Duplicate archive path.")
        if sum(archive.size_bytes for archive in self.archives) > MAX_TOTAL_ARCHIVE_BYTES:
            raise ValueError("The archive set exceeds the byte limit.")
        keys = {key.reference_id: key for key in self.key_references}
        if len(keys) != len(self.key_references):
            raise ValueError("Duplicate key reference.")
        for archive in self.archives:
            if archive.key_reference_id is not None and (
                archive.key_reference_id not in keys
                or keys[archive.key_reference_id].purpose != "archive-decryption"
            ):
                raise ValueError("The archive key reference is unresolved.")
        inventory = {(item.key, item.version_id) for item in self.required_artifacts}
        if len(inventory) != len(self.required_artifacts):
            raise ValueError("Duplicate retained object version.")
        if self.required_artifact_count != len(self.required_artifacts):
            raise ValueError("The inventory count does not match the manifest.")
        return self


@dataclass(frozen=True)
class BackupCheckReport:
    backup_id: str
    checked_at: str
    status: Literal["incomplete"]
    local_integrity_passed: bool
    archive_count: int
    archive_bytes: int
    required_artifact_count: int
    snapshot_age_seconds: int
    external_encryption: Literal["declared-unverified", "not-declared-for-all-archives"]
    key_availability: Literal["not-checked"]
    gates: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise BackupError("BACKUP_DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _constant(_: str) -> object:
    raise BackupError("BACKUP_INVALID_JSON")


def _decode(data: bytes) -> BackupManifest:
    if not 0 < len(data) <= MAX_MANIFEST_BYTES:
        raise BackupError("BACKUP_MANIFEST_LIMIT")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
        pending: list[tuple[object, int]] = [(value, 0)]
        nodes = 0
        while pending:
            current, depth = pending.pop()
            nodes += 1
            if depth > 12 or nodes > 100_000:
                raise BackupError("BACKUP_MANIFEST_LIMIT")
            if isinstance(current, dict):
                pending.extend((child, depth + 1) for child in current.values())
            elif isinstance(current, list):
                pending.extend((child, depth + 1) for child in current)
        return BackupManifest.model_validate(value)
    except BackupError:
        raise
    except (UnicodeError, ValueError, RecursionError, ValidationError, TypeError, OverflowError):
        raise BackupError("BACKUP_MANIFEST_INVALID") from None


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    """Open every component without following links, including the supplied root."""
    absolute = path.absolute()
    if ".." in absolute.parts:
        raise BackupError("BACKUP_PATH_UNSAFE")
    descriptor = -1
    try:
        descriptor = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in absolute.parts[1:]:
            next_descriptor = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
            )
            os.close(descriptor)
            descriptor = next_descriptor
        yield descriptor
    except OSError:
        raise BackupError("BACKUP_PATH_UNSAFE") from None
    finally:
        if descriptor != -1:
            os.close(descriptor)


@contextmanager
def _file(root: int, relative: str) -> Iterator[int]:
    descriptor = -1
    parent = os.dup(root)
    try:
        parts = relative.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise BackupError("BACKUP_PATH_UNSAFE")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        file_stat = os.fstat(descriptor)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
            raise BackupError("BACKUP_FILE_UNSAFE")
        yield descriptor
    except OSError:
        raise BackupError("BACKUP_FILE_UNAVAILABLE") from None
    finally:
        os.close(parent)
        if descriptor != -1:
            os.close(descriptor)


def _read_manifest(root: int, name: str) -> BackupManifest:
    with _file(root, name) as descriptor:
        before = os.fstat(descriptor)
        if before.st_size > MAX_MANIFEST_BYTES:
            raise BackupError("BACKUP_MANIFEST_LIMIT")
        data = os.read(descriptor, MAX_MANIFEST_BYTES + 1)
        after = os.fstat(descriptor)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) or len(data) != before.st_size:
            raise BackupError("BACKUP_FILE_CHANGED")
        return _decode(data)


def load_manifest(path: Path) -> BackupManifest:
    """Validate a bounded local manifest; no archive reads or freshness claims."""
    with _directory(path.parent) as root:
        return _read_manifest(root, path.name)


def _check_archive(root: int, archive: Archive, deadline: float) -> tuple[int, int]:
    with _file(root, archive.relative_path) as descriptor:
        before = os.fstat(descriptor)
        if before.st_size != archive.size_bytes:
            raise BackupError("BACKUP_ARCHIVE_SIZE_MISMATCH")
        digest = hashlib.sha256()
        total = 0
        while True:
            if monotonic() >= deadline:
                raise BackupError("BACKUP_CHECK_TIMEOUT")
            chunk = os.read(descriptor, min(1024 * 1024, archive.size_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > archive.size_bytes:
                raise BackupError("BACKUP_FILE_CHANGED")
            digest.update(chunk)
        after = os.fstat(descriptor)
        if total != archive.size_bytes or (
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise BackupError("BACKUP_FILE_CHANGED")
        if digest.hexdigest() != archive.sha256:
            raise BackupError("BACKUP_ARCHIVE_DIGEST_MISMATCH")
        return before.st_dev, before.st_ino


def check_backup(
    manifest_path: Path,
    *,
    now: datetime | None = None,
    max_age_seconds: int = 86_400,
    timeout_seconds: int = 60,
) -> BackupCheckReport:
    """Hash bounded archives without extraction or network/credential access.

    ``max_age_seconds`` is an operator freshness threshold, not a measured RPO.
    A successful local check remains incomplete until independent recovery gates
    have actually been exercised. The manifest itself is not authenticated here.
    """
    if (
        type(max_age_seconds) is not int
        or not 1 <= max_age_seconds <= 2_592_000
        or type(timeout_seconds) is not int
        or not 1 <= timeout_seconds <= 300
    ):
        raise BackupError("BACKUP_CHECK_LIMIT_INVALID")
    checked_at = datetime.now(UTC) if now is None else now
    if not isinstance(checked_at, datetime) or checked_at.utcoffset() is None:
        raise BackupError("BACKUP_CHECK_TIME_INVALID")
    checked_at = checked_at.astimezone(UTC)
    deadline = monotonic() + timeout_seconds
    with _directory(manifest_path.parent) as root:
        manifest = _read_manifest(root, manifest_path.name)
        if (manifest.completed_at - checked_at).total_seconds() > 300:
            raise BackupError("BACKUP_TIMESTAMP_FUTURE")
        identities: set[tuple[int, int]] = set()
        for archive in manifest.archives:
            identity = _check_archive(root, archive, deadline)
            if identity in identities:
                raise BackupError("BACKUP_DUPLICATE_ARCHIVE_FILE")
            identities.add(identity)
    age = max(0, int((checked_at - manifest.snapshot_at).total_seconds()))
    gates = [
        "MANIFEST_AUTHENTICITY_NOT_VERIFIED",
        "IMAGE_DIGEST_BINDING_NOT_VERIFIED",
        "SNAPSHOT_ALIGNMENT_AND_QUIESCENCE_NOT_VERIFIED",
        "EXTERNAL_ENCRYPTION_NOT_VERIFIED",
        "KEY_RECOVERY_NOT_VERIFIED",
        "DATABASE_INVENTORY_NOT_VERIFIED",
        "RETAINED_ARTIFACT_RETRIEVAL_NOT_VERIFIED",
        "DATABASE_RESTORE_NOT_VERIFIED",
        "NATIVE_OBJECTSTORE_RESTORE_NOT_VERIFIED",
        "OLD_DEPLOYMENT_FENCE_NOT_VERIFIED",
        "EXTERNAL_EFFECT_RECONCILIATION_NOT_VERIFIED",
    ]
    if age > max_age_seconds:
        gates.append("BACKUP_STALE")
    if not manifest.required_inventory_complete:
        gates.append("REQUIRED_INVENTORY_DECLARED_INCOMPLETE")
    if not manifest.storage_quiesced:
        gates.append("STORAGE_NOT_DECLARED_QUIESCED")
    if {archive.kind for archive in manifest.archives} != {
        "postgresql-custom",
        "silo-native-volume",
    }:
        gates.append("ARCHIVE_SET_INCOMPLETE")
    if {image.component for image in manifest.images} != {
        "application",
        "postgresql",
        "objectstore",
    }:
        gates.append("IMAGE_SET_INCOMPLETE")
    encrypted = all(archive.externally_encrypted for archive in manifest.archives)
    if not encrypted:
        gates.append("EXTERNAL_ENCRYPTION_NOT_DECLARED_FOR_ALL_ARCHIVES")
    return BackupCheckReport(
        backup_id=str(manifest.backup_id),
        checked_at=checked_at.isoformat(),
        status="incomplete",
        local_integrity_passed=True,
        archive_count=len(manifest.archives),
        archive_bytes=sum(archive.size_bytes for archive in manifest.archives),
        required_artifact_count=manifest.required_artifact_count,
        snapshot_age_seconds=age,
        external_encryption=(
            "declared-unverified" if encrypted else "not-declared-for-all-archives"
        ),
        key_availability="not-checked",
        gates=tuple(gates),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--max-age-seconds", type=int, default=86_400)
    parser.add_argument("--timeout-seconds", type=int, default=60)
    arguments = parser.parse_args(argv)
    try:
        report = check_backup(
            arguments.manifest,
            max_age_seconds=arguments.max_age_seconds,
            timeout_seconds=arguments.timeout_seconds,
        )
    except BackupError as error:
        print(json.dumps({"status": "failed", "code": error.code}))
        return 1
    print(json.dumps(report.as_dict(), sort_keys=True))
    return 2


if __name__ == "__main__":
    sys.exit(main())
