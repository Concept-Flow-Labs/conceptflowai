"""Real PostgreSQL boundaries for upload intents and fenced validation jobs."""

import hashlib
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotenv import dotenv_values
from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import (
    ArtifactExpiredError,
    ArtifactIdempotencyConflict,
    ArtifactJobs,
    ArtifactNotFoundError,
    ArtifactPermissionError,
    ArtifactRecord,
    ArtifactRepository,
    ArtifactStateError,
    verify_artifact_worker_role,
)
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import RuntimeRoleError, create_database_engine, transaction
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.tenancy.repository import TenancyRepository

pytestmark = pytest.mark.integration
DATA = b"region,revenue\nNorth,10.50\n"
DIGEST = hashlib.sha256(DATA).hexdigest()
PREVIEW = {"columns": ["region", "revenue"], "rows": [["North", "10.50"]]}


@dataclass(frozen=True)
class Owners:
    first: UUID
    first_workspace: UUID
    second: UUID
    second_workspace: UUID


@pytest.fixture
def worker_engine(runtime_engine: Engine) -> Iterator[Engine]:
    configured = os.environ.get("ARTIFACT_DATABASE_URL") or dotenv_values(
        Path(__file__).resolve().parents[2] / ".env.artifacts"
    ).get("ARTIFACT_DATABASE_URL")
    url = (
        make_url(configured)
        if configured
        else runtime_engine.url.set(
            username="conceptflowai_artifact_worker", password="conceptflowai-artifact-worker-local"
        )
    )
    engine = create_database_engine(
        url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def owners(admin_engine: Engine, runtime_engine: Engine) -> Iterator[Owners]:
    with transaction(admin_engine) as session:
        session.execute(delete(Artifact))
    store = AuthStore(runtime_engine)
    first = store.sign_in(VerifiedIdentity("artifact-tests", uuid4().hex, None, False), 600)[1]
    second = store.sign_in(VerifiedIdentity("artifact-tests", uuid4().hex, None, False), 600)[1]
    tenancy = TenancyRepository(runtime_engine)
    yield Owners(
        first.user_id,
        tenancy.list_workspaces(first.user_id)[0].id,
        second.user_id,
        tenancy.list_workspaces(second.user_id)[0].id,
    )
    with transaction(admin_engine) as session:
        session.execute(delete(Artifact))


def reserve(
    repository: ArtifactRepository,
    owners: Owners,
    *,
    user_id: UUID | None = None,
    workspace_id: UUID | None = None,
    key: str | None = None,
    request_hash: str = "a" * 64,
) -> ArtifactRecord:
    return repository.reserve(
        user_id or owners.first,
        workspace_id or owners.first_workspace,
        "sales.csv",
        "text/csv",
        len(DATA),
        DIGEST,
        key or uuid4().hex,
        request_hash,
        600,
        604800,
    )


def queued(repository: ArtifactRepository, owners: Owners) -> ArtifactRecord:
    artifact = reserve(repository, owners)
    return repository.finalize(owners.first, artifact.id, "object-version-1")


def finish(jobs: ArtifactJobs, claimed: ArtifactRecord) -> bool:
    assert claimed.lease_token is not None
    return jobs.finish(
        claimed.id,
        claimed.lease_token,
        preview=PREVIEW,
        sha256=DIGEST,
        size_bytes=len(DATA),
        scan_policy="csv-structural-v1",
    )


def test_reservation_is_owner_private_and_idempotent(
    runtime_engine: Engine,
    owners: Owners,
) -> None:
    repository = ArtifactRepository(runtime_engine)
    first = reserve(repository, owners, key="repeated-request")
    assert reserve(repository, owners, key="repeated-request").id == first.id
    assert first.object_key == f"artifacts/{owners.first_workspace}/{first.id}"
    assert first.state == "UPLOADING" and first.object_version_id is None
    assert repository.get(owners.first, first.id) == first
    assert repository.get(owners.second, first.id) is None
    with pytest.raises(ArtifactIdempotencyConflict):
        reserve(repository, owners, key="repeated-request", request_hash="b" * 64)


def test_membership_alone_does_not_grant_another_members_file(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    repository = ArtifactRepository(runtime_engine)
    first = reserve(repository, owners)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=owners.first_workspace, user_id=owners.second, role="builder")
        )
    second = reserve(repository, owners, user_id=owners.second)
    assert repository.get(owners.second, first.id) is None
    assert repository.get(owners.first, second.id) is None
    assert repository.get(owners.second, second.id) is not None


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_read_only_members_cannot_reserve(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
    role: str,
) -> None:
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=owners.first_workspace, user_id=owners.second, role=role)
        )
    with pytest.raises(ArtifactPermissionError):
        reserve(ArtifactRepository(runtime_engine), owners, user_id=owners.second)


def test_unknown_workspace_is_not_disclosed(runtime_engine: Engine, owners: Owners) -> None:
    with pytest.raises(ArtifactNotFoundError):
        reserve(ArtifactRepository(runtime_engine), owners, workspace_id=owners.second_workspace)


def test_finalization_rechecks_current_upload_permission(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    with transaction(admin_engine) as session:
        session.add(
            Membership(
                workspace_id=owners.first_workspace,
                user_id=owners.second,
                role="builder",
            )
        )
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners, user_id=owners.second)
    with transaction(admin_engine) as session:
        session.execute(
            update(Membership)
            .where(
                Membership.workspace_id == owners.first_workspace,
                Membership.user_id == owners.second,
            )
            .values(role="viewer")
        )
    with pytest.raises(ArtifactPermissionError):
        repository.finalize(owners.second, artifact.id, "version-1")
    unchanged = repository.get(owners.second, artifact.id)
    assert unchanged is not None and unchanged.state == "UPLOADING"


def test_rls_ignores_spoofed_workspace_context(runtime_engine: Engine, owners: Owners) -> None:
    artifact = reserve(ArtifactRepository(runtime_engine), owners)
    with transaction(runtime_engine, owners.second, owners.first_workspace) as session:
        assert session.scalars(select(Artifact)).all() == []
    with transaction(runtime_engine, owners.first, owners.second_workspace) as session:
        assert session.scalars(select(Artifact)).all() == []
    with transaction(runtime_engine) as session:
        assert session.scalars(select(Artifact)).all() == []
    with transaction(runtime_engine, owners.first, owners.first_workspace) as session:
        assert session.scalar(select(Artifact.id)) == artifact.id


def test_composite_owner_reference_rejects_other_workspace(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    source = reserve(ArtifactRepository(runtime_engine), owners)
    artifact_id = uuid4()
    with pytest.raises(IntegrityError), transaction(admin_engine) as session:
        session.execute(
            insert(Artifact).values(
                id=artifact_id,
                workspace_id=owners.second_workspace,
                owner_user_id=owners.first,
                object_key=f"artifacts/{owners.second_workspace}/{artifact_id}",
                file_name="sales.csv",
                media_type="text/csv",
                expected_size_bytes=len(DATA),
                expected_sha256=DIGEST,
                upload_expires_at=source.upload_expires_at,
                expires_at=source.expires_at,
                idempotency_key=uuid4().hex,
                request_hash="a" * 64,
            )
        )


def test_api_cannot_mutate_intent_or_mark_unvalidated_file_ready(
    runtime_engine: Engine,
    owners: Owners,
) -> None:
    artifact = reserve(ArtifactRepository(runtime_engine), owners)
    with pytest.raises(DBAPIError), transaction(runtime_engine, owners.first) as session:
        session.execute(
            update(Artifact).where(Artifact.id == artifact.id).values(expected_sha256="b" * 64)
        )
    with pytest.raises(DBAPIError), transaction(runtime_engine, owners.first) as session:
        session.execute(update(Artifact).where(Artifact.id == artifact.id).values(state="READY"))
    unchanged = ArtifactRepository(runtime_engine).get(owners.first, artifact.id)
    assert unchanged is not None and unchanged.state == "UPLOADING"


def test_finalize_pins_first_version_and_is_idempotent(
    runtime_engine: Engine, owners: Owners
) -> None:
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners)
    finalized = repository.finalize(owners.first, artifact.id, "version-1")
    assert finalized.state == "SCAN_PENDING" and finalized.object_version_id == "version-1"
    assert (
        repository.finalize(owners.first, artifact.id, "version-2").object_version_id == "version-1"
    )
    with pytest.raises(ArtifactNotFoundError):
        repository.finalize(owners.second, artifact.id, "version-2")


def test_expired_upload_cannot_finalize(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners, key="expired-key")
    with transaction(admin_engine) as session:
        session.execute(
            update(Artifact)
            .where(Artifact.id == artifact.id)
            .values(upload_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    with pytest.raises(ArtifactExpiredError):
        repository.finalize(owners.first, artifact.id, "version-1")
    with pytest.raises(ArtifactExpiredError):
        reserve(repository, owners, key="expired-key")


def test_worker_claim_and_finish_validated_snapshot(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    repository, jobs = ArtifactRepository(runtime_engine), ArtifactJobs(worker_engine)
    queued_artifact = queued(repository, owners)
    claimed = jobs.claim()
    assert claimed is not None and claimed.id == queued_artifact.id and claimed.attempts == 1
    assert claimed.state == "SCANNING" and jobs.claim() is None
    assert finish(jobs, claimed)
    ready = repository.get(owners.first, claimed.id)
    assert ready is not None and ready.state == "READY"
    assert ready.preview == PREVIEW and ready.verified_sha256 == DIGEST
    assert ready.object_version_id == "object-version-1"
    assert jobs.find_by_key(ready.object_key) == ready


def test_stale_worker_cannot_commit_after_expired_lease(
    runtime_engine: Engine,
    worker_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    jobs = ArtifactJobs(worker_engine)
    queued(ArtifactRepository(runtime_engine), owners)
    stale = jobs.claim()
    assert stale is not None
    with transaction(admin_engine) as session:
        session.execute(
            update(Artifact)
            .where(Artifact.id == stale.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert not finish(jobs, stale)
    current = jobs.claim()
    assert current is not None and current.id == stale.id and current.attempts == 2
    assert current.lease_token != stale.lease_token
    assert not finish(jobs, stale)
    assert finish(jobs, current)


def test_retry_and_attempt_limit_are_bounded(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    jobs = ArtifactJobs(worker_engine)
    artifact = queued(ArtifactRepository(runtime_engine), owners)
    claimed = jobs.claim(max_attempts=1)
    assert claimed is not None and claimed.lease_token is not None
    assert jobs.retry(claimed.id, claimed.lease_token, "OBJECT_STORE_UNAVAILABLE")
    assert jobs.claim(max_attempts=1) is None
    rejected = jobs.find_by_key(artifact.object_key)
    assert rejected is not None and rejected.state == "REJECTED"
    assert rejected.error_code == "WORKER_ATTEMPTS_EXCEEDED"
    with pytest.raises(ArtifactStateError):
        ArtifactRepository(runtime_engine).finalize(owners.first, artifact.id, "another-version")


def test_validation_failure_is_fenced(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    jobs = ArtifactJobs(worker_engine)
    artifact = queued(ArtifactRepository(runtime_engine), owners)
    claimed = jobs.claim()
    assert claimed is not None and claimed.lease_token is not None
    assert not jobs.reject(claimed.id, uuid4(), "CHECKSUM_MISMATCH")
    assert jobs.reject(claimed.id, claimed.lease_token, "CHECKSUM_MISMATCH")
    rejected = jobs.find_by_key(artifact.object_key)
    assert rejected is not None and rejected.state == "REJECTED"


def test_db_rejects_false_validation_digest(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    jobs = ArtifactJobs(worker_engine)
    queued(ArtifactRepository(runtime_engine), owners)
    claimed = jobs.claim()
    assert claimed is not None and claimed.lease_token is not None
    with pytest.raises(IntegrityError):
        jobs.finish(
            claimed.id,
            claimed.lease_token,
            preview=PREVIEW,
            sha256="b" * 64,
            size_bytes=len(DATA),
            scan_policy="csv-structural-v1",
        )
    assert finish(jobs, claimed)


def test_parallel_claim_does_not_duplicate_work(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    jobs = ArtifactJobs(worker_engine)
    queued(ArtifactRepository(runtime_engine), owners)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: jobs.claim(), range(2)))
    assert sum(claim is not None for claim in claims) == 1


def test_expiry_clears_preview_and_fences_workers(
    runtime_engine: Engine,
    worker_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    jobs = ArtifactJobs(worker_engine)
    repository = ArtifactRepository(runtime_engine)
    artifact = queued(repository, owners)
    claimed = jobs.claim()
    assert claimed is not None
    assert finish(jobs, claimed)
    old = datetime.now(UTC) - timedelta(seconds=2)
    with transaction(admin_engine) as session:
        session.execute(
            update(Artifact)
            .where(Artifact.id == artifact.id)
            .values(expires_at=old, upload_expires_at=old - timedelta(seconds=1))
        )
    assert jobs.expire_due() == 1
    expired = repository.get(owners.first, artifact.id)
    assert expired is not None and expired.state == "EXPIRED" and expired.preview is None
    assert not finish(jobs, claimed)


def test_membership_revocation_removes_metadata_for_orphan_collection(
    runtime_engine: Engine,
    admin_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=owners.first_workspace, user_id=owners.second, role="builder")
        )
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners, user_id=owners.second)
    with transaction(admin_engine) as session:
        session.execute(
            delete(Membership).where(
                Membership.workspace_id == owners.first_workspace,
                Membership.user_id == owners.second,
            )
        )
    assert repository.get(owners.second, artifact.id) is None
    assert ArtifactJobs(worker_engine).find_by_key(artifact.object_key) is None


def test_deactivated_user_loses_artifact_access(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners)
    with transaction(admin_engine) as session:
        session.execute(update(User).where(User.id == owners.first).values(active=False))
    assert repository.get(owners.first, artifact.id) is None


def test_worker_has_no_identity_table_access_and_cannot_mutate_intent(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    artifact = reserve(ArtifactRepository(runtime_engine), owners)
    verify_artifact_worker_role(worker_engine)
    with pytest.raises(DBAPIError), transaction(worker_engine) as session:
        session.execute(select(User))
    with pytest.raises(DBAPIError), transaction(worker_engine) as session:
        session.execute(
            update(Artifact)
            .where(Artifact.id == artifact.id)
            .values(object_version_id="other-version")
        )
    with pytest.raises(RuntimeRoleError):
        ArtifactJobs(runtime_engine).claim()
    with pytest.raises(RuntimeRoleError):
        ArtifactRepository(worker_engine).get(owners.first, artifact.id)
