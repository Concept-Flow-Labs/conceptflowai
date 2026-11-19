"""Separate durable CSV validation and version-aware cleanup process."""

import argparse
import base64
import json
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.artifacts.configuration import storage_from_settings
from conceptflowai.artifacts.formats import XLSX_UPLOAD_PROFILE
from conceptflowai.artifacts.repository import ArtifactJobs
from conceptflowai.artifacts.scan import ScanRejected, ScanResult, scan_csv
from conceptflowai.artifacts.storage import (
    ObjectStorage,
    ObjectVersion,
    StorageError,
    StorageLimitExceeded,
    StorageMissing,
    VersionCursor,
)
from conceptflowai.config import ArtifactConfiguration, ArtifactWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine


@dataclass(frozen=True)
class CleanupCursor:
    storage_cursor: VersionCursor
    deferred: ObjectVersion | None = None

    def encode(self) -> str:
        body: dict[str, Any] = {
            "key": self.storage_cursor.key_marker,
            "version": self.storage_cursor.version_id_marker,
        }
        if self.deferred:
            body["deferred"] = {
                "key": self.deferred.key,
                "version": self.deferred.version_id,
                "modified": self.deferred.last_modified.isoformat(),
                "marker": self.deferred.is_delete_marker,
            }
        encoded = base64.urlsafe_b64encode(
            json.dumps(body, separators=(",", ":")).encode()
        ).decode()
        if len(encoded) > 131_072:
            raise ValueError("Invalid artifact cleanup cursor")
        return encoded

    @classmethod
    def decode(cls, value: str) -> "CleanupCursor":
        try:
            if len(value) > 131_072:
                raise ValueError
            body = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
            key, version = body["key"], body["version"]
            if not isinstance(key, str) or (version is not None and not isinstance(version, str)):
                raise ValueError
            deferred = None
            if "deferred" in body:
                item = body["deferred"]
                modified = datetime.fromisoformat(item["modified"])
                if (
                    modified.tzinfo is None
                    or not isinstance(item["key"], str)
                    or not isinstance(item["version"], str)
                    or type(item["marker"]) is not bool
                ):
                    raise ValueError
                deferred = ObjectVersion(item["key"], item["version"], modified, item["marker"])
            return cls(VersionCursor(key, version), deferred)
        except (ValueError, TypeError, KeyError, UnicodeDecodeError, RecursionError):
            raise ValueError("Invalid artifact cleanup cursor") from None


@dataclass(frozen=True)
class CleanupResult:
    expired: int
    scanned: int
    deleted: int
    next_cursor: CleanupCursor | None


class ArtifactWorker:
    def __init__(
        self, settings: ArtifactConfiguration, jobs: ArtifactJobs, storage: ObjectStorage
    ) -> None:
        self.settings, self.jobs, self.storage = settings, jobs, storage

    def run_once(self) -> bool:
        self.storage.check_ready()
        job = self.jobs.claim(
            self.settings.artifact_lease_seconds, self.settings.artifact_max_scan_attempts
        )
        if job is None:
            return False
        assert job.lease_token is not None and job.object_version_id is not None
        if not self.jobs.claim_active(job.id, job.lease_token):
            return False
        try:
            data = self.storage.read(
                job.object_key,
                job.object_version_id,
                min(job.expected_size_bytes, self.settings.upload_max_bytes),
            )
            if job.profile == XLSX_UPLOAD_PROFILE:
                from conceptflowai.artifacts.xlsx import XlsxLimits, inspect_xlsx

                inspected = inspect_xlsx(
                    data,
                    expected_size=job.expected_size_bytes,
                    expected_sha256=job.expected_sha256,
                    limits=XlsxLimits(
                        max_bytes=self.settings.upload_max_bytes,
                        max_rows=self.settings.table_max_rows,
                        max_columns=self.settings.artifact_max_columns,
                        max_field_characters=self.settings.artifact_max_field_characters,
                        preview_rows=self.settings.artifact_preview_rows,
                        preview_max_bytes=self.settings.artifact_preview_max_bytes,
                    ),
                )
                result = ScanResult(
                    inspected.sha256, inspected.size_bytes, inspected.preview, inspected.policy
                )
            else:
                result = scan_csv(
                    data,
                    expected_size=job.expected_size_bytes,
                    expected_sha256=job.expected_sha256,
                    max_bytes=self.settings.upload_max_bytes,
                    max_rows=self.settings.table_max_rows,
                    max_columns=self.settings.artifact_max_columns,
                    max_field_characters=self.settings.artifact_max_field_characters,
                    preview_rows=self.settings.artifact_preview_rows,
                    preview_max_bytes=self.settings.artifact_preview_max_bytes,
                )
            self.jobs.finish(
                job.id,
                job.lease_token,
                preview=result.preview,
                sha256=result.sha256,
                size_bytes=result.size_bytes,
                scan_policy=result.policy,
            )
        except ScanRejected as error:
            self.jobs.reject(job.id, job.lease_token, error.code)
        except StorageLimitExceeded:
            self.jobs.reject(job.id, job.lease_token, "UPLOAD_SIZE_MISMATCH")
        except StorageMissing:
            self.jobs.reject(job.id, job.lease_token, "INPUT_UNAVAILABLE")
        except StorageError:
            self.jobs.retry(job.id, job.lease_token, "STORAGE_UNAVAILABLE")
        return True

    def cleanup_once(self, cursor: CleanupCursor | None = None, limit: int = 1000) -> CleanupResult:
        self.storage.check_ready()
        expired = self.jobs.expire_due(limit)
        try:
            page = self.storage.list_version_page(
                limit=limit, cursor=cursor.storage_cursor if cursor else None
            )
        except StorageError:
            if cursor is None:
                raise
            # Native listing cursors can expire or lose an anchor to another
            # janitor. A fresh traversal is safe because deletes are versioned
            # and every retained database reference is checked again.
            cursor = None
            page = self.storage.list_version_page(limit=limit)
        candidates = ([cursor.deferred] if cursor and cursor.deferred else []) + page.versions
        now = datetime.now(UTC)
        cutoff = now - timedelta(seconds=self.settings.artifact_orphan_grace_seconds)
        deleted = 0
        for version in candidates:
            # Keep the current page marker until the following page has been fetched.
            if page.next_cursor is not None and version == page.anchor:
                continue
            if version.last_modified > cutoff:
                continue
            if self.jobs.workspace_fenced(version.key):
                continue
            record = self.jobs.find_by_key(version.key)
            if record is not None:
                if record.upload_expires_at > now:
                    continue
                if record.object_version_id == version.version_id and not version.is_delete_marker:
                    required_until = self.jobs.retained_until(record.id)
                    if required_until is not None and required_until > now:
                        continue
                # Only the locking metadata sweep may expire canonical snapshots.
                # An uncommitted acceptance pin can hold a key-share lock while
                # remaining invisible to this independent listing transaction.
                if (
                    record.state in {"SCAN_PENDING", "SCANNING", "READY"}
                    and record.object_version_id == version.version_id
                    and not version.is_delete_marker
                ):
                    continue
            if self.jobs.workspace_fenced(version.key):
                continue
            self.storage.delete_version(version.key, version.version_id)
            deleted += 1
        following = CleanupCursor(page.next_cursor, page.anchor) if page.next_cursor else None
        return CleanupResult(expired, len(candidates), deleted, following)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate private CSV uploads and collect expired versions"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--cleanup-once", action="store_true")
    parser.add_argument("--cursor", help="Opaque continuation from an earlier cleanup batch")
    parser.add_argument(
        "--no-cleanup",
        action="store_true",
        help="Run validation only; another process owns cleanup",
    )
    args = parser.parse_args()
    if args.cursor and not args.cleanup_once:
        parser.error("--cursor requires --cleanup-once")
    try:
        cursor = CleanupCursor.decode(args.cursor) if args.cursor else None
    except ValueError:
        parser.error("Invalid cleanup cursor")
    settings = ArtifactWorkerSettings()
    engine = create_database_engine(settings.artifact_database_url.get_secret_value())
    storage = storage_from_settings(settings)
    worker = ArtifactWorker(settings, ArtifactJobs(engine), storage)
    try:
        if args.once:
            print(json.dumps({"processed": worker.run_once()}))
        elif args.cleanup_once:
            result = worker.cleanup_once(cursor)
            print(
                json.dumps(
                    {
                        "expired": result.expired,
                        "scanned": result.scanned,
                        "deleted": result.deleted,
                        "next_cursor": result.next_cursor.encode() if result.next_cursor else None,
                    }
                )
            )
        else:
            last_cleanup = time.monotonic()
            while True:
                try:
                    processed = worker.run_once()
                    if not args.no_cleanup and (
                        cursor
                        or time.monotonic() - last_cleanup
                        >= settings.artifact_cleanup_interval_seconds
                    ):
                        cursor = worker.cleanup_once(cursor).next_cursor
                        last_cleanup = time.monotonic()
                    if not processed:
                        time.sleep(settings.artifact_poll_seconds)
                except (StorageError, SQLAlchemyError, RuntimeRoleError):
                    cursor = None
                    print("Artifact worker dependency unavailable; retrying.", file=sys.stderr)
                    time.sleep(settings.artifact_poll_seconds)
    except KeyboardInterrupt:
        return 0
    except (StorageError, SQLAlchemyError, RuntimeRoleError):
        print("Artifact worker dependency unavailable.", file=sys.stderr)
        return 1
    finally:
        storage.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
