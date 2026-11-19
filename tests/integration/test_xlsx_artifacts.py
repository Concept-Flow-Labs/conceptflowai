"""Exact XLSX upload profiles share existing private snapshot and validation fences."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.artifacts.formats import (
    CSV_MEDIA_TYPE,
    CSV_UPLOAD_PROFILE,
    XLSX_MEDIA_TYPE,
    XLSX_UPLOAD_PROFILE,
)
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import (
    ArtifactIdempotencyConflict,
    ArtifactJobs,
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactRepository,
)
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import transaction
from conceptflowai.tenancy.models import Membership
from conceptflowai.tenancy.repository import TenancyRepository
from tests.integration.conftest import disposable_identity_database, migration_config
from tests.integration.test_artifact_repository import DATA, DIGEST, PREVIEW, Owners
from tests.integration.test_artifact_repository import owners as owners
from tests.integration.test_artifact_repository import worker_engine as worker_engine

pytestmark = pytest.mark.integration


def reserve(
    repository: ArtifactRepository,
    owners: Owners,
    media_type: str = XLSX_MEDIA_TYPE,
    *,
    key: str | None = None,
    request_hash: str = "a" * 64,
) -> ArtifactRecord:
    # Validation is synthetic metadata here; parser tests cover actual file content.
    return repository.reserve(
        owners.first,
        owners.first_workspace,
        "sales.xlsx",
        media_type,
        len(DATA),
        DIGEST,
        key or uuid4().hex,
        request_hash,
        600,
        604800,
    )


@pytest.mark.parametrize(
    "mime,profile", [(CSV_MEDIA_TYPE, CSV_UPLOAD_PROFILE), (XLSX_MEDIA_TYPE, XLSX_UPLOAD_PROFILE)]
)
def test_server_selects_exact_upload_profile_and_preserves_full_mime(
    runtime_engine: Engine,
    owners: Owners,
    mime: str,
    profile: str,
) -> None:
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners, mime, key="same-upload")
    assert (
        artifact.origin == "UPLOAD" and artifact.profile == profile and artifact.media_type == mime
    )
    assert artifact.state == "UPLOADING"
    assert repository.get(owners.first, artifact.id) == artifact
    assert reserve(repository, owners, mime, key="same-upload") == artifact
    other = CSV_MEDIA_TYPE if mime == XLSX_MEDIA_TYPE else XLSX_MEDIA_TYPE
    with pytest.raises(ArtifactIdempotencyConflict):
        reserve(repository, owners, other, key="same-upload", request_hash="b" * 64)


@pytest.mark.parametrize(
    "mime,profile",
    [
        (XLSX_MEDIA_TYPE, CSV_UPLOAD_PROFILE),
        (CSV_MEDIA_TYPE, XLSX_UPLOAD_PROFILE),
        (XLSX_MEDIA_TYPE, "arbitrary-profile"),
        ("application/octet-stream", XLSX_UPLOAD_PROFILE),
        ("application/vnd.ms-excel.sheet.macroEnabled.12", XLSX_UPLOAD_PROFILE),
    ],
)
def test_database_rejects_mismatched_or_unapproved_upload_pairs(
    runtime_engine: Engine,
    owners: Owners,
    mime: str,
    profile: str,
) -> None:
    identity = uuid4()
    now = datetime.now(UTC)
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, owners.first, owners.first_workspace) as session,
    ):
        session.execute(
            insert(Artifact).values(
                id=identity,
                workspace_id=owners.first_workspace,
                owner_user_id=owners.first,
                object_key=f"artifacts/{owners.first_workspace}/{identity}",
                origin="UPLOAD",
                profile=profile,
                file_name="sales.xlsx",
                media_type=mime,
                expected_size_bytes=len(DATA),
                expected_sha256=DIGEST,
                state="UPLOADING",
                idempotency_key=uuid4().hex,
                request_hash="a" * 64,
                upload_expires_at=now + timedelta(minutes=10),
                expires_at=now + timedelta(days=7),
            )
        )


def test_xlsx_finalization_is_private_and_cannot_skip_validation(
    runtime_engine: Engine,
    admin_engine: Engine,
    owners: Owners,
) -> None:
    repository = ArtifactRepository(runtime_engine)
    artifact = reserve(repository, owners)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=owners.first_workspace, user_id=owners.second, role="builder")
        )
    assert repository.get(owners.second, artifact.id) is None
    with pytest.raises(ArtifactNotFoundError):
        repository.finalize(owners.second, artifact.id, "foreign-version")
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, owners.first, owners.first_workspace) as session,
    ):
        session.execute(update(Artifact).where(Artifact.id == artifact.id).values(state="READY"))
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, owners.first, owners.first_workspace) as session,
    ):
        session.execute(
            update(Artifact).where(Artifact.id == artifact.id).values(profile=CSV_UPLOAD_PROFILE)
        )
    queued = repository.finalize(owners.first, artifact.id, "xlsx-version")
    assert queued.state == "SCAN_PENDING" and queued.profile == XLSX_UPLOAD_PROFILE
    assert (
        repository.finalize(owners.first, artifact.id, "different-version").object_version_id
        == "xlsx-version"
    )


def test_xlsx_validation_receipt_uses_existing_lease_and_digest_fences(
    runtime_engine: Engine,
    worker_engine: Engine,
    owners: Owners,
) -> None:
    repository, jobs = ArtifactRepository(runtime_engine), ArtifactJobs(worker_engine)
    artifact = reserve(repository, owners)
    repository.finalize(owners.first, artifact.id, "xlsx-version")
    claim = jobs.claim()
    assert claim is not None and claim.id == artifact.id and claim.profile == XLSX_UPLOAD_PROFILE
    assert claim.lease_token is not None
    assert not jobs.finish(
        claim.id,
        uuid4(),
        preview=PREVIEW,
        sha256=DIGEST,
        size_bytes=len(DATA),
        scan_policy="xlsx-bounded-v1",
    )
    assert jobs.finish(
        claim.id,
        claim.lease_token,
        preview=PREVIEW,
        sha256=DIGEST,
        size_bytes=len(DATA),
        scan_policy="xlsx-bounded-v1",
    )
    ready = repository.get(owners.first, artifact.id)
    assert ready is not None and ready.state == "READY" and ready.media_type == XLSX_MEDIA_TYPE
    assert ready.object_version_id == "xlsx-version" and ready.verified_sha256 == DIGEST
    assert ready.scan_policy == "xlsx-bounded-v1"


def test_xlsx_downgrade_refuses_retained_snapshot_then_roundtrips_without_data_loss() -> None:
    with disposable_identity_database() as database:
        user = (
            AuthStore(database.runtime_engine)
            .sign_in(VerifiedIdentity("xlsx-migration-tests", uuid4().hex, None, False), 600)[1]
            .user_id
        )
        workspace = TenancyRepository(database.runtime_engine).list_workspaces(user)[0].id
        repository = ArtifactRepository(database.runtime_engine)
        csv = repository.reserve(
            user,
            workspace,
            "kept.csv",
            CSV_MEDIA_TYPE,
            len(DATA),
            DIGEST,
            "csv-fixture",
            "a" * 64,
            600,
            604800,
        )
        xlsx = repository.reserve(
            user,
            workspace,
            "retained.xlsx",
            XLSX_MEDIA_TYPE,
            len(DATA),
            DIGEST,
            "xlsx-fixture",
            "b" * 64,
            600,
            604800,
        )
        config = migration_config()
        head = ScriptDirectory.from_config(config).get_current_head()
        assert head is not None
        with database.admin_engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
        with pytest.raises(DBAPIError), database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0008_delivery_effects")
        assert repository.get(user, xlsx.id) == xlsx
        with database.admin_engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
        # Remove only this disposable test's XLSX fixture, preserving its CSV.
        with database.admin_engine.begin() as connection:
            connection.execute(delete(Artifact).where(Artifact.id == xlsx.id))
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0008_delivery_effects")
            assert (
                connection.scalar(
                    text(
                        "SELECT character_maximum_length FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name='artifacts' "
                        "AND column_name='media_type'"
                    )
                )
                == 64
            )
        with pytest.raises(DBAPIError):
            repository.reserve(
                user,
                workspace,
                "blocked.xlsx",
                XLSX_MEDIA_TYPE,
                len(DATA),
                DIGEST,
                "still-not-supported",
                "c" * 64,
                600,
                604800,
            )
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
            assert (
                connection.scalar(
                    text(
                        "SELECT character_maximum_length FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name='artifacts' "
                        "AND column_name='media_type'"
                    )
                )
                == 128
            )
        assert repository.get(user, csv.id) == csv
        reaccepted = repository.reserve(
            user,
            workspace,
            "new.xlsx",
            XLSX_MEDIA_TYPE,
            len(DATA),
            DIGEST,
            "re-upgraded",
            "d" * 64,
            600,
            604800,
        )
        assert (
            reaccepted.media_type == XLSX_MEDIA_TYPE and reaccepted.profile == XLSX_UPLOAD_PROFILE
        )
        with transaction(database.admin_engine) as session:
            assert session.scalar(select(Artifact.id).where(Artifact.id == csv.id)) == csv.id
