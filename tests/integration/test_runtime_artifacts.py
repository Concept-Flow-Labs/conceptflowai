"""Bounded active-run retention over real PostgreSQL and isolated object versions."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from conceptflowai.api.app import create_app
from conceptflowai.api.security import SESSION_COOKIE
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactJobs, ArtifactRecord, ArtifactRepository
from conceptflowai.artifacts.storage import StorageMissing, VersionCursor, VersionPage
from conceptflowai.artifacts.worker import ArtifactWorker
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.config import Settings
from conceptflowai.db import create_database_engine, transaction
from conceptflowai.runtime.models import ArtifactReference, Run
from conceptflowai.runtime.repository import (
    PreparedRun,
    RunRecord,
    RunRepository,
    RuntimeInputError,
    RuntimeJobs,
)
from conceptflowai.tenancy.models import Membership
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.repository import RevisionRecord, WorkflowRepository
from tests.integration.test_object_storage import ObjectFixture, put
from tests.integration.test_object_storage import objects as objects

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json"
DATA = b"region,revenue\nNorth,12.34\n"


@dataclass(frozen=True)
class PinActors:
    user_id: UUID
    workspace_id: UUID
    foreign_user_id: UUID
    foreign_workspace_id: UUID
    token: str = field(repr=False)


@pytest.fixture
def actors(runtime_engine: Engine, admin_engine: Engine) -> Iterator[PinActors]:
    store, tenancy = AuthStore(runtime_engine), TenancyRepository(runtime_engine)
    token, first = store.sign_in(
        VerifiedIdentity("runtime-pin-tests", uuid4().hex, None, False), 600
    )
    _, second = store.sign_in(VerifiedIdentity("runtime-pin-tests", uuid4().hex, None, False), 600)
    try:
        yield PinActors(
            first.user_id,
            tenancy.list_workspaces(first.user_id)[0].id,
            second.user_id,
            tenancy.list_workspaces(second.user_id)[0].id,
            token,
        )
    finally:
        # Remove only this test's runs from the disposable fixture database so
        # later global worker scans cannot claim synthetic retention test jobs.
        with admin_engine.begin() as connection:
            connection.execute(
                delete(Run).where(Run.initiator_user_id.in_({first.user_id, second.user_id}))
            )


@pytest.fixture
def artifact_jobs(runtime_engine: Engine) -> Iterator[ArtifactJobs]:
    configured = os.environ.get("ARTIFACT_DATABASE_URL") or dotenv_values(
        ROOT / ".env.artifacts"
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
        yield ArtifactJobs(engine)
    finally:
        engine.dispose()


def artifact(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: PinActors,
    *,
    owner: UUID | None = None,
    workspace: UUID | None = None,
    state: str = "READY",
    version: str | None = None,
) -> ArtifactRecord:
    user_id, workspace_id = owner or actors.user_id, workspace or actors.workspace_id
    repository = ArtifactRepository(runtime_engine)
    reserved = repository.reserve(
        user_id,
        workspace_id,
        "input.csv",
        "text/csv",
        len(DATA),
        sha256(DATA).hexdigest(),
        uuid4().hex,
        "a" * 64,
        60,
        3600,
    )
    if state != "UPLOADING":
        values: dict[str, object] = {"state": state, "object_version_id": version or str(uuid4())}
        if state == "READY":
            values.update(
                verified_sha256=sha256(DATA).hexdigest(),
                verified_size_bytes=len(DATA),
                preview={"columns": ["region", "revenue"], "rows": [["North", "12.34"]]},
                scan_policy="csv-structural-v1",
            )
        with admin_engine.begin() as connection:
            connection.execute(update(Artifact).where(Artifact.id == reserved.id).values(**values))
    result = repository.get(user_id, reserved.id)
    assert result is not None
    return result


def published(runtime_engine: Engine, actors: PinActors) -> UUID:
    repository = WorkflowRepository(runtime_engine)

    def definition(workflow_id: UUID) -> dict[str, object]:
        document: dict[str, object] = json.loads(FIXTURE.read_text())
        document.update(
            workflow_id="wf_" + workflow_id.hex, revision=0, name="Pin fixture", description=""
        )
        return document

    workflow, draft = repository.create(
        actors.user_id,
        actors.workspace_id,
        "Pin fixture",
        "",
        definition,
        uuid4().hex,
        "a" * 64,
    )

    def prepare(
        document: dict[str, object], number: int
    ) -> tuple[dict[str, object], str, str, list[dict[str, object]]]:
        document["revision"] = number
        return document, "b" * 64, "c" * 64, [{"implementation_digest": "d" * 64}]

    repository.publish(
        actors.user_id, workflow.id, draft.draft_edit_token, prepare, uuid4().hex, "e" * 64
    )
    return workflow.id


def accept(
    runtime_engine: Engine,
    actors: PinActors,
    workflow_id: UUID,
    artifact_ids: list[UUID],
    *,
    timeout: int = 120,
) -> RunRecord:
    def prepare(session: Session, revision: RevisionRecord) -> PreparedRun:
        return PreparedRun(
            inputs={"sales_file": str(artifact_ids[0])} if artifact_ids else {},
            ordered_node_ids=[node["id"] for node in revision.definition["nodes"]],
            timeout_seconds=timeout,
            max_attempts=2,
            artifact_ids=artifact_ids,
        )

    return RunRepository(runtime_engine).accept(
        actors.user_id,
        workflow_id,
        1,
        uuid4().hex,
        "f" * 64,
        prepare,
    )


def expire(admin_engine: Engine, artifact_id: UUID) -> None:
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == artifact_id)
            .values(
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
                upload_expires_at=datetime.now(UTC) - timedelta(minutes=2),
            )
        )


def test_accept_pins_exact_ready_snapshot_until_bounded_run_expiry(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors, artifact_jobs: ArtifactJobs
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    run = accept(
        runtime_engine, actors, published(runtime_engine, actors), [owned.id, owned.id], timeout=120
    )
    assert run.artifact_snapshots == [
        {
            "artifact_id": str(owned.id),
            "object_key": owned.object_key,
            "object_version_id": owned.object_version_id,
            "sha256": owned.verified_sha256,
            "size_bytes": owned.verified_size_bytes,
            "media_type": "text/csv",
        }
    ]
    with admin_engine.connect() as connection:
        pins = connection.execute(
            select(ArtifactReference).where(ArtifactReference.run_id == run.id)
        ).all()
        assert len(pins) == 1 and pins[0].required_until == run.expires_at
    assert artifact_jobs.retained_until(owned.id) == run.expires_at
    assert (run.expires_at - run.created_at).total_seconds() == 120


@pytest.mark.parametrize("state", ["UPLOADING", "SCAN_PENDING", "REJECTED", "EXPIRED"])
def test_unready_artifacts_cannot_gain_retention_pins(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors, state: str
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors, state=state)
    with pytest.raises(RuntimeInputError):
        accept(runtime_engine, actors, published(runtime_engine, actors), [owned.id])
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(ArtifactReference.id).where(ArtifactReference.artifact_id == owned.id)
            )
            is None
        )


def test_expired_or_wrong_workspace_artifacts_are_denied(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    expire(admin_engine, owned.id)
    foreign = artifact(
        runtime_engine,
        admin_engine,
        actors,
        owner=actors.foreign_user_id,
        workspace=actors.foreign_workspace_id,
    )
    workflow = published(runtime_engine, actors)
    for identifier in (owned.id, foreign.id, uuid4()):
        with pytest.raises(RuntimeInputError):
            accept(runtime_engine, actors, workflow, [identifier])


def test_active_pin_protects_expired_metadata_until_terminal_cancellation(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors, artifact_jobs: ArtifactJobs
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    run = accept(runtime_engine, actors, published(runtime_engine, actors), [owned.id])
    expire(admin_engine, owned.id)
    artifact_jobs.expire_due()
    preserved = ArtifactRepository(runtime_engine).get(actors.user_id, owned.id)
    assert preserved is not None and preserved.state == "READY" and preserved.preview is not None
    result = RunRepository(runtime_engine).cancel(actors.user_id, run.id, run.state_version)
    assert result.state == "CANCELLED" and artifact_jobs.retained_until(owned.id) is None
    artifact_jobs.expire_due()
    expired = ArtifactRepository(runtime_engine).get(actors.user_id, owned.id)
    assert expired is not None and expired.state == "EXPIRED" and expired.preview is None


def test_pin_bound_and_workspace_composite_reference_are_database_enforced(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    foreign = artifact(
        runtime_engine,
        admin_engine,
        actors,
        owner=actors.foreign_user_id,
        workspace=actors.foreign_workspace_id,
    )
    run = accept(runtime_engine, actors, published(runtime_engine, actors), [])
    for artifact_id, required_until in (
        (owned.id, run.expires_at + timedelta(seconds=1)),
        (foreign.id, run.expires_at),
    ):
        with (
            pytest.raises(DBAPIError),
            transaction(runtime_engine, actors.user_id, actors.workspace_id) as session,
        ):
            session.execute(
                insert(ArtifactReference).values(
                    id=uuid4(),
                    workspace_id=actors.workspace_id,
                    run_id=run.id,
                    artifact_id=artifact_id,
                    purpose="input",
                    required_until=required_until,
                )
            )


def test_real_janitor_preserves_pinned_version_but_deletes_unpinned_overwrite(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: PinActors,
    artifact_jobs: ArtifactJobs,
    objects: ObjectFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both the DB and this bucket are disposable. Never pair an empty test DB
    # with the persistent development bucket when invoking physical cleanup.
    owned = artifact(runtime_engine, admin_engine, actors)
    first = put(objects, owned.object_key, DATA)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact).where(Artifact.id == owned.id).values(object_version_id=first)
        )
    run = accept(runtime_engine, actors, published(runtime_engine, actors), [owned.id])
    second = put(objects, owned.object_key, DATA.replace(b"North", b"South"))
    expire(admin_engine, owned.id)
    original_listing = objects.worker.list_version_page
    old = datetime.now(UTC) - timedelta(hours=2)

    def aged_listing(
        prefix: str = "artifacts/", limit: int = 1000, cursor: VersionCursor | None = None
    ) -> VersionPage:
        page = original_listing(prefix, limit, cursor)
        return VersionPage(
            [replace(version, last_modified=old) for version in page.versions],
            page.next_cursor,
            replace(page.anchor, last_modified=old) if page.anchor else None,
        )

    monkeypatch.setattr(objects.worker, "list_version_page", aged_listing)
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(runtime_engine.url.render_as_string(hide_password=False)),
        redis_url=SecretStr("redis://localhost:56379/0"),
        artifacts_enabled=True,
        app_public_origin="https://localhost:8000",
        api_public_origin="https://localhost:8000",
        object_store_endpoint=objects.endpoint,
        object_store_bucket=objects.bucket,
        object_store_access_key=SecretStr("conceptflowai-local"),
        object_store_secret_key=SecretStr("conceptflowai-object-local-secret"),
    )
    worker = ArtifactWorker(settings, artifact_jobs, objects.worker)
    result = worker.cleanup_once()
    assert result.deleted == 1
    assert objects.api.read(owned.object_key, first, len(DATA)) == DATA
    with pytest.raises(StorageMissing):
        objects.api.read(owned.object_key, second, len(DATA))
    with TestClient(
        create_app(settings, database_engine=runtime_engine, object_storage=objects.api),
        base_url="https://localhost:8000",
    ) as client:
        client.cookies.set(SESSION_COOKIE, actors.token)
        assert client.get(f"/api/v1/artifacts/{owned.id}").status_code == 410
    assert (
        RunRepository(runtime_engine).cancel(actors.user_id, run.id, run.state_version).state
        == "CANCELLED"
    )
    assert worker.cleanup_once().deleted == 1
    with pytest.raises(StorageMissing):
        objects.api.read(owned.object_key, first, len(DATA))


def test_same_workspace_other_uploader_and_own_file_in_another_workspace_are_denied(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors
) -> None:
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership),
            [
                {
                    "workspace_id": actors.workspace_id,
                    "user_id": actors.foreign_user_id,
                    "role": "builder",
                },
                {
                    "workspace_id": actors.foreign_workspace_id,
                    "user_id": actors.user_id,
                    "role": "builder",
                },
            ],
        )
    foreign_owner = artifact(runtime_engine, admin_engine, actors, owner=actors.foreign_user_id)
    foreign_workspace = artifact(
        runtime_engine, admin_engine, actors, workspace=actors.foreign_workspace_id
    )
    workflow = published(runtime_engine, actors)
    for identifier in (foreign_owner.id, foreign_workspace.id):
        with pytest.raises(RuntimeInputError):
            accept(runtime_engine, actors, workflow, [identifier])


def test_elapsed_retention_deadline_does_not_preserve_content_indefinitely(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors, artifact_jobs: ArtifactJobs
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    run = accept(runtime_engine, actors, published(runtime_engine, actors), [owned.id])
    expire(admin_engine, owned.id)
    # Advance only the disposable retention reference's clock boundary, avoiding
    # sleeps or mutation of an immutable run snapshot in this deterministic test.
    with admin_engine.begin() as connection:
        connection.execute(
            update(ArtifactReference)
            .where(ArtifactReference.run_id == run.id)
            .values(
                required_until=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    assert artifact_jobs.retained_until(owned.id) is None
    artifact_jobs.expire_due()
    expired = ArtifactRepository(runtime_engine).get(actors.user_id, owned.id)
    assert expired is not None and expired.state == "EXPIRED"


def test_worker_can_continue_with_unexpired_run_pin_after_ordinary_artifact_expiry(
    runtime_engine: Engine, admin_engine: Engine, actors: PinActors, artifact_jobs: ArtifactJobs
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    run = accept(runtime_engine, actors, published(runtime_engine, actors), [owned.id])
    expire(admin_engine, owned.id)
    artifact_jobs.expire_due()
    configured = os.environ.get("RUNTIME_DATABASE_URL") or dotenv_values(ROOT / ".env.runtime").get(
        "RUNTIME_DATABASE_URL"
    )
    worker_url = (
        make_url(configured)
        if configured
        else runtime_engine.url.set(
            username="conceptflowai_runtime_worker",
            password="conceptflowai-runtime-worker-local",
        )
    )
    engine = create_database_engine(
        worker_url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    try:
        jobs = RuntimeJobs(engine)
        claim = jobs.claim("retention-fixture")
        assert claim is not None and claim.run.id == run.id
        assert jobs.heartbeat(claim.step.id, claim.lease_token)
        assert artifact_jobs.retained_until(owned.id) == run.expires_at
        current = RunRepository(runtime_engine).get(actors.user_id, run.id)
        requested = RunRepository(runtime_engine).cancel(
            actors.user_id, run.id, current.state_version
        )
        assert requested.state == "CANCEL_REQUESTED"
        assert artifact_jobs.retained_until(owned.id) == run.expires_at
        assert not jobs.heartbeat(claim.step.id, claim.lease_token)
        assert RunRepository(runtime_engine).get(actors.user_id, run.id).state == "CANCELLED"
        assert artifact_jobs.retained_until(owned.id) is None
    finally:
        engine.dispose()
