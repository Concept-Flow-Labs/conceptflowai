"""Physical metadata purge is exercised only in a new isolated PostgreSQL database."""

import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import create_database_engine
from conceptflowai.operations.erasure_journal import ErasureEvent, JournalReceipt, JournalWatermark
from conceptflowai.operations.models import WorkspaceDeletionJob
from conceptflowai.operations.purge import (
    PurgeError,
    PurgePlan,
    PurgeRepository,
    verify_purge_operator_role,
)
from conceptflowai.operations.repository import OperationsRepository
from conceptflowai.runtime.repository import RunRepository
from conceptflowai.tenancy.models import User, Workspace
from conceptflowai.tenancy.repository import TenancyRepository
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_runtime_repository import Actors, accept
from tests.integration.test_runtime_repository import actors as actors

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("OPERATIONS_DATABASE_URL")
        or re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None,
        reason="Use the isolated harness; no metadata purge against a development database.",
    ),
]


@pytest.fixture(scope="module")
def purge_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


@pytest.fixture(scope="module")
def runtime_engine(purge_database: IdentityDatabase) -> Engine:
    return purge_database.runtime_engine


@pytest.fixture(scope="module")
def admin_engine(purge_database: IdentityDatabase) -> Engine:
    return purge_database.admin_engine


@pytest.fixture(scope="module")
def purge_engine(purge_database: IdentityDatabase) -> Iterator[Engine]:
    configured = os.environ["OPERATIONS_DATABASE_URL"]
    engine = create_database_engine(
        make_url(configured)
        .set(database=purge_database.runtime_engine.url.database)
        .render_as_string(hide_password=False)
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def controlled_clock(admin_engine: Engine) -> Iterator[None]:
    try:
        yield
    finally:
        with admin_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION operations_purge_clock() RETURNS timestamptz "
                    "LANGUAGE sql VOLATILE SET search_path=pg_catalog "
                    "AS $$ SELECT clock_timestamp() $$"
                )
            )


def _time(admin_engine: Engine, instant: datetime) -> None:
    assert instant.tzinfo is not None
    # Only the synthetic fixture's migration administrator changes this fixed
    # no-argument function. Neither operator nor app can override its clock.
    with admin_engine.begin() as connection:
        connection.execute(
            text(
                "CREATE OR REPLACE FUNCTION operations_purge_clock() RETURNS timestamptz "
                "LANGUAGE sql VOLATILE SET search_path=pg_catalog AS $$ SELECT "
                "'" + instant.astimezone(UTC).isoformat() + "'::timestamptz $$"
            )
        )


def _fenced(
    runtime: Engine, operators: PurgeRepository, actors: Actors
) -> tuple[PurgePlan, JournalReceipt]:
    owner = OperationsRepository(runtime)
    review = owner.plan(actors.owner, actors.workspace)
    job = owner.request(
        actors.owner,
        actors.workspace,
        review.lifecycle_version,
        review.plan_hash,
        uuid4().hex,
        "a" * 64,
    )
    plan = operators.plan(job.id, job.generation)
    event = ErasureEvent(job.workspace_id, job.id, job.generation, job.requested_at)
    # Synthetic receipt metadata: journal authentication itself has separate
    # real local-file tests. No test loads an operator key or existing journal.
    receipt = JournalReceipt(event, JournalWatermark(1, "b" * 64), "b" * 64, "isolated-test")
    return plan, receipt


def _claim(repository: PurgeRepository, plan: PurgePlan, receipt: JournalReceipt):  # type: ignore[no-untyped-def]
    return repository.claim(
        plan.id,
        plan.generation,
        plan.state_version,
        plan.plan_hash,
        receipt,
        receipt.watermark,
        storage_writers_drained=True,
        provider_calls_drained=True,
    )


def test_operator_has_no_table_access_and_app_cannot_call_purge(
    runtime_engine: Engine,
    purge_engine: Engine,
) -> None:
    verify_purge_operator_role(purge_engine)
    with purge_engine.connect() as connection, pytest.raises(DBAPIError):
        connection.execute(text("SELECT * FROM workspace_deletion_jobs"))
    with runtime_engine.connect() as connection, pytest.raises(DBAPIError):
        connection.execute(
            text("SELECT operations_purge_plan(:job,:generation)"),
            {"job": uuid4(), "generation": uuid4()},
        )


def test_exact_plan_drain_and_event_are_checked_before_claim(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    assert "DRAIN_WINDOW_OPEN" in plan.blockers
    with pytest.raises(PurgeError, match="PURGE_PLAN_CONFLICT"):
        _claim(repository, plan, receipt)
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    plan = repository.plan(plan.id, plan.generation)
    assert not plan.blockers
    with pytest.raises(PurgeError, match="PURGE_PLAN_CONFLICT"):
        repository.claim(
            plan.id,
            plan.generation,
            plan.state_version + 1,
            plan.plan_hash,
            receipt,
            receipt.watermark,
            storage_writers_drained=True,
            provider_calls_drained=True,
        )
    claim = _claim(repository, plan, receipt)
    assert claim.phase == "OBJECTS"
    with pytest.raises(PurgeError, match="PURGE_LEASE_LOST"):
        repository.objects_verified_empty(claim.id, uuid4())
    assert claim.lease_token is not None
    with pytest.raises(PurgeError, match="PURGE_PHASE_CONFLICT"):
        repository.delete_content(claim.id, claim.lease_token)


def test_full_purge_removes_only_target_content_and_preserves_owner_status(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    accept(RunRepository(runtime_engine), actors)
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    assert plan.record_counts["workflow_revisions"] == 1
    assert plan.record_counts["runs"] == 1
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    plan = repository.plan(plan.id, plan.generation)
    claim = _claim(repository, plan, receipt)
    assert claim.lease_token is not None
    token = claim.lease_token
    repository.objects_verified_empty(claim.id, token)
    assert repository.delete_content(claim.id, token).phase == "VERIFY"
    assert repository.complete(claim.id, token).state == "COMPLETED"
    with admin_engine.connect() as connection:
        assert connection.scalar(select(User.active).where(User.id == actors.owner)) is True
        assert (
            connection.scalar(select(Workspace.id).where(Workspace.id == actors.workspace)) is None
        )
        assert (
            connection.scalar(select(Workspace.id).where(Workspace.id == actors.other_workspace))
            is not None
        )
        assert (
            connection.scalar(
                select(WorkspaceDeletionJob.state).where(WorkspaceDeletionJob.id == plan.id)
            )
            == "COMPLETED"
        )
    status = OperationsRepository(runtime_engine).status(actors.owner, actors.workspace)
    assert status is not None and status.state == "COMPLETED"
    assert all(
        value == 0 for value in repository.plan(plan.id, plan.generation).record_counts.values()
    )


def test_concurrent_exact_claims_admit_one_lease(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    plan = repository.plan(plan.id, plan.generation)

    def run() -> str:
        try:
            _claim(repository, plan, receipt)
            return "claimed"
        except PurgeError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as executor:
        result = list(executor.map(lambda _: run(), range(2)))
    assert sorted(result) == ["claimed", "rejected"]


def test_expired_lease_restarts_with_object_review_and_rejects_old_token(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    claim = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert claim.lease_token is not None and claim.lease_expires_at is not None
    repository.objects_verified_empty(claim.id, claim.lease_token)
    _time(admin_engine, claim.lease_expires_at + timedelta(seconds=1))
    resumed = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert resumed.phase == "OBJECTS" and resumed.lease_token != claim.lease_token
    with pytest.raises(PurgeError, match="PURGE_LEASE_LOST"):
        repository.delete_content(claim.id, claim.lease_token)


def test_journal_replay_fences_a_backup_with_no_deletion_job(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    event = ErasureEvent(actors.workspace, uuid4(), uuid4(), datetime(2026, 1, 1, tzinfo=UTC))
    receipt = JournalReceipt(event, JournalWatermark(1, "c" * 64), "c" * 64, "isolated-test")
    plan = repository.replay_fence(receipt, receipt.watermark)
    assert plan.state == "FENCED" and "WORKSPACE_NOT_FENCED" not in plan.blockers
    assert repository.replay_fence(receipt, receipt.watermark) == plan
    assert (
        TenancyRepository(runtime_engine).get_workspace(actors.owner, actors.workspace) is not None
    )
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(Workspace.lifecycle_state).where(Workspace.id == actors.workspace)
            )
            == "DELETING"
        )
        assert (
            connection.scalar(
                select(WorkspaceDeletionJob.id).where(
                    WorkspaceDeletionJob.workspace_id == actors.workspace
                )
            )
            is None
        )
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    claim = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert claim.lease_token is not None
    repository.objects_verified_empty(claim.id, claim.lease_token)
    repository.delete_content(claim.id, claim.lease_token)
    repository.complete(claim.id, claim.lease_token)


def test_user_can_provision_a_fresh_personal_workspace_after_physical_scope_removal(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    identity = VerifiedIdentity("purge-tests", uuid4().hex, None, False)
    auth = AuthStore(runtime_engine)
    owner = auth.sign_in(identity, 600)[1].user_id
    tenancy = TenancyRepository(runtime_engine)
    workspace = tenancy.list_workspaces(owner)[0].id
    scoped = Actors(owner, workspace, actors.outsider, actors.other_workspace, actors.workflow)
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, scoped)
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    claim = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert claim.lease_token is not None
    repository.objects_verified_empty(claim.id, claim.lease_token)
    repository.delete_content(claim.id, claim.lease_token)
    repository.complete(claim.id, claim.lease_token)
    assert auth.sign_in(identity, 600)[1].user_id == owner
    assert tenancy.list_workspaces(owner)[0].id != workspace


def test_abandon_is_resumable_and_immutable_scope_cannot_be_rebound(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    claimed = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert claimed.lease_token is not None
    failed = repository.abandon(claimed.id, claimed.lease_token, "STORAGE_CHECK_FAILED")
    assert failed.state == "NEEDS_ATTENTION" and failed.lease_token is None
    with admin_engine.begin() as connection:
        with pytest.raises(DBAPIError) as rejected:
            connection.execute(
                text("UPDATE workspace_purge_claims SET generation=:generation WHERE id=:id"),
                {"generation": uuid4(), "id": plan.id},
            )
        assert getattr(rejected.value.orig, "sqlstate", None) == "42501"
    resumed = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert resumed.phase == "OBJECTS"


def test_completed_tombstone_can_drive_a_late_object_sweep_without_recreating_owner_job(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    _time(admin_engine, plan.not_before + timedelta(seconds=1))
    claim = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert claim.lease_token is not None
    repository.objects_verified_empty(claim.id, claim.lease_token)
    repository.delete_content(claim.id, claim.lease_token)
    repository.complete(claim.id, claim.lease_token)
    repeated = repository.replay_fence(receipt, receipt.watermark)
    assert repeated.state == "FENCED" and not repeated.workspace_present
    _time(admin_engine, repeated.not_before + timedelta(seconds=1))
    resumed = _claim(repository, repository.plan(plan.id, plan.generation), receipt)
    assert resumed.lease_token is not None
    repository.objects_verified_empty(resumed.id, resumed.lease_token)
    repository.delete_content(resumed.id, resumed.lease_token)
    repository.complete(resumed.id, resumed.lease_token)
    status = OperationsRepository(runtime_engine).status(actors.owner, actors.workspace)
    assert status is not None and status.state == "COMPLETED"


def test_replay_cannot_rebind_an_existing_job_uuid_to_another_workspace(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, receipt = _fenced(runtime_engine, repository, actors)
    event = ErasureEvent(actors.other_workspace, plan.id, plan.generation, plan.requested_at)
    changed = JournalReceipt(event, receipt.watermark, receipt.entry_hash, receipt.key_id)
    with pytest.raises(PurgeError, match="PURGE_JOURNAL_SCOPE_CONFLICT"):
        repository.replay_fence(changed, changed.watermark)
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(Workspace.lifecycle_state).where(Workspace.id == actors.other_workspace)
            )
            == "ACTIVE"
        )
