"""Generated-report janitor checks only against disposable test DBs and buckets."""

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

import pytest
from sqlalchemy import Engine, update

from conceptflowai.artifacts.generated import TABLE_MEDIA_TYPE, GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactJobs
from conceptflowai.artifacts.storage import StorageMissing, VersionCursor, VersionPage
from conceptflowai.nodes.tables import parse_csv, serialize_table
from conceptflowai.runtime.repository import RuntimeJobs
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_object_storage import setting
from tests.integration.test_report_journey import ROOT, Journey
from tests.integration.test_report_journey import journey as journey

pytestmark = pytest.mark.integration


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    # The janitor intentionally scans all tenants. Give each destructive cleanup
    # test its own database as well as its own bucket, rather than depending on
    # unrelated session-fixture rows or expiring another test's active metadata.
    with disposable_identity_database() as database:
        yield database


def test_completed_generated_report_supports_native_cleanup_listing(
    journey: Journey, admin_engine: Engine
) -> None:
    # This test may invoke destructive maintenance only within its own fixtures.
    assert journey.objects.bucket.startswith("conceptflowai-test-")
    assert str(admin_engine.url.database).startswith("conceptflowai_test_")
    source = journey.upload()
    run_id, _ = journey.accept(source)
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "SUCCEEDED"
    report_id = UUID(run["outputs"]["report"])
    jobs = journey.scanner.jobs
    assert isinstance(jobs, ArtifactJobs)
    records = jobs.list_all()
    assert len(records) == 4
    assert all(record.state == "READY" for record in records)
    assert sum(record.origin == "GENERATED" for record in records) == 3
    assert any(record.id == report_id and record.profile == "pdf-report-v1" for record in records)
    versions = journey.objects.worker.list_versions()
    assert len(versions) == 4
    for version in versions:
        assert jobs.find_by_key(version.key) is not None
    result = journey.scanner.cleanup_once()
    assert result.expired == result.deleted == 0
    assert result.scanned == 4 and result.next_cursor is None
    assert len(journey.objects.worker.list_versions()) == 4


def age_native_versions(journey: Journey, monkeypatch: pytest.MonkeyPatch) -> None:
    original_listing = journey.objects.worker.list_version_page
    old = datetime.now(UTC) - timedelta(hours=2)

    def aged(
        prefix: str = "artifacts/", limit: int = 1000, cursor: VersionCursor | None = None
    ) -> VersionPage:
        page = original_listing(prefix, limit, cursor)
        return VersionPage(
            [replace(version, last_modified=old) for version in page.versions],
            page.next_cursor,
            replace(page.anchor, last_modified=old) if page.anchor else None,
        )

    monkeypatch.setattr(journey.objects.worker, "list_version_page", aged)


def test_expired_generated_pdf_is_expired_and_deleted_without_touching_live_tables(
    journey: Journey, admin_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert journey.objects.bucket.startswith("conceptflowai-test-")
    assert str(admin_engine.url.database).startswith("conceptflowai_test_")
    source = journey.upload()
    run_id, _ = journey.accept(source)
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "SUCCEEDED"
    report = next(
        row for row in journey.scanner.jobs.list_all() if str(row.id) == run["outputs"]["report"]
    )
    assert report.object_version_id is not None
    now = datetime.now(UTC)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == report.id)
            .values(
                expires_at=now - timedelta(seconds=1), upload_expires_at=now - timedelta(seconds=2)
            )
        )
    age_native_versions(journey, monkeypatch)
    result = journey.scanner.cleanup_once()
    assert result.expired == result.deleted == 1
    assert len(journey.objects.worker.list_versions()) == 3
    expired = journey.scanner.jobs.find_by_key(report.object_key)
    assert expired is not None and expired.state == "EXPIRED" and expired.preview is None
    with pytest.raises(StorageMissing):
        journey.objects.api.read(
            report.object_key, report.object_version_id, report.expected_size_bytes
        )
    assert all(
        row.state == "READY" for row in journey.scanner.jobs.list_all() if row.id != report.id
    )
    assert journey.scanner.cleanup_once().deleted == 0


def test_abandoned_staging_window_expires_even_before_generated_retention_deadline(
    journey: Journey, admin_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert journey.objects.bucket.startswith("conceptflowai-test-")
    assert str(admin_engine.url.database).startswith("conceptflowai_test_")
    source = journey.upload()
    journey.accept(source)
    jobs = RuntimeJobs(journey.worker_engine)
    claim = jobs.claim("cleanup-staging-fixture")
    assert claim is not None
    generated = GeneratedArtifacts(journey.worker_engine)
    data = serialize_table(parse_csv(b"region,revenue\nNorth,1.00\n", ["region"], 10))
    staged = generated.stage(
        claim.step.id,
        claim.lease_token,
        "table",
        TABLE_MEDIA_TYPE,
        "parsed-table.json",
        len(data),
        sha256(data).hexdigest(),
        {},
    )
    stored = journey.objects.api.put_generated(staged.object_key, data, TABLE_MEDIA_TYPE)
    assert generated.bind_version(staged.id, claim.step.id, claim.lease_token, stored.version_id)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == staged.id)
            .values(upload_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    age_native_versions(journey, monkeypatch)
    result = journey.scanner.cleanup_once()
    assert result.expired == result.deleted == 1
    expired = journey.scanner.jobs.find_by_key(staged.object_key)
    assert expired is not None and expired.state == "EXPIRED"
    assert expired.expires_at > datetime.now(UTC)
    with pytest.raises(StorageMissing):
        journey.objects.api.read(staged.object_key, stored.version_id, len(data))
    assert len(journey.objects.worker.list_versions()) == 1


def test_continuous_cli_performs_periodic_generated_cleanup_without_dependency_errors(
    journey: Journey, admin_engine: Engine
) -> None:
    assert journey.objects.bucket.startswith("conceptflowai-test-")
    assert str(admin_engine.url.database).startswith("conceptflowai_test_")
    source = journey.upload()
    run_id, _ = journey.accept(source)
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "SUCCEEDED"
    report = next(
        row for row in journey.scanner.jobs.list_all() if str(row.id) == run["outputs"]["report"]
    )
    now = datetime.now(UTC)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == report.id)
            .values(
                expires_at=now - timedelta(seconds=1), upload_expires_at=now - timedelta(seconds=2)
            )
        )
    env = {
        **os.environ,
        "ARTIFACT_DATABASE_URL": journey.scanner.jobs.engine.url.render_as_string(
            hide_password=False
        ),
        "OBJECT_STORE_ENDPOINT": journey.objects.endpoint,
        "OBJECT_STORE_REGION": "us-east-1",
        "OBJECT_STORE_BUCKET": journey.objects.bucket,
        "OBJECT_STORE_WORKER_ACCESS_KEY": setting(
            "CFA_OBJECT_STORE_TEST_WORKER_ACCESS_KEY", "conceptflowai-worker"
        ),
        "OBJECT_STORE_WORKER_SECRET_KEY": setting(
            "CFA_OBJECT_STORE_TEST_WORKER_SECRET_KEY", "conceptflowai-object-worker-secret"
        ),
        "ARTIFACT_CLEANUP_INTERVAL_SECONDS": "10",
        "ARTIFACT_POLL_SECONDS": "0.1",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "conceptflowai.artifacts.worker"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    expired = False
    try:
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline and process.poll() is None:
            current = journey.scanner.jobs.find_by_key(report.object_key)
            if current is not None and current.state == "EXPIRED":
                expired = True
                break
            time.sleep(0.1)
    finally:
        process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
    assert expired, "continuous test-owned janitor did not expire the generated PDF"
    assert "dependency unavailable" not in stderr.lower()
    assert not stdout
    assert len(journey.objects.worker.list_versions()) == 4
