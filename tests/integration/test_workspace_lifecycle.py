"""Draft PostgreSQL gates for owner review, capability drain and commit fencing."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from conceptflowai.artifacts.generated import GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import transaction
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.operations.models import WorkspaceDeletionJob
from conceptflowai.operations.repository import (
    OperationsConflictError,
    OperationsIdempotencyConflict,
    OperationsNotFoundError,
    OperationsPermissionError,
    OperationsRepository,
    WorkspaceDeletionRecord,
)
from conceptflowai.planning.models import PlanningBudgetWindow, PlanningJob, PlanningPayload
from conceptflowai.planning.repository import PlanningJobs, PlanningRepository
from conceptflowai.runtime.models import Run
from conceptflowai.runtime.repository import RunRepository, RuntimeJobs
from conceptflowai.tenancy.models import Membership, User, Workspace
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.repository import WorkflowNotFoundError, WorkflowRepository
from tests.integration.test_delivery_repository import delivery_engine as delivery_engine
from tests.integration.test_generated_artifacts import stage
from tests.integration.test_planning_repository import LIMITS, submission
from tests.integration.test_planning_repository import planning_engine as planning_engine
from tests.integration.test_runtime_repository import Actors, accept
from tests.integration.test_runtime_repository import actors as actors
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine

pytestmark = pytest.mark.integration


def fence(runtime_engine: Engine, actors: Actors) -> WorkspaceDeletionRecord:
    repository = OperationsRepository(runtime_engine)
    plan = repository.plan(actors.owner, actors.workspace)
    return repository.request(
        actors.owner,
        actors.workspace,
        plan.lifecycle_version,
        plan.plan_hash,
        "delete-" + uuid4().hex,
        "a" * 64,
    )


def test_owner_review_is_exact_idempotent_and_preserves_identity_membership(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository = OperationsRepository(runtime_engine)
    plan = repository.plan(actors.owner, actors.workspace)
    assert plan.workspace_name == "Personal workspace"
    assert plan.record_counts["workflow_revisions"] == 1
    with pytest.raises(OperationsConflictError):
        repository.request(
            actors.owner,
            actors.workspace,
            plan.lifecycle_version + 1,
            plan.plan_hash,
            "delete",
            "a" * 64,
        )
    job = repository.request(actors.owner, actors.workspace, 1, plan.plan_hash, "delete", "a" * 64)
    assert job.state == "FENCED" and job.phase == "AWAITING_OPERATOR"
    assert job.not_before >= job.requested_at + timedelta(seconds=300)
    assert "workspace_name" not in job.reviewed_plan
    assert (
        repository.request(actors.owner, actors.workspace, 1, plan.plan_hash, "delete", "a" * 64)
        == job
    )
    assert repository.status(actors.owner, actors.workspace) == job
    with pytest.raises(OperationsIdempotencyConflict):
        repository.request(actors.owner, actors.workspace, 1, plan.plan_hash, "delete", "b" * 64)
    access = TenancyRepository(runtime_engine).get_workspace(actors.owner, actors.workspace)
    assert (
        access is not None
        and access.lifecycle_state == "DELETING"
        and access.lifecycle_version == 2
    )
    with transaction(admin_engine) as session:
        assert session.scalar(select(User.active).where(User.id == actors.owner)) is True
        assert session.get(Membership, (actors.workspace, actors.owner)) is not None
    with pytest.raises(WorkflowNotFoundError):
        WorkflowRepository(runtime_engine).get(actors.owner, actors.workflow)
    with transaction(runtime_engine, actors.owner, actors.workspace) as session:
        assert (
            session.scalar(
                text("SELECT count(*) FROM workflow_revisions WHERE workspace_id=:workspace"),
                {"workspace": actors.workspace},
            )
            == 0
        )


def test_foreign_and_builder_cannot_read_deletion_projection_or_request(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository = OperationsRepository(runtime_engine)
    with pytest.raises(OperationsNotFoundError):
        repository.plan(actors.outsider, actors.workspace)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="builder")
        )
    with pytest.raises(OperationsPermissionError):
        repository.plan(actors.outsider, actors.workspace)
    with transaction(runtime_engine, actors.outsider) as session:
        assert (
            session.scalar(
                text("SELECT operations_workspace_plan(:workspace)"),
                {"workspace": actors.workspace},
            )
            is None
        )
    with transaction(admin_engine) as session:
        for table, column in (
            ("artifacts", "object_key"),
            ("planning_payloads", "input_payload"),
            ("delivery_effects", "payload"),
            ("users", "email"),
        ):
            assert (
                session.scalar(
                    text(
                        "SELECT has_column_privilege("
                        "'conceptflowai_operations_authorizer',:table,:column,'SELECT')"
                    ),
                    {"table": table, "column": column},
                )
                is False
            )


def test_new_artifact_intent_invalidates_review_and_pins_upload_drain(
    runtime_engine: Engine,
    actors: Actors,
) -> None:
    repository = OperationsRepository(runtime_engine)
    plan = repository.plan(actors.owner, actors.workspace)
    upload = ArtifactRepository(runtime_engine).reserve(
        actors.owner,
        actors.workspace,
        "incoming.csv",
        "text/csv",
        42,
        "a" * 64,
        "incoming",
        "a" * 64,
        900,
        604800,
    )
    with pytest.raises(OperationsConflictError):
        repository.request(
            actors.owner,
            actors.workspace,
            plan.lifecycle_version,
            plan.plan_hash,
            "delete",
            "b" * 64,
        )
    current = repository.plan(actors.owner, actors.workspace)
    job = repository.request(
        actors.owner,
        actors.workspace,
        current.lifecycle_version,
        current.plan_hash,
        "delete",
        "b" * 64,
    )
    assert job.not_before >= upload.upload_expires_at
    assert ArtifactRepository(runtime_engine).get(actors.owner, upload.id) is None


def test_fence_first_rejects_generated_promotion_and_terminates_original_run(
    runtime_engine: Engine,
    admin_engine: Engine,
    runtime_worker_engine: Engine,
    actors: Actors,
) -> None:
    run = accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("fenced-output")
    assert claim is not None
    generated = GeneratedArtifacts(runtime_worker_engine)
    output = stage(generated, claim.step.id, claim.lease_token)
    generated.bind_version(output.id, claim.step.id, claim.lease_token, "generated-version")
    assert jobs.mark_started(claim.step.id, claim.lease_token, "b" * 64)
    fence(runtime_engine, actors)
    assert not jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"table_artifact": str(output.id)},
        generated_artifact_ids=[output.id],
    )
    with transaction(admin_engine) as session:
        assert session.scalar(select(Artifact.state).where(Artifact.id == output.id)) == "STAGING"
        current = session.get(Run, run.id)
        assert (
            current is not None
            and current.state == "FAILED"
            and current.error_code == "WORKSPACE_DELETING"
        )


def test_worker_shared_commit_blocks_fence_until_its_authorized_local_work_finishes(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    actors: Actors,
) -> None:
    repository = OperationsRepository(runtime_engine)
    plan = repository.plan(actors.owner, actors.workspace)
    held, release, entered, done = Event(), Event(), Event(), Event()

    def local_commit() -> None:
        with transaction(runtime_worker_engine) as session:
            assert workspace_active(session, actors.workspace, lock=True)
            held.set()
            assert release.wait(10)

    def request() -> WorkspaceDeletionRecord:
        entered.set()
        try:
            return repository.request(
                actors.owner, actors.workspace, 1, plan.plan_hash, "delete", "a" * 64
            )
        finally:
            done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(local_commit)
        assert held.wait(10)
        second = pool.submit(request)
        assert entered.wait(10)
        try:
            assert not done.wait(0.1)
        finally:
            release.set()
        first.result(timeout=10)
        assert second.result(timeout=10).state == "FENCED"


def test_queued_planner_is_fenced_without_loading_payload_and_releases_reservation(
    runtime_engine: Engine,
    admin_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    with transaction(admin_engine) as session:
        session.execute(delete(PlanningJob))
    job = PlanningRepository(runtime_engine).accept(
        actors.owner, actors.workspace, "plan", "b" * 64, submission(), LIMITS
    )
    fence(runtime_engine, actors)
    assert PlanningJobs(planning_engine).claim("fenced-planner") is None
    with transaction(admin_engine) as session:
        row = session.get(PlanningJob, job.id)
        assert row is not None and row.state == "FAILED" and row.reserved_tokens == 0
        window = session.get(PlanningBudgetWindow, (actors.workspace, row.budget_day))
        assert window is not None and window.reserved_tokens == 0
    with transaction(planning_engine) as session:
        assert session.get(PlanningPayload, job.id) is None


def test_deletion_status_survives_physical_scope_removal_and_fresh_signin_reprovisions(
    runtime_engine: Engine,
    admin_engine: Engine,
) -> None:
    identity = VerifiedIdentity("deletion-status", uuid4().hex, None, False)
    owner = AuthStore(runtime_engine).sign_in(identity, 600)[1].user_id
    workspace = TenancyRepository(runtime_engine).list_workspaces(owner)[0].id
    repository = OperationsRepository(runtime_engine)
    plan = repository.plan(owner, workspace)
    job = repository.request(owner, workspace, 1, plan.plan_hash, "delete", "a" * 64)
    with transaction(admin_engine) as session:
        # Empty isolated fixture simulates a future operator's final metadata
        # removal; no content purge implementation is invoked or claimed.
        session.execute(delete(Workspace).where(Workspace.id == workspace))
    assert repository.status(owner, workspace) == job
    assert repository.request(owner, workspace, 1, plan.plan_hash, "delete", "a" * 64) == job
    AuthStore(runtime_engine).sign_in(identity, 600)
    fresh = TenancyRepository(runtime_engine).list_workspaces(owner)
    assert len(fresh) == 1 and fresh[0].id != workspace and fresh[0].lifecycle_state == "ACTIVE"


def test_fence_and_review_generation_cannot_be_rewritten_by_application_sql(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    job = fence(runtime_engine, actors)
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.owner) as session:
        session.execute(
            update(Workspace)
            .where(Workspace.id == actors.workspace)
            .values(lifecycle_state="ACTIVE", lifecycle_version=3)
        )
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.owner) as session:
        session.execute(
            update(WorkspaceDeletionJob)
            .where(WorkspaceDeletionJob.id == job.id)
            .values(generation=uuid4())
        )

    with transaction(admin_engine) as session:
        workspace = session.get(Workspace, actors.workspace)
        retained = session.get(WorkspaceDeletionJob, job.id)
        assert workspace is not None and workspace.lifecycle_state == "DELETING"
        assert workspace.lifecycle_version == 2
        assert retained is not None and retained.generation == job.generation


def test_late_planner_usage_is_settled_without_publishing_private_result(
    runtime_engine: Engine,
    admin_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    from tests.integration.test_planning_repository import RECEIPT

    with transaction(admin_engine) as session:
        session.execute(delete(PlanningJob))
    record = PlanningRepository(runtime_engine).accept(
        actors.owner, actors.workspace, "late-plan", "b" * 64, submission(), LIMITS
    )
    jobs = PlanningJobs(planning_engine)
    claim = jobs.claim("synthetic-planner")
    assert claim is not None and claim.job.id == record.id
    assert jobs.mark_dispatched(record.id, claim.lease_token)
    fence(runtime_engine, actors)
    assert not jobs.complete(
        record.id, claim.lease_token, "PROPOSAL", {"private": "must not publish"}, RECEIPT
    )
    jobs.reap()
    with transaction(admin_engine) as session:
        row = session.get(PlanningJob, record.id)
        payload = session.get(PlanningPayload, record.id)
        assert (
            row is not None
            and row.state == "FAILED"
            and row.charged_tokens == 50
            and row.reserved_tokens == 0
        )
        assert payload is not None and payload.result is None


@pytest.mark.parametrize("accepted", [True, False])
def test_inflight_delivery_can_record_truthful_receipt_after_fence_without_resend(
    runtime_engine: Engine,
    admin_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    actors: Actors,
    accepted: bool,
) -> None:
    from conceptflowai.delivery.models import DeliveryEffect
    from conceptflowai.delivery.repository import DeliveryJobs, DeliveryRepository
    from tests.integration.test_delivery_repository import (
        ACCEPTED,
        SENDER,
        UNKNOWN,
        approve,
        prepare,
        report,
    )

    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    effect = approve(
        DeliveryRepository(runtime_engine),
        actors,
        prepare(DeliveryRepository(runtime_engine), actors, source),
    )
    jobs = DeliveryJobs(delivery_engine)
    claim = jobs.claim(SENDER.identity_hash, "synthetic-mail")
    assert claim is not None and claim.effect.id == effect.id
    assert jobs.mark_dispatch_started(effect.id, claim.lease_token)
    repository = OperationsRepository(runtime_engine)
    reviewed = repository.plan(actors.owner, actors.workspace)
    assert reviewed.uncertain_effects == 1
    fence(runtime_engine, actors)
    assert not jobs.heartbeat(effect.id, claim.lease_token)
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED if accepted else UNKNOWN)
    assert jobs.claim(SENDER.identity_hash, "no-resend") is None
    assert jobs.claim_reconciliation(SENDER.identity_hash, "no-new-lookup") is None
    with transaction(admin_engine) as session:
        state = session.scalar(select(DeliveryEffect.state).where(DeliveryEffect.id == effect.id))
        assert state == ("ACCEPTED" if accepted else "INDETERMINATE")


def test_promotion_first_holds_shared_fence_and_forces_new_review_after_commit(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import conceptflowai.runtime.repository as runtime_repository

    accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("promotion-before-fence")
    assert claim is not None
    generated = GeneratedArtifacts(runtime_worker_engine)
    output = stage(generated, claim.step.id, claim.lease_token)
    generated.bind_version(output.id, claim.step.id, claim.lease_token, "generated-version")
    assert jobs.mark_started(claim.step.id, claim.lease_token, "b" * 64)
    repository = OperationsRepository(runtime_engine)
    reviewed = repository.plan(actors.owner, actors.workspace)
    original = workspace_active
    held, release, started, finished = Event(), Event(), Event(), Event()

    def barrier(session: Session, workspace_id: UUID, *, lock: bool = False) -> bool:
        result = original(session, workspace_id, lock=lock)
        if lock and not held.is_set():
            held.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(runtime_repository, "workspace_active", barrier)

    def request() -> WorkspaceDeletionRecord:
        started.set()
        try:
            return repository.request(
                actors.owner,
                actors.workspace,
                reviewed.lifecycle_version,
                reviewed.plan_hash,
                "delete-racing-promotion",
                "a" * 64,
            )
        finally:
            finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        promoted = pool.submit(
            jobs.finish,
            claim.step.id,
            claim.lease_token,
            {"table_artifact": str(output.id)},
            generated_artifact_ids=[output.id],
        )
        assert held.wait(10)
        deletion = pool.submit(request)
        assert started.wait(10)
        try:
            assert not finished.wait(0.1)
        finally:
            release.set()
        assert promoted.result(timeout=10)
        with pytest.raises(OperationsConflictError):
            deletion.result(timeout=10)
    with transaction(admin_engine) as session:
        assert session.scalar(select(Artifact.state).where(Artifact.id == output.id)) == "READY"
    assert fence(runtime_engine, actors).state == "FENCED"


def test_lifecycle_downgrade_refuses_retained_intent_in_disposable_database() -> None:
    from alembic import command

    from tests.integration.conftest import disposable_identity_database, migration_config

    with disposable_identity_database() as database:
        identity = VerifiedIdentity("fence-rollback", uuid4().hex, None, False)
        actor = AuthStore(database.runtime_engine).sign_in(identity, 600)[1].user_id
        workspace = TenancyRepository(database.runtime_engine).list_workspaces(actor)[0].id
        repository = OperationsRepository(database.runtime_engine)
        current = repository.plan(actor, workspace)
        job = repository.request(actor, workspace, 1, current.plan_hash, "delete", "a" * 64)
        with pytest.raises(DBAPIError), database.admin_engine.begin() as connection:
            config = migration_config()
            config.attributes["connection"] = connection
            command.downgrade(config, "0010_scheduling_inputs")
        assert repository.status(actor, workspace) == job
