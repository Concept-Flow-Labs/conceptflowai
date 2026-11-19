"""Durable PostgreSQL acceptance, fenced transitions and least-privilege roles."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import RuntimeRoleError, create_database_engine, transaction
from conceptflowai.runtime.models import (
    Run,
    RunStep,
    RuntimeOutbox,
    RuntimeWorkspaceCapacity,
    StepAttempt,
)
from conceptflowai.runtime.repository import (
    Claim,
    PreparedRun,
    RunRecord,
    RunRepository,
    RuntimeCapacityError,
    RuntimeConflictError,
    RuntimeIdempotencyConflict,
    RuntimeJobs,
    RuntimeNotFoundError,
    RuntimePermissionError,
    verify_runtime_worker_role,
)
from conceptflowai.tenancy.models import AuthSession, Membership, User
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.documents import InstalledImplementation, publication_snapshot
from conceptflowai.workflows.repository import WorkflowRepository
from conceptflowai.workflows.validation import node_manifests

pytestmark = pytest.mark.integration
FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/workflow-schema/fixtures/sales-report.valid.json"
)


@dataclass(frozen=True)
class Actors:
    owner: UUID
    workspace: UUID
    outsider: UUID
    other_workspace: UUID
    workflow: UUID


@pytest.fixture
def runtime_worker_engine(runtime_engine: Engine) -> Iterator[Engine]:
    url = runtime_engine.url.set(
        username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
    )
    engine = create_database_engine(url.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def actors(runtime_engine: Engine, admin_engine: Engine) -> Iterator[Actors]:
    with admin_engine.begin() as connection:
        connection.execute(delete(Run))
    auth, tenancy = AuthStore(runtime_engine), TenancyRepository(runtime_engine)
    first = auth.sign_in(VerifiedIdentity("runtime-tests", uuid4().hex, None, False), 600)[
        1
    ].user_id
    second = auth.sign_in(VerifiedIdentity("runtime-tests", uuid4().hex, None, False), 600)[
        1
    ].user_id
    workspace = tenancy.list_workspaces(first)[0].id
    other = tenancy.list_workspaces(second)[0].id
    workflows = WorkflowRepository(runtime_engine)

    def document(identity: UUID) -> dict[str, Any]:
        candidate: dict[str, Any] = json.loads(FIXTURE.read_text())
        candidate.update(workflow_id="wf_" + identity.hex, revision=0)
        return candidate

    workflow, draft = workflows.create(
        first, workspace, "Runtime fixture", "", document, uuid4().hex, "a" * 64
    )
    installed = {
        key: InstalledImplementation(
            "b" * 64,
            {"template:sales_digest_v1": "c" * 64} if key[0] == "report.render_pdf" else {},
        )
        for key in node_manifests()
    }

    def prepare(
        candidate: dict[str, Any], number: int
    ) -> tuple[dict[str, Any], str, str, list[dict[str, Any]]]:
        snapshot = publication_snapshot(candidate, number, installed)
        return (
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )

    workflows.publish(first, workflow.id, draft.draft_edit_token, prepare, uuid4().hex, "d" * 64)
    try:
        yield Actors(first, workspace, second, other, workflow.id)
    finally:
        with admin_engine.begin() as connection:
            connection.execute(delete(Run))


def accept(
    repository: RunRepository,
    actors: Actors,
    *,
    actor: UUID | None = None,
    key: str | None = None,
    request_hash: str = "e" * 64,
    quota: int = 10,
    timeout: int = 120,
) -> RunRecord:
    return repository.accept(
        actor or actors.owner,
        actors.workflow,
        1,
        key or uuid4().hex,
        request_hash,
        lambda session, revision: PreparedRun(
            {"sales_file": "fixture"},
            ["parse", "aggregate", "pdf", "download"],
            timeout,
            3,
            max_active_runs=quota,
        ),
    )


def complete(jobs: RuntimeJobs, claim: Claim, *, final: bool = False) -> bool:
    assert jobs.mark_started(claim.step.id, claim.lease_token, "f" * 64)
    return jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"value": claim.step.ordinal},
        run_outputs={"report": "fixture-result"} if final else None,
    )


def force_lease_expiry(admin_engine: Engine, claim: Claim) -> None:
    with admin_engine.begin() as connection:
        connection.execute(
            update(RunStep)
            .where(RunStep.id == claim.step.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )


def force_retry_due(admin_engine: Engine, step_id: UUID) -> None:
    with admin_engine.begin() as connection:
        connection.execute(
            update(RunStep)
            .where(RunStep.id == step_id)
            .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
        )


def test_acceptance_is_durable_idempotent_and_initial_wakeup_atomic(
    runtime_engine: Engine, actors: Actors, admin_engine: Engine
) -> None:
    repository = RunRepository(runtime_engine)
    run = accept(repository, actors, key="same-command")
    assert run.state == "QUEUED" and run.state_version == 1
    assert RunRepository(runtime_engine).get(actors.owner, run.id) == run
    assert accept(repository, actors, key="same-command") == run
    with pytest.raises(RuntimeIdempotencyConflict):
        accept(repository, actors, key="same-command", request_hash="1" * 64)
    assert [step.state for step in repository.steps(actors.owner, run.id)] == [
        "READY",
        "PENDING",
        "PENDING",
        "PENDING",
    ]
    assert [event.sequence for event in repository.events(actors.owner, run.id)] == [1]
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(select(RuntimeOutbox.run_id).where(RuntimeOutbox.run_id == run.id))
            == run.id
        )
        assert (
            connection.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            == 1
        )


def test_foreign_context_and_same_workspace_actor_cannot_read_payloads(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = RunRepository(runtime_engine)
    run = accept(repository, actors)
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="admin"
            )
        )
    with pytest.raises(RuntimeNotFoundError):
        repository.get(actors.outsider, run.id)
    with pytest.raises(RuntimeNotFoundError):
        repository.steps(actors.outsider, run.id)
    with pytest.raises(RuntimeNotFoundError):
        repository.cancel(actors.outsider, run.id, run.state_version)
    with transaction(runtime_engine, actors.outsider, actors.workspace) as session:
        assert session.scalars(select(Run).where(Run.id == run.id)).all() == []
        assert session.scalars(select(RunStep).where(RunStep.run_id == run.id)).all() == []
    assert repository.list_own(actors.outsider, actors.workflow) == []


def test_viewer_cannot_accept_or_cancel_and_revocation_fails_claim(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = RunRepository(runtime_engine)
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="viewer"
            )
        )
    with pytest.raises(RuntimePermissionError):
        accept(repository, actors, actor=actors.outsider)
    run = accept(repository, actors)
    with admin_engine.begin() as connection:
        connection.execute(update(User).where(User.id == actors.owner).values(active=False))
    assert RuntimeJobs(runtime_worker_engine).claim("worker") is None
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(select(Run.error_code).where(Run.id == run.id))
            == "AUTHORIZATION_REVOKED"
        )


def test_workspace_capacity_is_atomic_across_different_initiators(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = RunRepository(runtime_engine)
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="operator"
            )
        )

    def create(actor: UUID) -> RunRecord | None:
        try:
            return accept(repository, actors, actor=actor, quota=1)
        except RuntimeCapacityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, [actors.owner, actors.outsider]))
    accepted = [run for run in results if run is not None]
    assert len(accepted) == 1
    run = accepted[0]
    repository.cancel(run.initiator_user_id, run.id, run.state_version)
    assert accept(repository, actors, quota=1).state == "QUEUED"


def test_failed_prepare_leaves_no_run_or_quota_reservation(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = RunRepository(runtime_engine)

    def reject(session: Any, revision: Any) -> PreparedRun:
        raise ValueError("invalid")

    with pytest.raises(ValueError):
        repository.accept(actors.owner, actors.workflow, 1, uuid4().hex, "e" * 64, reject)
    assert repository.list_own(actors.owner, actors.workflow) == []
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            is None
        )


def test_linear_success_commits_results_next_wakeup_and_immutable_history(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    run = accept(repository, actors)
    for index in range(4):
        claim = jobs.claim("worker")
        assert claim is not None and claim.run.id == run.id and claim.step.ordinal == index
        assert len(claim.prior_outputs) == index
        assert complete(jobs, claim, final=index == 3)
        assert (
            jobs.finish(claim.step.id, claim.lease_token, {"duplicate": True}, run_outputs={})
            is False
        )
    finished = repository.get(actors.owner, run.id)
    assert finished.state == "SUCCEEDED" and finished.outputs == {"report": "fixture-result"}
    assert jobs.claim("worker") is None
    sequences = [event.sequence for event in repository.events(actors.owner, run.id)]
    assert sequences == list(range(1, len(sequences) + 1))
    step, attempts = repository.get_step(
        actors.owner, run.id, repository.steps(actors.owner, run.id)[0].id
    )
    assert step.state == "SUCCEEDED" and len(attempts) == 1 and attempts[0].input_digest == "f" * 64
    with pytest.raises(DBAPIError), runtime_worker_engine.begin() as connection:
        connection.execute(update(Run).where(Run.id == run.id).values(outputs={"tampered": True}))
    with pytest.raises(DBAPIError), runtime_worker_engine.begin() as connection:
        connection.execute(
            update(StepAttempt)
            .where(StepAttempt.id == attempts[0].id)
            .values(output={"tampered": True})
        )
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            == 0
        )


def test_concurrent_claim_has_one_owner_and_heartbeat_cannot_exceed_hard_deadline(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda number: jobs.claim(f"worker-{number}"), range(2)))
    active = [claim for claim in claims if claim is not None]
    assert len(active) == 1
    claim = active[0]
    assert jobs.heartbeat(claim.step.id, claim.lease_token, 600)
    with runtime_worker_engine.connect() as connection:
        row = connection.execute(
            select(RunStep.lease_expires_at, RunStep.hard_deadline_at).where(
                RunStep.id == claim.step.id
            )
        ).one()
        assert row.lease_expires_at <= row.hard_deadline_at == claim.step.hard_deadline_at


def test_expired_lease_retry_rejects_stale_result_and_reuses_snapshot(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    run = accept(repository, actors)
    claim = jobs.claim("old-worker")
    assert claim is not None
    force_lease_expiry(admin_engine, claim)
    assert jobs.finish(claim.step.id, claim.lease_token, {"old": True}) is False
    assert jobs.reconcile() >= 1
    force_retry_due(admin_engine, claim.step.id)
    jobs.reconcile()
    retried = jobs.claim("new-worker")
    assert retried is not None
    assert retried.step.id == claim.step.id and retried.lease_token != claim.lease_token
    assert retried.run.inputs == run.inputs and retried.step.attempts == 2
    assert jobs.heartbeat(claim.step.id, claim.lease_token) is False
    assert complete(jobs, retried)


def test_transient_retry_is_bounded_and_deterministic_failure_does_not_retry(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    run = accept(repository, actors)
    for _index in range(3):
        claim = jobs.claim("worker")
        assert claim is not None
        assert jobs.fail(
            claim.step.id, claim.lease_token, "TEMPORARILY_UNAVAILABLE", retryable=True
        )
        if _index < 2:
            force_retry_due(admin_engine, claim.step.id)
            jobs.reconcile()
    assert repository.get(actors.owner, run.id).state == "FAILED"
    second = accept(repository, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    assert jobs.fail(claim.step.id, claim.lease_token, "INPUT_INVALID")
    assert repository.get(actors.owner, second.id).error_code == "INPUT_INVALID"
    assert jobs.claim("worker") is None


def test_cancel_ready_and_running_fences_outputs_and_releases_capacity(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    ready = accept(repository, actors)
    assert repository.cancel(actors.owner, ready.id, ready.state_version).state == "CANCELLED"
    run = accept(repository, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    current = repository.get(actors.owner, run.id)
    with pytest.raises(RuntimeConflictError):
        repository.cancel(actors.owner, run.id, 1)
    requested = repository.cancel(actors.owner, run.id, current.state_version)
    assert requested.state == "CANCEL_REQUESTED"
    assert jobs.finish(claim.step.id, claim.lease_token, {"late": True}) is False
    result = repository.get(actors.owner, run.id)
    assert result.state == "CANCELLED" and result.outputs is None
    assert all(step.state == "CANCELLED" for step in repository.steps(actors.owner, run.id))


def test_authorization_revocation_during_execution_fences_result(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    run = accept(repository, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    with admin_engine.begin() as connection:
        connection.execute(update(User).where(User.id == actors.owner).values(active=False))
    assert jobs.finish(claim.step.id, claim.lease_token, {"private": "late"}) is False
    with admin_engine.connect() as connection:
        row = connection.execute(
            select(Run.state, Run.error_code, Run.outputs).where(Run.id == run.id)
        ).one()
        assert (
            row.state == "FAILED"
            and row.error_code == "AUTHORIZATION_REVOKED"
            and row.outputs is None
        )


def test_outbox_recovery_after_dispatcher_crash_and_duplicate_ack(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    run = accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    hint = jobs.claim_outbox()
    assert hint is not None and hint.run_id == run.id
    assert jobs.claim_outbox() is None
    with admin_engine.begin() as connection:
        connection.execute(
            update(RuntimeOutbox)
            .where(RuntimeOutbox.id == hint.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    retry = jobs.claim_outbox()
    assert retry is not None and retry.id == hint.id and retry.lease_token != hint.lease_token
    assert jobs.complete_outbox(hint.id, hint.lease_token) is False
    assert jobs.complete_outbox(retry.id, retry.lease_token)
    assert jobs.complete_outbox(retry.id, retry.lease_token) is False
    assert jobs.reconcile() >= 1
    assert jobs.claim_outbox() is not None


def test_worker_has_no_identity_secrets_or_immutable_snapshot_privileges(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    run = accept(RunRepository(runtime_engine), actors)
    verify_runtime_worker_role(runtime_worker_engine)
    with pytest.raises(RuntimeRoleError):
        verify_runtime_worker_role(runtime_engine)
    for statement in [
        select(User.email),
        select(AuthSession),
        update(Run).where(Run.id == run.id).values(inputs={"tampered": True}),
    ]:
        with pytest.raises(DBAPIError), runtime_worker_engine.begin() as connection:
            connection.execute(statement)
    with runtime_engine.begin() as connection:
        assert connection.execute(text("SELECT * FROM runtime_outbox")).all() == []


def test_reconciliation_rotates_past_healthy_old_runs(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    oldest = accept(repository, actors)
    healthy = jobs.claim("healthy-worker")
    assert healthy is not None and healthy.run.id == oldest.id
    later = accept(repository, actors)
    abandoned = jobs.claim("dead-worker")
    assert abandoned is not None and abandoned.run.id == later.id
    force_lease_expiry(admin_engine, abandoned)
    assert jobs.reconcile(limit=1) == 0
    assert jobs.reconcile(limit=1) == 1
    assert repository.steps(actors.owner, later.id)[0].state == "RETRY_WAIT"


def test_result_requires_previously_bound_input_digest(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    run = accept(repository, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    assert jobs.finish(claim.step.id, claim.lease_token, {"unbound": True}) is False
    assert repository.steps(actors.owner, run.id)[0].state == "RUNNING"
    assert complete(jobs, claim)


def test_database_rejects_invalid_state_transitions_and_digest_rebinding(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    repository, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    run = accept(repository, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    assert jobs.mark_started(claim.step.id, claim.lease_token, "a" * 64)
    for statement in [
        update(Run).where(Run.id == run.id).values(state="QUEUED"),
        update(RunStep)
        .where(RunStep.id == claim.step.id)
        .values(state="READY", lease_token=None, lease_expires_at=None, hard_deadline_at=None),
        update(StepAttempt).where(StepAttempt.id == claim.attempt_id).values(input_digest="b" * 64),
    ]:
        with pytest.raises(DBAPIError), runtime_worker_engine.begin() as connection:
            connection.execute(statement)
