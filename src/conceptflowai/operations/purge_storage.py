"""Operator-only exact-version sweeps, bounded to one immutable workspace prefix."""

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from conceptflowai.artifacts.storage import S3Storage, _operation
from conceptflowai.workflows.documents import canonical_hash

if TYPE_CHECKING:
    from mypy_boto3_s3.type_defs import ListObjectVersionsRequestTypeDef

MAX_PURGE_VERSIONS = 10_000


class PurgeStorageError(Exception):
    pass


@dataclass(frozen=True, order=True)
class PurgeVersion:
    key: str = field(repr=False)
    version_id: str = field(repr=False)
    is_delete_marker: bool


@dataclass(frozen=True)
class ObjectPurgePlan:
    workspace_id: UUID
    storage_hash: str
    versions: tuple[PurgeVersion, ...] = field(repr=False)
    inventory_hash: str


def _key(value: object, prefix: str, *, marker: bool = False) -> str:
    if not isinstance(value, str) or not value.startswith(prefix):
        raise PurgeStorageError("PURGE_OBJECT_SCOPE_INVALID")
    try:
        if len(value.encode()) > (4096 if marker else 1024):
            raise PurgeStorageError("PURGE_OBJECT_SCOPE_INVALID")
    except UnicodeError:
        raise PurgeStorageError("PURGE_OBJECT_SCOPE_INVALID") from None
    return value


def _version(value: object) -> str:
    # The explicit S3 null version is included: a formerly unversioned object
    # must not survive an all-versions sweep. It is never used as a read grant.
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 1024
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise PurgeStorageError("PURGE_OBJECT_VERSION_INVALID")
    return value


class WorkspacePurgeStorage:
    def __init__(self, storage: S3Storage) -> None:
        self.storage = storage
        self.storage_hash = canonical_hash(
            {"endpoint": storage.endpoint_url, "region": storage.region, "bucket": storage.bucket}
        )

    @staticmethod
    def _check(checkpoint: Callable[[], bool], deadline: float) -> None:
        if time.monotonic() >= deadline:
            raise PurgeStorageError("PURGE_STORAGE_DEADLINE")
        try:
            valid = checkpoint()
        except Exception:
            raise PurgeStorageError("PURGE_AUTHORIZATION_UNAVAILABLE") from None
        if valid is not True:
            raise PurgeStorageError("PURGE_AUTHORIZATION_LOST")
        if time.monotonic() >= deadline:
            raise PurgeStorageError("PURGE_STORAGE_DEADLINE")

    def snapshot(self, workspace_id: UUID, checkpoint: Callable[[], bool]) -> ObjectPurgePlan:
        if not isinstance(workspace_id, UUID):
            raise PurgeStorageError("PURGE_OBJECT_SCOPE_INVALID")
        prefix = f"artifacts/{workspace_id}/"
        deadline = time.monotonic() + 30
        parameters: ListObjectVersionsRequestTypeDef = {
            "Bucket": self.storage.bucket,
            "Prefix": prefix,
            "MaxKeys": 1000,
        }
        versions: set[PurgeVersion] = set()
        identities: set[tuple[str, str]] = set()
        cursors: set[tuple[str, str | None]] = set()
        while True:
            self._check(checkpoint, deadline)
            with _operation():
                page = self.storage._client.list_object_versions(**parameters)
            self._check(checkpoint, deadline)
            count = len(page.get("Versions", [])) + len(page.get("DeleteMarkers", []))
            if count > 1000:
                raise PurgeStorageError("PURGE_STORAGE_RESPONSE_INVALID")
            for marker, items in (
                (False, page.get("Versions", [])),
                (True, page.get("DeleteMarkers", [])),
            ):
                for item in items:
                    version = PurgeVersion(
                        _key(item.get("Key"), prefix), _version(item.get("VersionId")), marker
                    )
                    identity = version.key, version.version_id
                    if identity in identities:
                        raise PurgeStorageError("PURGE_STORAGE_CURSOR_INVALID")
                    identities.add(identity)
                    versions.add(version)
            if len(versions) > MAX_PURGE_VERSIONS:
                raise PurgeStorageError("PURGE_STORAGE_LIMIT")
            if not page.get("IsTruncated"):
                break
            cursor = (
                _key(page.get("NextKeyMarker"), prefix, marker=True),
                page.get("NextVersionIdMarker"),
            )
            if cursor[1] is not None:
                _version(cursor[1])
            if cursor in cursors or not count:
                raise PurgeStorageError("PURGE_STORAGE_CURSOR_INVALID")
            cursors.add(cursor)
            parameters["KeyMarker"] = cursor[0]
            if cursor[1] is not None:
                parameters["VersionIdMarker"] = cursor[1]
            else:
                parameters.pop("VersionIdMarker", None)
        ordered = tuple(sorted(versions))
        digest = canonical_hash(
            {
                "workspace_id": str(workspace_id),
                "storage_hash": self.storage_hash,
                "versions": [asdict(item) for item in ordered],
            }
        )
        return ObjectPurgePlan(workspace_id, self.storage_hash, ordered, digest)

    def delete(self, plan: ObjectPurgePlan, checkpoint: Callable[[], bool]) -> int:
        # Finish listing before deletion: Silo may resolve a native cursor using
        # its anchor version, which must stay present while fetching later pages.
        current = self.snapshot(plan.workspace_id, checkpoint)
        if current != plan or plan.storage_hash != self.storage_hash:
            raise PurgeStorageError("PURGE_OBJECT_PLAN_CHANGED")
        deadline = time.monotonic() + 30
        for version in plan.versions:
            self._check(checkpoint, deadline)
            with _operation():
                self.storage._client.delete_object(
                    Bucket=self.storage.bucket, Key=version.key, VersionId=version.version_id
                )
            self._check(checkpoint, deadline)
        if self.snapshot(plan.workspace_id, checkpoint).versions:
            raise PurgeStorageError("PURGE_OBJECTS_REMAIN")
        return len(plan.versions)
