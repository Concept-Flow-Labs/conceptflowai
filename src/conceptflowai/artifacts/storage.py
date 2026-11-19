"""Private, version-pinned S3 transport; tenant authorization belongs to the service."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING, Protocol
from urllib.parse import quote, urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from conceptflowai.artifacts.formats import UPLOAD_PROFILES

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_s3.type_defs import ListObjectVersionsRequestTypeDef

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_UPLOAD_BYTES = 26_214_400
MAX_URL_TTL_SECONDS = 900
MAX_LISTED_VERSIONS = 10_000


class StorageError(RuntimeError):
    """A safe failure without credentials, signed URLs or private object keys."""

    def __init__(self) -> None:
        super().__init__("Private file storage is unavailable.")


class StorageMissing(StorageError):
    def __init__(self) -> None:
        RuntimeError.__init__(self, "The private file object is unavailable.")


class StorageLimitExceeded(StorageError):
    def __init__(self) -> None:
        RuntimeError.__init__(self, "The private file exceeds the permitted read size.")


@dataclass(frozen=True)
class SignedUpload:
    url: str = field(repr=False)
    headers: dict[str, str]


@dataclass(frozen=True)
class StoredObject:
    key: str
    version_id: str
    size_bytes: int
    media_type: str
    last_modified: datetime


@dataclass(frozen=True)
class ObjectVersion:
    key: str
    version_id: str
    last_modified: datetime
    is_delete_marker: bool = False


@dataclass(frozen=True)
class VersionCursor:
    key_marker: str = field(repr=False)
    version_id_marker: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class VersionPage:
    versions: list[ObjectVersion]
    next_cursor: VersionCursor | None = None
    anchor: ObjectVersion | None = None


class ObjectStorage(Protocol):
    def presign_upload(
        self, key: str, size_bytes: int, media_type: str, sha256_hex: str, ttl_seconds: int
    ) -> SignedUpload: ...

    def put_generated(self, key: str, data: bytes, media_type: str) -> StoredObject: ...

    def put_source(self, key: str, data: bytes, media_type: str) -> StoredObject: ...

    def head(self, key: str) -> StoredObject: ...

    def read(self, key: str, version_id: str, max_bytes: int) -> bytes: ...

    def presign_download(
        self, key: str, version_id: str, file_name: str, ttl_seconds: int
    ) -> str: ...

    def list_versions(
        self, prefix: str = "artifacts/", limit: int = 1000
    ) -> list[ObjectVersion]: ...

    def list_version_page(
        self, prefix: str = "artifacts/", limit: int = 1000, cursor: VersionCursor | None = None
    ) -> VersionPage: ...

    def delete_version(self, key: str, version_id: str) -> None: ...

    def check_ready(self) -> None: ...


def _key(key: str) -> None:
    pieces = key.split("/")
    if len(pieces) != 3 or pieces[0] != "artifacts":
        raise StorageError()
    try:
        if any(str(UUID(piece)) != piece for piece in pieces[1:]):
            raise ValueError
    except ValueError:
        raise StorageError() from None


def _prefix(prefix: str) -> None:
    if prefix == "artifacts/":
        return
    pieces = prefix.split("/")
    try:
        if (
            len(pieces) != 3
            or pieces[0] != "artifacts"
            or pieces[2] != ""
            or str(UUID(pieces[1])) != pieces[1]
        ):
            raise ValueError
    except ValueError:
        raise StorageError() from None


def _version(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value == "null"
        or len(value) > 1024
        or any(ord(character) < 32 for character in value)
    ):
        raise StorageError()
    return value


def _marker(value: object, prefix: str) -> str:
    # S3-compatible services may append opaque cache metadata to native markers.
    # Markers are listing query values, never object keys used for reads/deletes.
    if (
        not isinstance(value, str)
        or not value.startswith(prefix)
        or len(value) > 4096
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise StorageError()
    return value


def _timestamp(value: object) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise StorageError()
    return value.astimezone(UTC)


def _ttl(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_URL_TTL_SECONDS:
        raise StorageError()


@contextmanager
def _operation() -> Iterator[None]:
    try:
        yield
    except StorageError:
        raise
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code in {"NoSuchKey", "NoSuchVersion", "404", "NotFound"}:
            raise StorageMissing() from None
        raise StorageError() from None
    except (BotoCoreError, OSError, ValueError, TypeError, KeyError):
        raise StorageError() from None


class S3Storage:
    def __init__(
        self,
        endpoint_url: str,
        region: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        timeout_seconds: float = 5,
        client: S3Client | None = None,
    ) -> None:
        parsed = urlsplit(endpoint_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or not bucket
            or not region
            or not access_key
            or not secret_key
            or not 0 < timeout_seconds <= 30
        ):
            raise StorageError()
        try:
            _ = parsed.port
        except ValueError:
            raise StorageError() from None
        self.bucket = bucket
        self.endpoint_url, self.region = endpoint_url, region
        self.timeout_seconds = timeout_seconds
        with _operation():
            self._client: S3Client = (
                client
                if client is not None
                else boto3.client(
                    "s3",
                    endpoint_url=endpoint_url.rstrip("/"),
                    region_name=region,
                    aws_access_key_id=access_key,
                    aws_secret_access_key=secret_key,
                    config=Config(
                        signature_version="s3v4",
                        connect_timeout=timeout_seconds,
                        read_timeout=timeout_seconds,
                        retries={"mode": "standard", "total_max_attempts": 1},
                        proxies={},
                        s3={"addressing_style": "path"},
                        request_checksum_calculation="when_required",
                        response_checksum_validation="when_required",
                    ),
                )
            )

    def presign_upload(
        self,
        key: str,
        size_bytes: int,
        media_type: str,
        sha256_hex: str,
        ttl_seconds: int,
    ) -> SignedUpload:
        _key(key)
        _ttl(ttl_seconds)
        if (
            type(size_bytes) is not int
            or not 0 < size_bytes <= MAX_UPLOAD_BYTES
            or media_type not in UPLOAD_PROFILES
            or not _SHA256.fullmatch(sha256_hex)
        ):
            raise StorageError()
        checksum = base64.b64encode(bytes.fromhex(sha256_hex)).decode("ascii")
        with _operation():
            url = self._client.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": key,
                    "ContentLength": size_bytes,
                    "ContentType": media_type,
                    "ChecksumSHA256": checksum,
                },
                ExpiresIn=ttl_seconds,
                HttpMethod="PUT",
            )
        return SignedUpload(
            url=url,
            headers={
                "Content-Length": str(size_bytes),
                "Content-Type": media_type,
                "x-amz-checksum-sha256": checksum,
            },
        )

    def put_generated(self, key: str, data: bytes, media_type: str) -> StoredObject:
        _key(key)
        if (
            not isinstance(data, bytes)
            or not 0 < len(data) <= MAX_UPLOAD_BYTES
            or media_type not in {"application/pdf", "application/vnd.conceptflowai.table+json"}
        ):
            raise StorageError()
        with _operation():
            result = self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentLength=len(data),
                ContentType=media_type,
                ChecksumSHA256=base64.b64encode(hashlib.sha256(data).digest()).decode(),
            )
            version = _version(result.get("VersionId"))
        return StoredObject(key, version, len(data), media_type, datetime.now(UTC))

    def put_source(self, key: str, data: bytes, media_type: str) -> StoredObject:
        """Write one preauthorized raw source; this never marks metadata READY."""
        _key(key)
        if (
            not isinstance(data, bytes)
            or not 0 < len(data) <= MAX_UPLOAD_BYTES
            or media_type not in UPLOAD_PROFILES
        ):
            raise StorageError()
        with _operation():
            result = self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentLength=len(data),
                ContentType=media_type,
                ChecksumSHA256=base64.b64encode(hashlib.sha256(data).digest()).decode(),
            )
            version = _version(result.get("VersionId"))
        return StoredObject(key, version, len(data), media_type, datetime.now(UTC))

    def head(self, key: str) -> StoredObject:
        _key(key)
        with _operation():
            result = self._client.head_object(Bucket=self.bucket, Key=key)
            size = result["ContentLength"]
            media_type = result.get("ContentType")
            if type(size) is not int or size < 0 or not isinstance(media_type, str):
                raise StorageError()
            return StoredObject(
                key=key,
                version_id=_version(result.get("VersionId")),
                size_bytes=size,
                media_type=media_type,
                last_modified=_timestamp(result.get("LastModified")),
            )

    def read(self, key: str, version_id: str, max_bytes: int) -> bytes:
        _key(key)
        _version(version_id)
        if type(max_bytes) is not int or not 0 < max_bytes <= MAX_UPLOAD_BYTES:
            raise StorageError()
        started = monotonic()
        with _operation():
            result = self._client.get_object(Bucket=self.bucket, Key=key, VersionId=version_id)
            body = result["Body"]
            try:
                if _version(result.get("VersionId")) != version_id:
                    raise StorageError()
                if result["ContentLength"] > max_bytes:
                    raise StorageLimitExceeded()
                chunks = bytearray()
                while True:
                    remaining = max_bytes + 1 - len(chunks)
                    chunk = body.read(min(65_536, remaining))
                    if monotonic() - started > self.timeout_seconds:
                        raise StorageError()
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > max_bytes:
                        raise StorageLimitExceeded()
                if len(chunks) != result["ContentLength"]:
                    raise StorageError()
                return bytes(chunks)
            finally:
                body.close()

    def presign_download(self, key: str, version_id: str, file_name: str, ttl_seconds: int) -> str:
        _key(key)
        _version(version_id)
        _ttl(ttl_seconds)
        if (
            not file_name
            or len(file_name) > 200
            or any(ord(character) < 32 or ord(character) == 127 for character in file_name)
        ):
            raise StorageError()
        disposition = "attachment; filename=\"artifact.csv\"; filename*=UTF-8''" + quote(
            file_name, safe=""
        )
        with _operation():
            return self._client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.bucket,
                    "Key": key,
                    "VersionId": version_id,
                    "ResponseContentType": "application/octet-stream",
                    "ResponseContentDisposition": disposition,
                    "ResponseCacheControl": "no-store",
                },
                ExpiresIn=ttl_seconds,
                HttpMethod="GET",
            )

    def list_versions(self, prefix: str = "artifacts/", limit: int = 1000) -> list[ObjectVersion]:
        _prefix(prefix)
        if type(limit) is not int or not 1 <= limit <= MAX_LISTED_VERSIONS:
            raise StorageError()
        versions: list[ObjectVersion] = []
        markers: set[VersionCursor] = set()
        cursor: VersionCursor | None = None
        while len(versions) < limit:
            page = self.list_version_page(prefix, min(1000, limit - len(versions)), cursor)
            versions.extend(page.versions)
            if page.next_cursor is None:
                break
            if page.next_cursor in markers:
                raise StorageError()
            markers.add(page.next_cursor)
            cursor = page.next_cursor
        return versions

    def list_version_page(
        self, prefix: str = "artifacts/", limit: int = 1000, cursor: VersionCursor | None = None
    ) -> VersionPage:
        _prefix(prefix)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise StorageError()
        parameters: ListObjectVersionsRequestTypeDef = {
            "Bucket": self.bucket,
            "Prefix": prefix,
            "MaxKeys": limit,
        }
        if cursor is not None:
            parameters["KeyMarker"] = _marker(cursor.key_marker, prefix)
            if cursor.version_id_marker is not None:
                parameters["VersionIdMarker"] = _version(cursor.version_id_marker)
        versions: list[ObjectVersion] = []
        with _operation():
            result = self._client.list_object_versions(**parameters)
            for item in result.get("Versions", []):
                key = item["Key"]
                _key(key)
                versions.append(
                    ObjectVersion(
                        key=key,
                        version_id=_version(item.get("VersionId")),
                        last_modified=_timestamp(item.get("LastModified")),
                    )
                )
            for item_marker in result.get("DeleteMarkers", []):
                key = item_marker["Key"]
                _key(key)
                versions.append(
                    ObjectVersion(
                        key=key,
                        version_id=_version(item_marker.get("VersionId")),
                        last_modified=_timestamp(item_marker.get("LastModified")),
                        is_delete_marker=True,
                    )
                )
            if len(versions) > limit:
                raise StorageError()
            next_cursor = None
            anchor = None
            if result.get("IsTruncated"):
                key_marker = _marker(result.get("NextKeyMarker", ""), prefix)
                version_marker = result.get("NextVersionIdMarker") or None
                if version_marker is not None:
                    _version(version_marker)
                next_cursor = VersionCursor(key_marker, version_marker)
                if next_cursor == cursor:
                    raise StorageError()
                anchors = [
                    version
                    for version in versions
                    if (key_marker == version.key or key_marker.startswith(version.key + "["))
                    and (version_marker is None or version.version_id == version_marker)
                ]
                if len(anchors) != 1:
                    raise StorageError()
                # The caller must keep this version until the next page has
                # been fetched; some backends resolve native cursors through it.
                anchor = anchors[0]
            return VersionPage(versions=versions, next_cursor=next_cursor, anchor=anchor)

    def delete_version(self, key: str, version_id: str) -> None:
        _key(key)
        _version(version_id)
        try:
            with _operation():
                self._client.delete_object(Bucket=self.bucket, Key=key, VersionId=version_id)
        except StorageMissing:
            return

    def check_ready(self) -> None:
        with _operation():
            self._client.head_bucket(Bucket=self.bucket)
            versioning = self._client.get_bucket_versioning(Bucket=self.bucket)
            if versioning.get("Status") != "Enabled":
                raise StorageError()
            acl = self._client.get_bucket_acl(Bucket=self.bucket)
            owner = acl.get("Owner", {}).get("ID")
            grants = acl.get("Grants", [])
            # Silo's private-only ACL compatibility response has empty canonical
            # IDs; public or cross-account ACL grants are still rejected.
            if (
                not isinstance(owner, str)
                or not grants
                or any(
                    grant.get("Grantee", {}).get("Type") != "CanonicalUser"
                    or grant.get("Grantee", {}).get("ID", "") != owner
                    or grant.get("Permission") != "FULL_CONTROL"
                    for grant in grants
                )
            ):
                raise StorageError()
            try:
                self._client.get_bucket_policy(Bucket=self.bucket)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "NoSuchBucketPolicy":
                    raise
            else:
                # The first local profile permits only policyless private buckets.
                raise StorageError()

    def close(self) -> None:
        self._client.close()
