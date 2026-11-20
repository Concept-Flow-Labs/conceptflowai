"""Private immutable local objects and expiring, method-bound HTTP capabilities.

The standalone profile trusts the local OS account. Every object access still
uses canonical IDs, owner-only files, no-follow directory descriptors, exact
versions and bounded checksums; no request is mapped to an arbitrary file path.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import stat
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

from conceptflowai.artifacts.formats import UPLOAD_PROFILES
from conceptflowai.artifacts.storage import (
    MAX_LISTED_VERSIONS,
    MAX_UPLOAD_BYTES,
    MAX_URL_TTL_SECONDS,
    ObjectVersion,
    SignedUpload,
    StorageError,
    StorageLimitExceeded,
    StorageMissing,
    StoredObject,
    VersionCursor,
    VersionPage,
    _key,
    _prefix,
    _ttl,
)

_FORMAT = b"conceptflowai-local-storage-v1\n"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,4096}\.[A-Za-z0-9_-]{43}")
_PENDING = re.compile(r"\.pending-([0-9]{1,16})-[0-9a-f]{32}")
_GENERATED_TYPES = {"application/pdf", "application/vnd.conceptflowai.table+json"}
_PRIVATE = os.O_NOFOLLOW | os.O_CLOEXEC
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | _PRIVATE


class StorageCapabilityError(StorageError):
    """Invalid, expired, replayed or method-mismatched bearer capability."""


class StorageUploadRejected(StorageError):
    """Upload bytes or headers do not match the authorized reservation."""


@contextmanager
def _operation() -> Iterator[None]:
    try:
        yield
    except StorageError:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        raise StorageError() from None


def _uuid(value: Any) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError
    return value


def _private_file(descriptor: int) -> os.stat_result:
    result = os.fstat(descriptor)
    if (
        not stat.S_ISREG(result.st_mode)
        or result.st_uid != os.geteuid()
        or result.st_mode & 0o077
        or result.st_nlink != 1
    ):
        raise StorageError()
    return result


def _private_directory(descriptor: int) -> None:
    result = os.fstat(descriptor)
    if not stat.S_ISDIR(result.st_mode) or result.st_uid != os.geteuid() or result.st_mode & 0o077:
        raise StorageError()


def _read_file(directory: int, name: str, limit: int) -> bytes:
    descriptor = os.open(name, os.O_RDONLY | _PRIVATE, dir_fd=directory)
    try:
        before = _private_file(descriptor)
        if before.st_size > limit:
            raise StorageLimitExceeded()
        result = bytearray()
        while len(result) <= limit:
            chunk = os.read(descriptor, min(65_536, limit + 1 - len(result)))
            if not chunk:
                break
            result.extend(chunk)
        after = _private_file(descriptor)
        if len(result) > limit:
            raise StorageLimitExceeded()
        if len(result) != before.st_size or (
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise StorageError()
        return bytes(result)
    finally:
        os.close(descriptor)


def _write_file(directory: int, name: str, data: bytes) -> None:
    descriptor = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _PRIVATE, 0o600, dir_fd=directory
    )
    try:
        _private_file(descriptor)
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise StorageError()
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _json(data: bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name, value in pairs:
            if name in result:
                raise ValueError
            result[name] = value
        return result

    def invalid(value: str) -> Any:
        raise ValueError

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


@dataclass(frozen=True)
class _Capability:
    method: str
    key: str = field(repr=False)
    version: str
    issued_at: int
    expires_at: int
    size: int | None = None
    media_type: str | None = None
    sha256: str | None = field(default=None, repr=False)
    file_name: str | None = field(default=None, repr=False)


class LocalStorage:
    """ObjectStorage adapter for one private standalone installation."""

    def __init__(
        self,
        directory: Path,
        public_origin: str,
        signing_key: bytes,
        timeout_seconds: float = 5,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        with _operation():
            parsed = urlsplit(public_origin)
            _ = parsed.port
            if (
                not directory.is_absolute()
                or ".." in directory.parts
                or parsed.scheme not in {"http", "https"}
                or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
                or any(ord(c) < 33 or ord(c) == 127 for c in public_origin)
                or not isinstance(signing_key, bytes)
                or len(signing_key) != 32
                or not 0 < timeout_seconds <= 30
            ):
                raise StorageError()
            self.directory = directory
            self.public_origin = public_origin.rstrip("/")
            self._signing_key, self._clock = signing_key, clock
            self.timeout_seconds, self._closed = timeout_seconds, False
            with (
                self._absolute_directory(directory.parent) as parent,
                contextlib.suppress(FileExistsError),
            ):
                os.mkdir(directory.name, 0o700, dir_fd=parent)
            with self._directory() as root, os.scandir(root) as entries:
                names = {entry.name for entry in entries}
                if ".format" not in names and names - {".lock"}:
                    raise StorageError()
            with self._locked() as root:
                try:
                    marker = _read_file(root, ".format", 100)
                except FileNotFoundError:
                    _write_file(root, ".format", _FORMAT)
                    _write_file(root, ".sequence", b"0\n")
                    os.fsync(root)
                else:
                    if (
                        marker != _FORMAT
                        or re.fullmatch(rb"[0-9]{1,16}\n", _read_file(root, ".sequence", 32))
                        is None
                    ):
                        raise StorageError()

    @staticmethod
    @contextmanager
    def _absolute_directory(path: Path) -> Iterator[int]:
        descriptor = os.open("/", _DIRECTORY)
        try:
            for part in path.parts[1:]:
                following = os.open(part, _DIRECTORY, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = following
            yield descriptor
        finally:
            os.close(descriptor)

    @contextmanager
    def _directory(self, *parts: str, create: bool = False) -> Iterator[int]:
        if self._closed:
            raise StorageError()
        with self._absolute_directory(self.directory) as root:
            _private_directory(root)
            descriptor = os.dup(root)
            try:
                for part in parts:
                    if create:
                        with contextlib.suppress(FileExistsError):
                            os.mkdir(part, 0o700, dir_fd=descriptor)
                    following = os.open(part, _DIRECTORY, dir_fd=descriptor)
                    try:
                        _private_directory(following)
                    except BaseException:
                        os.close(following)
                        raise
                    os.close(descriptor)
                    descriptor = following
                yield descriptor
            finally:
                os.close(descriptor)

    @contextmanager
    def _locked(self, *, exclusive: bool = True) -> Iterator[int]:
        with self._directory() as root:
            descriptor = os.open(".lock", os.O_RDWR | os.O_CREAT | _PRIVATE, 0o600, dir_fd=root)
            try:
                _private_file(descriptor)
                fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                yield root
            finally:
                os.close(descriptor)

    def _sign(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        value = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        signature = (
            base64.urlsafe_b64encode(hmac.digest(self._signing_key, raw, "sha256"))
            .decode()
            .rstrip("=")
        )
        return self.public_origin + "/api/v1/local-storage/object?token=" + value + "." + signature

    def _capability(self, token: str, method: str) -> _Capability:
        try:
            if not isinstance(token, str) or _TOKEN.fullmatch(token) is None:
                raise ValueError
            value, signature = token.split(".")
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            supplied = base64.urlsafe_b64decode(signature + "=")
            if (
                base64.urlsafe_b64encode(raw).decode().rstrip("=") != value
                or base64.urlsafe_b64encode(supplied).decode().rstrip("=") != signature
            ):
                raise ValueError
            if not hmac.compare_digest(supplied, hmac.digest(self._signing_key, raw, "sha256")):
                raise ValueError
            data = _json(raw)
            shared = {"format", "method", "key", "version", "issued_at", "expires_at"}
            expected = shared | (
                {"size", "media_type", "sha256"} if method == "PUT" else {"file_name"}
            )
            if (
                not isinstance(data, dict)
                or set(data) != expected
                or data["format"] != "local-storage-v1"
                or data["method"] != method
            ):
                raise ValueError
            _key(data["key"])
            _uuid(data["version"])
            issued, expiry = data["issued_at"], data["expires_at"]
            now = self._clock()
            if (
                type(issued) is not int
                or type(expiry) is not int
                or not 0 < expiry - issued <= MAX_URL_TTL_SECONDS
                or not issued <= now < expiry
            ):
                raise ValueError
            if method == "PUT":
                if (
                    type(data["size"]) is not int
                    or not 0 < data["size"] <= MAX_UPLOAD_BYTES
                    or data["media_type"] not in UPLOAD_PROFILES
                    or not isinstance(data["sha256"], str)
                    or _DIGEST.fullmatch(data["sha256"]) is None
                ):
                    raise ValueError
            elif not self._file_name(data["file_name"]):
                raise ValueError
            return _Capability(**{k: v for k, v in data.items() if k != "format"})
        except (ValueError, TypeError, KeyError, StorageError, UnicodeError):
            raise StorageCapabilityError() from None

    @staticmethod
    def _file_name(value: Any) -> bool:
        return (
            isinstance(value, str)
            and 1 <= len(value) <= 200
            and not any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
        )

    def presign_upload(
        self, key: str, size_bytes: int, media_type: str, sha256_hex: str, ttl_seconds: int
    ) -> SignedUpload:
        with _operation():
            _key(key)
            _ttl(ttl_seconds)
            if (
                type(size_bytes) is not int
                or not 0 < size_bytes <= MAX_UPLOAD_BYTES
                or media_type not in UPLOAD_PROFILES
                or not isinstance(sha256_hex, str)
                or _DIGEST.fullmatch(sha256_hex) is None
            ):
                raise StorageError()
            self.check_ready()
            now = int(self._clock())
            url = self._sign(
                {
                    "format": "local-storage-v1",
                    "method": "PUT",
                    "key": key,
                    "version": str(uuid4()),
                    "issued_at": now,
                    "expires_at": now + ttl_seconds,
                    "size": size_bytes,
                    "media_type": media_type,
                    "sha256": sha256_hex,
                }
            )
            return SignedUpload(
                url,
                {
                    "Content-Length": str(size_bytes),
                    "Content-Type": media_type,
                    "x-amz-checksum-sha256": base64.b64encode(bytes.fromhex(sha256_hex)).decode(),
                },
            )

    def begin_upload(self, token: str, headers: Mapping[str, str]) -> UploadWriter:
        with _operation():
            capability = self._capability(token, "PUT")
            lower = {name.lower(): value for name, value in headers.items()}
            length = lower.get("content-length")
            if (
                lower.get("content-type") != capability.media_type
                or lower.get("x-amz-checksum-sha256")
                != base64.b64encode(bytes.fromhex(capability.sha256 or "")).decode()
                or length is not None
                and length != str(capability.size)
            ):
                raise StorageUploadRejected()
            return UploadWriter(self, capability, token)

    def _sequence(self, root: int) -> int:
        raw = _read_file(root, ".sequence", 32)
        if re.fullmatch(rb"[0-9]{1,16}\n", raw) is None:
            raise StorageError()
        previous = int(raw)
        following = previous + 1
        if following > 9_007_199_254_740_991:
            raise StorageError()
        temporary = ".sequence-" + uuid4().hex
        _write_file(root, temporary, (str(following) + "\n").encode())
        os.replace(temporary, ".sequence", src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
        return following

    def _put(self, key: str, data: bytes, media_type: str, supported: set[str]) -> StoredObject:
        with _operation():
            _key(key)
            if (
                not isinstance(data, bytes)
                or not 0 < len(data) <= MAX_UPLOAD_BYTES
                or media_type not in supported
            ):
                raise StorageError()
            now = int(self._clock())
            capability = _Capability(
                "PUT",
                key,
                str(uuid4()),
                now,
                now + MAX_URL_TTL_SECONDS,
                len(data),
                media_type,
                hashlib.sha256(data).hexdigest(),
            )
            writer = UploadWriter(self, capability)
            try:
                writer.write(data)
                return writer.finish()
            finally:
                writer.close()

    def put_source(self, key: str, data: bytes, media_type: str) -> StoredObject:
        return self._put(key, data, media_type, set(UPLOAD_PROFILES))

    def put_generated(self, key: str, data: bytes, media_type: str) -> StoredObject:
        return self._put(key, data, media_type, _GENERATED_TYPES)

    def _metadata(self, directory: int, key: str, version: str) -> tuple[StoredObject, int, str]:
        data = _json(_read_file(directory, "metadata.json", 2048))
        if (
            not isinstance(data, dict)
            or set(data)
            != {"key", "version", "size", "media_type", "created_ns", "sequence", "sha256"}
            or data["key"] != key
            or data["version"] != version
            or type(data["size"]) is not int
            or not 0 < data["size"] <= MAX_UPLOAD_BYTES
            or data["media_type"] not in set(UPLOAD_PROFILES) | _GENERATED_TYPES
            or type(data["created_ns"]) is not int
            or type(data["sequence"]) is not int
            or data["sequence"] < 1
            or not isinstance(data["sha256"], str)
            or _DIGEST.fullmatch(data["sha256"]) is None
        ):
            raise StorageError()
        modified = datetime.fromtimestamp(data["created_ns"] / 1_000_000_000, UTC)
        return (
            StoredObject(key, version, data["size"], data["media_type"], modified),
            data["sequence"],
            data["sha256"],
        )

    def _all(self, prefix: str) -> list[tuple[ObjectVersion, int]]:
        _prefix(prefix)
        found: list[tuple[ObjectVersion, int]] = []
        try:
            with self._directory("objects") as objects:
                workspaces = sorted(entry.name for entry in os.scandir(objects))
        except FileNotFoundError:
            return found
        for workspace in workspaces:
            _uuid(workspace)
            if prefix != "artifacts/" and prefix != f"artifacts/{workspace}/":
                continue
            with self._directory("objects", workspace) as parent:
                artifacts = sorted(entry.name for entry in os.scandir(parent))
            for artifact in artifacts:
                _uuid(artifact)
                key = f"artifacts/{workspace}/{artifact}"
                with self._directory("objects", workspace, artifact) as parent:
                    versions = sorted(
                        entry.name
                        for entry in os.scandir(parent)
                        if not entry.name.startswith(".pending-")
                    )
                for version in versions:
                    _uuid(version)
                    with self._directory("objects", workspace, artifact, version) as directory:
                        try:
                            meta, sequence, _ = self._metadata(directory, key, version)
                        except FileNotFoundError:
                            if list(os.scandir(directory)):
                                raise StorageError() from None
                            continue
                    found.append((ObjectVersion(key, version, meta.last_modified), sequence))
                    if len(found) > MAX_LISTED_VERSIONS:
                        raise StorageError()
        return found

    def head(self, key: str) -> StoredObject:
        with _operation():
            _key(key)
            with self._locked(exclusive=False):
                pieces = key.split("/")[1:]
                try:
                    with self._directory("objects", *pieces) as parent:
                        versions = [
                            entry.name
                            for entry in os.scandir(parent)
                            if not entry.name.startswith(".pending-")
                        ]
                except FileNotFoundError:
                    raise StorageMissing() from None
                selected: tuple[StoredObject, int] | None = None
                for version in versions:
                    _uuid(version)
                    with self._directory("objects", *pieces, version) as directory:
                        try:
                            meta, sequence, _ = self._metadata(directory, key, version)
                        except FileNotFoundError:
                            if list(os.scandir(directory)):
                                raise StorageError() from None
                            continue
                        descriptor = os.open("data", os.O_RDONLY | _PRIVATE, dir_fd=directory)
                        try:
                            if _private_file(descriptor).st_size != meta.size_bytes:
                                raise StorageError()
                        finally:
                            os.close(descriptor)
                    if selected is None or selected[1] < sequence:
                        selected = meta, sequence
                if selected is None:
                    raise StorageMissing()
                return selected[0]

    def read(self, key: str, version_id: str, max_bytes: int) -> bytes:
        with _operation():
            _key(key)
            _uuid(version_id)
            if type(max_bytes) is not int or not 0 < max_bytes <= MAX_UPLOAD_BYTES:
                raise StorageError()
            started = time.monotonic()
            try:
                with self._directory("objects", *key.split("/")[1:], version_id) as directory:
                    meta, _, digest = self._metadata(directory, key, version_id)
                    if meta.size_bytes > max_bytes:
                        raise StorageLimitExceeded()
                    data = _read_file(directory, "data", max_bytes)
            except FileNotFoundError:
                raise StorageMissing() from None
            if (
                len(data) != meta.size_bytes
                or hashlib.sha256(data).hexdigest() != digest
                or time.monotonic() - started > self.timeout_seconds
            ):
                raise StorageError()
            return data

    def presign_download(self, key: str, version_id: str, file_name: str, ttl_seconds: int) -> str:
        with _operation():
            _key(key)
            _uuid(version_id)
            _ttl(ttl_seconds)
            if not self._file_name(file_name):
                raise StorageError()
            self.check_ready()
            now = int(self._clock())
            return self._sign(
                {
                    "format": "local-storage-v1",
                    "method": "GET",
                    "key": key,
                    "version": version_id,
                    "issued_at": now,
                    "expires_at": now + ttl_seconds,
                    "file_name": file_name,
                }
            )

    def download(self, token: str) -> tuple[bytes, str]:
        capability = self._capability(token, "GET")
        data = self.read(capability.key, capability.version, MAX_UPLOAD_BYTES)
        assert capability.file_name is not None
        disposition = "attachment; filename=\"artifact\"; filename*=UTF-8''" + quote(
            capability.file_name, safe=""
        )
        return data, disposition

    def list_versions(self, prefix: str = "artifacts/", limit: int = 1000) -> list[ObjectVersion]:
        with _operation():
            if type(limit) is not int or not 1 <= limit <= MAX_LISTED_VERSIONS:
                raise StorageError()
            with self._locked(exclusive=False):
                return [
                    item[0]
                    for item in sorted(
                        self._all(prefix), key=lambda item: (item[0].key, item[0].version_id)
                    )[:limit]
                ]

    def list_version_page(
        self, prefix: str = "artifacts/", limit: int = 1000, cursor: VersionCursor | None = None
    ) -> VersionPage:
        with _operation():
            if type(limit) is not int or not 1 <= limit <= 1000:
                raise StorageError()
            with self._locked(exclusive=False):
                versions = [
                    item[0]
                    for item in sorted(
                        self._all(prefix), key=lambda item: (item[0].key, item[0].version_id)
                    )
                ]
                start = 0
                if cursor is not None:
                    _key(cursor.key_marker)
                    _uuid(cursor.version_id_marker)
                    matches = [
                        i
                        for i, item in enumerate(versions)
                        if (item.key, item.version_id)
                        == (cursor.key_marker, cursor.version_id_marker)
                    ]
                    if len(matches) != 1:
                        raise StorageError()
                    start = matches[0] + 1
                page = versions[start : start + limit]
                following = (
                    VersionCursor(page[-1].key, page[-1].version_id)
                    if page and start + limit < len(versions)
                    else None
                )
                return VersionPage(page, following, page[-1] if following else None)

    def delete_version(self, key: str, version_id: str) -> None:
        with _operation():
            _key(key)
            _uuid(version_id)
            with self._locked():
                try:
                    with self._directory("objects", *key.split("/")[1:]) as parent:
                        descriptor = os.open(version_id, _DIRECTORY, dir_fd=parent)
                        try:
                            _private_directory(descriptor)
                            names = {entry.name for entry in os.scandir(descriptor)}
                            if not names <= {"data", "metadata.json"}:
                                raise StorageError()
                            for name in names:
                                fd = os.open(name, os.O_RDONLY | _PRIVATE, dir_fd=descriptor)
                                try:
                                    _private_file(fd)
                                finally:
                                    os.close(fd)
                            for name in ("data", "metadata.json"):
                                if name in names:
                                    os.unlink(name, dir_fd=descriptor)
                                    os.fsync(descriptor)
                        finally:
                            os.close(descriptor)
                        os.rmdir(version_id, dir_fd=parent)
                        os.fsync(parent)
                except FileNotFoundError:
                    return

    def cleanup_pending(self, limit: int = 1000) -> int:
        """Collect only expired unpublished writes, never committed versions."""
        with _operation():
            if type(limit) is not int or not 1 <= limit <= 1000:
                raise StorageError()
            removed = 0
            with self._locked():
                try:
                    with self._directory("objects") as objects:
                        workspaces = [entry.name for entry in os.scandir(objects)]
                except FileNotFoundError:
                    return 0
                for workspace in workspaces:
                    _uuid(workspace)
                    with self._directory("objects", workspace) as parent:
                        artifacts = [entry.name for entry in os.scandir(parent)]
                    for artifact in artifacts:
                        _uuid(artifact)
                        with self._directory("objects", workspace, artifact) as parent:
                            pending = [
                                entry.name
                                for entry in os.scandir(parent)
                                if entry.name.startswith(".pending-")
                            ]
                            for name in pending:
                                match = _PENDING.fullmatch(name)
                                if match is None:
                                    raise StorageError()
                                if int(match[1]) > self._clock():
                                    continue
                                with self._directory(
                                    "objects", workspace, artifact, name
                                ) as directory:
                                    files = {entry.name for entry in os.scandir(directory)}
                                    if not files <= {"data", "metadata.json"}:
                                        raise StorageError()
                                    for item in files:
                                        descriptor = os.open(
                                            item, os.O_RDONLY | _PRIVATE, dir_fd=directory
                                        )
                                        try:
                                            _private_file(descriptor)
                                        finally:
                                            os.close(descriptor)
                                    for item in files:
                                        os.unlink(item, dir_fd=directory)
                                    os.fsync(directory)
                                os.rmdir(name, dir_fd=parent)
                                os.fsync(parent)
                                removed += 1
                                if removed == limit:
                                    return removed
            return removed

    def check_ready(self) -> None:
        with _operation(), self._directory() as root:
            if _read_file(root, ".format", 100) != _FORMAT:
                raise StorageError()
            with self._locked(exclusive=False):
                pass

    def close(self) -> None:
        self._closed = True


class UploadWriter:
    """One bounded pending write; only finish makes an immutable version visible."""

    def __init__(
        self, storage: LocalStorage, capability: _Capability, token: str | None = None
    ) -> None:
        self.storage, self.capability, self._token = storage, capability, token
        self._parent_context = storage._directory(
            "objects", *capability.key.split("/")[1:], create=True
        )
        self._parent = self._parent_context.__enter__()
        self._pending = f".pending-{capability.expires_at}-" + uuid4().hex
        self._directory = self._descriptor = -1
        self._closed = self._finished = False
        self._started = time.monotonic()
        self._size = 0
        self._digest = hashlib.sha256()
        try:
            os.mkdir(self._pending, 0o700, dir_fd=self._parent)
            self._directory = os.open(self._pending, _DIRECTORY, dir_fd=self._parent)
            _private_directory(self._directory)
            self._descriptor = os.open(
                "data",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _PRIVATE,
                0o600,
                dir_fd=self._directory,
            )
            _private_file(self._descriptor)
        except BaseException:
            self.close()
            raise

    def _ready(self) -> None:
        if (
            self._closed
            or self._finished
            or time.monotonic() - self._started > self.storage.timeout_seconds
        ):
            raise StorageUploadRejected()

    def write(self, chunk: bytes) -> None:
        with _operation():
            self._ready()
            if (
                not isinstance(chunk, bytes)
                or self.capability.size is None
                or self._size + len(chunk) > self.capability.size
            ):
                raise StorageUploadRejected()
            view = memoryview(chunk)
            while view:
                written = os.write(self._descriptor, view)
                if written <= 0:
                    raise StorageError()
                view = view[written:]
            self._size += len(chunk)
            self._digest.update(chunk)

    def finish(self) -> StoredObject:
        with _operation():
            self._ready()
            if (
                self._size != self.capability.size
                or self._digest.hexdigest() != self.capability.sha256
            ):
                raise StorageUploadRejected()
            if self._token is not None:
                self.storage._capability(self._token, "PUT")
            os.fsync(self._descriptor)
            with self.storage._locked() as root:
                try:
                    os.stat(self.capability.version, dir_fd=self._parent, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise StorageCapabilityError()
                sequence = self.storage._sequence(root)
                metadata = {
                    "key": self.capability.key,
                    "version": self.capability.version,
                    "size": self._size,
                    "media_type": self.capability.media_type,
                    "sha256": self._digest.hexdigest(),
                    "created_ns": int(self.storage._clock() * 1_000_000_000),
                    "sequence": sequence,
                }
                _write_file(
                    self._directory,
                    "metadata.json",
                    json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode(),
                )
                os.fsync(self._directory)
                os.rename(
                    self._pending,
                    self.capability.version,
                    src_dir_fd=self._parent,
                    dst_dir_fd=self._parent,
                )
                os.fsync(self._parent)
                self._finished = True
                result, _, _ = self.storage._metadata(
                    self._directory, self.capability.key, self.capability.version
                )
                return result

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._descriptor >= 0:
            os.close(self._descriptor)
        if self._directory >= 0:
            if not self._finished:
                for name in ("data", "metadata.json"):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(name, dir_fd=self._directory)
            os.close(self._directory)
        if not self._finished:
            with contextlib.suppress(FileNotFoundError):
                os.rmdir(self._pending, dir_fd=self._parent)
        self._parent_context.__exit__(None, None, None)
