"""Artifact lifecycle through authenticated HTTP, real PostgreSQL and real S3."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Self, cast
from uuid import UUID, uuid4

import httpx
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, delete, update
from sqlalchemy.engine import make_url

from conceptflowai.api.app import create_app
from conceptflowai.api.security import SESSION_COOKIE
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactJobs, ArtifactRepository
from conceptflowai.artifacts.storage import StorageError, StorageMissing, VersionCursor, VersionPage
from conceptflowai.artifacts.worker import ArtifactWorker, CleanupCursor
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.config import Settings
from conceptflowai.db import create_database_engine, transaction
from conceptflowai.tenancy.models import Membership
from conceptflowai.tenancy.repository import TenancyRepository
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects

pytestmark = pytest.mark.integration
ORIGIN = "https://localhost:8000"
DATA = b"region,product,revenue\nNorth,Widget,12.34\nSouth,Gadget,5.00\n"


@dataclass
class Harness:
    settings: Settings
    client: TestClient
    user_id: UUID
    workspace_id: UUID
    worker_engine: Engine
    objects: ObjectFixture
    worker: ArtifactWorker
    headers: dict[str, str]

    def reserve(self, data: bytes = DATA, key: str | None = None) -> httpx.Response:
        return cast(
            httpx.Response,
            self.client.post(
                "/api/v1/artifacts/uploads",
                json={
                    "workspace_id": str(self.workspace_id),
                    "file_name": "sales.csv",
                    "media_type": "text/csv",
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
                headers={**self.headers, "Idempotency-Key": key or uuid4().hex},
            ),
        )

    def upload(self, data: bytes = DATA) -> str:
        reserved = self.reserve(data)
        assert reserved.status_code == 201, reserved.text
        body = reserved.json()
        uploaded = httpx.put(
            body["upload_url"],
            headers=body["upload_headers"],
            content=data,
            trust_env=False,
            timeout=10,
        )
        assert uploaded.status_code == 200
        return str(body["artifact"]["id"])

    def complete(self, artifact_id: str) -> httpx.Response:
        return cast(
            httpx.Response,
            self.client.post(f"/api/v1/artifacts/{artifact_id}/complete", headers=self.headers),
        )

    def ready(self, data: bytes = DATA) -> str:
        artifact_id = self.upload(data)
        assert self.complete(artifact_id).status_code == 202
        assert self.worker.run_once()
        return artifact_id


@pytest.fixture
def harness(
    objects: ObjectFixture,
    runtime_engine: Engine,
    admin_engine: Engine,
    runtime_database_url: str,
) -> Iterator[Harness]:
    # The database and object bucket are both disposable. Never run cleanup tests
    # against the persistent development bucket with an unrelated empty database.
    with transaction(admin_engine) as db:
        db.execute(delete(Artifact))
    configured = os.environ.get("ARTIFACT_DATABASE_URL") or dotenv_values(
        Path(".env.artifacts")
    ).get("ARTIFACT_DATABASE_URL")
    worker_url = (
        make_url(configured)
        if configured
        else runtime_engine.url.set(
            username="conceptflowai_artifact_worker", password="conceptflowai-artifact-worker-local"
        )
    )
    worker_engine = create_database_engine(
        worker_url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(runtime_database_url),
        redis_url=Settings().redis_url,
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
        artifacts_enabled=True,
        object_store_endpoint=objects.endpoint,
        object_store_region="us-east-1",
        object_store_bucket=objects.bucket,
        object_store_access_key=SecretStr("conceptflowai-local"),
        object_store_secret_key=SecretStr("conceptflowai-object-local-secret"),
    )
    token, user = AuthStore(runtime_engine).sign_in(
        VerifiedIdentity("artifact-api", uuid4().hex, None, False), 600
    )
    workspace = TenancyRepository(runtime_engine).list_workspaces(user.user_id)[0]
    try:
        with TestClient(
            create_app(settings, database_engine=runtime_engine, object_storage=objects.api),
            base_url=ORIGIN,
        ) as client:
            client.cookies.set(SESSION_COOKIE, token)
            yield Harness(
                settings,
                client,
                user.user_id,
                workspace.id,
                worker_engine,
                objects,
                ArtifactWorker(settings, ArtifactJobs(worker_engine), objects.worker),
                {"Origin": ORIGIN, "X-CSRF-Token": user.csrf_token},
            )
    finally:
        worker_engine.dispose()
        with transaction(admin_engine) as db:
            db.execute(delete(Artifact))


def test_full_signed_upload_separate_worker_preview_download(harness: Harness) -> None:
    artifact_id = harness.upload()
    queued = harness.complete(artifact_id)
    assert queued.status_code == 202 and queued.json()["state"] == "SCAN_PENDING"
    assert harness.client.get(f"/api/v1/artifacts/{artifact_id}/preview").status_code == 409
    # Prove the standalone process works with the separate worker principal.
    environment = {
        **os.environ,
        "ARTIFACT_DATABASE_URL": harness.worker_engine.url.render_as_string(hide_password=False),
        "OBJECT_STORE_BUCKET": harness.objects.bucket,
        "OBJECT_STORE_ENDPOINT": harness.objects.endpoint,
    }
    completed = subprocess.run(
        [sys.executable, "-m", "conceptflowai.artifacts.worker", "--once"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["processed"] is True
    preview = harness.client.get(f"/api/v1/artifacts/{artifact_id}/preview")
    assert preview.status_code == 200
    assert preview.json()["rows"] == [["North", "Widget", "12.34"], ["South", "Gadget", "5.00"]]
    assert preview.headers["cache-control"] == "no-store"
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in preview.headers["content-security-policy"]
    link = harness.client.get(f"/api/v1/artifacts/{artifact_id}/download")
    downloaded = httpx.get(link.json()["url"], trust_env=False, timeout=10)
    assert downloaded.content == DATA
    assert downloaded.headers["content-disposition"].startswith("attachment;")
    assert downloaded.headers["content-type"] == "application/octet-stream"
    assert harness.complete(artifact_id).status_code == 200


def test_finalized_snapshot_survives_later_object_overwrite(
    harness: Harness, runtime_engine: Engine
) -> None:
    artifact_id = harness.upload()
    assert harness.complete(artifact_id).status_code == 202
    record = ArtifactRepository(runtime_engine).get(harness.user_id, UUID(artifact_id))
    assert record is not None
    harness.objects.admin.put_object(
        Bucket=harness.objects.bucket,
        Key=record.object_key,
        Body=b"different bytes",
        ContentType="text/csv",
    )
    assert harness.worker.run_once()
    link = harness.client.get(f"/api/v1/artifacts/{artifact_id}/download")
    assert httpx.get(link.json()["url"], trust_env=False, timeout=10).content == DATA


def test_reservation_idempotency_conflict_and_missing_object(harness: Harness) -> None:
    key = uuid4().hex
    first, repeated = harness.reserve(key=key), harness.reserve(key=key)
    assert first.json()["artifact"]["id"] == repeated.json()["artifact"]["id"]
    assert harness.reserve(b"a\n1\n", key).status_code == 409
    assert (
        harness.complete(first.json()["artifact"]["id"]).json()["error"]["code"]
        == "UPLOAD_INCOMPLETE"
    )


@pytest.mark.parametrize("path", ["", "/preview", "/download", "/complete"])
def test_other_workspace_and_same_workspace_member_cannot_access_upload(
    harness: Harness,
    runtime_engine: Engine,
    admin_engine: Engine,
    path: str,
) -> None:
    artifact_id = harness.ready()
    token, other = AuthStore(runtime_engine).sign_in(
        VerifiedIdentity("artifact-other", uuid4().hex, None, False), 600
    )
    # Even sharing the workspace does not automatically grant private file data.
    with transaction(admin_engine) as db:
        db.add(Membership(workspace_id=harness.workspace_id, user_id=other.user_id, role="builder"))
    headers = {
        "Cookie": f"{SESSION_COOKIE}={token}",
        "Origin": ORIGIN,
        "X-CSRF-Token": other.csrf_token,
        "X-Workspace-ID": str(harness.workspace_id),
        "X-User-ID": str(harness.user_id),
    }
    url = f"/api/v1/artifacts/{artifact_id}{path}"
    response = (
        harness.client.post(url, headers=headers)
        if path == "/complete"
        else harness.client.get(url, headers=headers)
    )
    assert response.status_code == 404
    assert "sales.csv" not in response.text


def test_csrf_unknown_workspace_and_bounded_request_metadata(harness: Harness) -> None:
    body: dict[str, Any] = {
        "workspace_id": str(harness.workspace_id),
        "file_name": "sales.csv",
        "media_type": "text/csv",
        "size_bytes": len(DATA),
        "sha256": hashlib.sha256(DATA).hexdigest(),
    }
    assert harness.client.post("/api/v1/artifacts/uploads", json=body).status_code == 403
    body["workspace_id"] = str(uuid4())
    headers = {**harness.headers, "Idempotency-Key": uuid4().hex}
    assert (
        harness.client.post("/api/v1/artifacts/uploads", json=body, headers=headers).status_code
        == 404
    )
    assert (
        harness.client.post(
            "/api/v1/artifacts/uploads", content=b"x" * 16_385, headers=headers
        ).status_code
        == 413
    )
    assert (
        harness.client.post(
            "/api/v1/artifacts/uploads", content=b'{"secret":"invalid"}', headers=headers
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "data,code",
    [
        (b"a,a\n1,2", "CSV_HEADER_INVALID"),
        (b'a\n"unterminated', "CSV_MALFORMED"),
        (b"<html>unsafe</html>", "FILE_CONTENT_UNSUPPORTED"),
    ],
)
def test_validation_rejection_blocks_data_access(harness: Harness, data: bytes, code: str) -> None:
    artifact_id = harness.ready(data)
    record = harness.client.get(f"/api/v1/artifacts/{artifact_id}")
    assert record.json()["state"] == "REJECTED" and record.json()["error_code"] == code
    assert harness.client.get(f"/api/v1/artifacts/{artifact_id}/download").status_code == 422


def test_checksum_mismatch_is_rejected_by_worker_even_for_operator_written_object(
    harness: Harness, runtime_engine: Engine
) -> None:
    response = harness.reserve()
    artifact_id = response.json()["artifact"]["id"]
    record = ArtifactRepository(runtime_engine).get(harness.user_id, UUID(artifact_id))
    assert record is not None
    harness.objects.admin.put_object(
        Bucket=harness.objects.bucket,
        Key=record.object_key,
        Body=DATA.replace(b"12.34", b"00.00"),
        ContentType="text/csv",
    )
    assert harness.complete(artifact_id).status_code == 202
    assert harness.worker.run_once()
    assert (
        harness.client.get(f"/api/v1/artifacts/{artifact_id}").json()["error_code"]
        == "UPLOAD_CHECKSUM_MISMATCH"
    )


def test_expired_upload_and_artifact_are_unavailable(
    harness: Harness, admin_engine: Engine
) -> None:
    artifact_id = harness.ready()
    past = datetime.now(UTC) - timedelta(seconds=10)
    with transaction(admin_engine) as db:
        db.execute(
            update(Artifact)
            .where(Artifact.id == UUID(artifact_id))
            .values(upload_expires_at=past - timedelta(seconds=1), expires_at=past)
        )
    for path in ("", "/preview", "/download"):
        assert harness.client.get(f"/api/v1/artifacts/{artifact_id}{path}").status_code == 410


def test_reservation_deadline_is_enforced_before_cleanup(
    harness: Harness, admin_engine: Engine
) -> None:
    artifact_id = harness.reserve().json()["artifact"]["id"]
    with transaction(admin_engine) as db:
        db.execute(
            update(Artifact)
            .where(Artifact.id == UUID(artifact_id))
            .values(upload_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert harness.complete(artifact_id).status_code == 410
    assert harness.client.get(f"/api/v1/artifacts/{artifact_id}").status_code == 410


def test_openapi_describes_upload_body_headers_and_cookie_auth(harness: Harness) -> None:
    schema = harness.client.get("/openapi.json").json()
    operation = schema["paths"]["/api/v1/artifacts/uploads"]["post"]
    assert set(operation["requestBody"]["content"]["application/json"]["schema"]["required"]) == {
        "workspace_id",
        "file_name",
        "media_type",
        "size_bytes",
        "sha256",
    }
    assert {item["name"] for item in operation["parameters"]} >= {
        "Origin",
        "X-CSRF-Token",
        "Idempotency-Key",
    }
    assert {"SessionCookie": []} in operation["security"]


def test_cleanup_restarts_expired_native_cursor_safely(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact_id = harness.ready()
    initial = harness.worker.cleanup_once(limit=1)
    # Add another object to force native continuation even with one ready file.
    harness.objects.admin.put_object(
        Bucket=harness.objects.bucket, Key=f"artifacts/{uuid4()}/{uuid4()}", Body=b"orphan"
    )
    initial = harness.worker.cleanup_once(limit=1)
    assert initial.next_cursor is not None
    original = harness.objects.worker.list_version_page
    attempts: list[VersionCursor | None] = []

    def expired(
        prefix: str = "artifacts/", limit: int = 1000, cursor: VersionCursor | None = None
    ) -> VersionPage:
        attempts.append(cursor)
        if cursor is not None:
            raise StorageError()
        return original(prefix, limit, cursor)

    monkeypatch.setattr(harness.objects.worker, "list_version_page", expired)
    restarted = harness.worker.cleanup_once(initial.next_cursor, limit=1)
    assert attempts[0] is not None and attempts[1] is None
    assert restarted.deleted == 0
    assert harness.client.get(f"/api/v1/artifacts/{artifact_id}/preview").status_code == 200


def test_cleanup_preserves_pinned_version_and_collects_orphans_with_pagination(
    harness: Harness,
    runtime_engine: Engine,
    admin_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_id = harness.ready()
    record = ArtifactRepository(runtime_engine).get(harness.user_id, UUID(artifact_id))
    assert record is not None and record.object_version_id is not None
    harness.objects.admin.put_object(
        Bucket=harness.objects.bucket,
        Key=record.object_key,
        Body=b"unreferenced",
        ContentType="text/csv",
    )
    orphan_key = f"artifacts/{uuid4()}/{uuid4()}"
    harness.objects.admin.put_object(Bucket=harness.objects.bucket, Key=orphan_key, Body=b"orphan")
    future = datetime.now(UTC) + timedelta(hours=2)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(future.timestamp(), tz)

    monkeypatch.setattr("conceptflowai.artifacts.worker.datetime", Clock)
    cursor: CleanupCursor | None = None
    deleted = 0
    for _ in range(10):
        result = harness.worker.cleanup_once(cursor, limit=1)
        deleted += result.deleted
        cursor = CleanupCursor.decode(result.next_cursor.encode()) if result.next_cursor else None
        if cursor is None:
            break
    assert cursor is None and deleted == 2
    assert harness.objects.api.read(record.object_key, record.object_version_id, len(DATA)) == DATA
    with pytest.raises(StorageMissing):
        harness.objects.api.head(orphan_key)
    with transaction(admin_engine) as db:
        db.execute(
            update(Artifact)
            .where(Artifact.id == UUID(artifact_id))
            .values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
                upload_expires_at=datetime.now(UTC) - timedelta(seconds=2),
            )
        )
    result = harness.worker.cleanup_once()
    assert result.expired == 1 and result.deleted == 1
    with pytest.raises(StorageMissing):
        harness.objects.api.read(record.object_key, record.object_version_id, len(DATA))
