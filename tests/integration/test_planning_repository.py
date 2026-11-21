"""Real PostgreSQL planning privacy, usage races, lease fencing and atomic application."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import RuntimeRoleError, create_database_engine, transaction
from conceptflowai.planning.models import (
    PlanningAttempt,
    PlanningBudgetWindow,
    PlanningJob,
    PlanningPayload,
)
from conceptflowai.planning.provider_types import Usage
from conceptflowai.planning.repository import (
    PlanningBudgetError,
    PlanningConflictError,
    PlanningIdempotencyConflict,
    PlanningInputError,
    PlanningJobRecord,
    PlanningJobs,
    PlanningLimits,
    PlanningNotFoundError,
    PlanningPermissionError,
    PlanningRepository,
    PlanningSubmission,
    PlanningUsage,
    verify_planning_worker_role,
)
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.documents import empty_definition
from conceptflowai.workflows.repository import WorkflowRepository

pytestmark = pytest.mark.integration
LIMITS = PlanningLimits(
    "test-budget-v1",
    daily_tokens=600,
    daily_cost_microusd=6000,
    attempt_tokens=100,
    attempt_cost_microusd=1000,
)
RECEIPT = PlanningUsage(Usage(40, 10, 50), 500, "provider-fixture-request", "resolved-test-model")


@dataclass(frozen=True)
class Actors:
    owner: UUID
    workspace: UUID
    other: UUID
    other_workspace: UUID


@pytest.fixture
def planning_engine(runtime_engine: Engine) -> Iterator[Engine]:
    url = runtime_engine.url.set(
        username="conceptflowai_planning_worker", password="conceptflowai-planning-worker-local"
    )
    engine = create_database_engine(url.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def actors(runtime_engine: Engine, admin_engine: Engine) -> Actors:
    with admin_engine.begin() as connection:
        connection.execute(delete(PlanningJob))
    auth, tenancy = AuthStore(runtime_engine), TenancyRepository(runtime_engine)
    first = auth.sign_in(VerifiedIdentity("planning-tests", uuid4().hex, None, False), 600)[
        1
    ].user_id
    second = auth.sign_in(VerifiedIdentity("planning-tests", uuid4().hex, None, False), 600)[
        1
    ].user_id
    return Actors(
        first, tenancy.list_workspaces(first)[0].id, second, tenancy.list_workspaces(second)[0].id
    )


def submission(**changes: Any) -> PlanningSubmission:
    value = PlanningSubmission(
        "fixture",
        "requested-model",
        "planning-v1",
        "prompt-v1",
        "a" * 64,
        "b" * 64,
        "c" * 64,
        "d" * 64,
        {"prompt_bytes": 14},
        {"external_processing": True},
        {"prompt": "PRIVATE-PROMPT"},
    )
    return replace(value, **changes)


def accept(
    repository: PlanningRepository,
    actors: Actors,
    *,
    key: str | None = None,
    proposed: PlanningSubmission | None = None,
    limits: PlanningLimits = LIMITS,
) -> PlanningJobRecord:
    return repository.accept(
        actors.owner,
        actors.workspace,
        key or uuid4().hex,
        "e" * 64,
        proposed or submission(),
        limits,
    )


def ready(
    repository: PlanningRepository,
    jobs: PlanningJobs,
    actors: Actors,
    kind: str = "PROPOSAL",
    proposed: PlanningSubmission | None = None,
) -> PlanningJobRecord:
    job = accept(repository, actors, proposed=proposed)
    claim = jobs.claim("planning-fixture")
    assert claim is not None and claim.job.id == job.id
    assert jobs.mark_dispatched(job.id, claim.lease_token)
    assert jobs.complete(job.id, claim.lease_token, kind, {"safe": "reviewed-proposal"}, RECEIPT)
    return repository.get(actors.owner, job.id)


def test_acceptance_is_private_durable_and_idempotent(
    runtime_engine: Engine, actors: Actors
) -> None:
    repo = PlanningRepository(runtime_engine)
    job = accept(repo, actors, key="same")
    assert accept(PlanningRepository(runtime_engine), actors, key="same") == job
    assert job.reserved_tokens == 300 and job.reserved_cost_microusd == 3000
    assert "PRIVATE-PROMPT" not in repr(job)
    assert repo.input_payload(actors.owner, job.id) == {"prompt": "PRIVATE-PROMPT"}
    assert repo.list_jobs(actors.owner, actors.workspace) == [job]
    with pytest.raises(PlanningIdempotencyConflict):
        repo.accept(actors.owner, actors.workspace, "same", "f" * 64, submission(), LIMITS)
    with pytest.raises(PlanningNotFoundError):
        repo.get(actors.other, job.id)


def test_actor_private_rls_even_for_another_workspace_builder(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo = PlanningRepository(runtime_engine)
    job = accept(repo, actors)
    with transaction(admin_engine) as session:
        session.add(Membership(workspace_id=actors.workspace, user_id=actors.other, role="builder"))
    with pytest.raises(PlanningNotFoundError):
        repo.get(actors.other, job.id)
    with pytest.raises(PlanningNotFoundError):
        repo.input_payload(actors.other, job.id)
    assert repo.list_jobs(actors.other, actors.workspace) == []
    for user, workspace in [
        (actors.other, actors.workspace),
        (actors.owner, actors.other_workspace),
        (None, None),
    ]:
        with transaction(runtime_engine, user, workspace) as session:
            assert session.scalars(select(PlanningJob)).all() == []
            assert session.scalars(select(PlanningPayload)).all() == []
            assert session.scalars(select(PlanningAttempt)).all() == []


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_nonbuilders_cannot_accept(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors, role: str
) -> None:
    with transaction(admin_engine) as session:
        session.add(Membership(workspace_id=actors.workspace, user_id=actors.other, role=role))
    with pytest.raises(PlanningPermissionError):
        PlanningRepository(runtime_engine).accept(
            actors.other, actors.workspace, uuid4().hex, "e" * 64, submission(), LIMITS
        )


def test_concurrent_duplicate_reserves_only_once(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo = PlanningRepository(runtime_engine)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = list(pool.map(lambda _: accept(repo, actors, key="concurrent"), range(4)))
    assert len({job.id for job in jobs}) == 1
    with transaction(admin_engine) as session:
        window = session.get(PlanningBudgetWindow, (actors.workspace, jobs[0].created_at.date()))
        assert window is not None and window.reserved_tokens == 300


def test_budget_race_holds_exact_workspace_allowance(
    runtime_engine: Engine, actors: Actors
) -> None:
    repo = PlanningRepository(runtime_engine)

    def submit(_: int) -> bool:
        try:
            accept(repo, actors)
        except PlanningBudgetError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(submit, range(4))).count(True) == 2
    with pytest.raises(PlanningBudgetError):
        accept(repo, actors, limits=replace(LIMITS, budget_policy_version="new-policy"))


def test_worker_claim_receipt_releases_remaining_reservation(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(repo, jobs, actors)
    assert job.state == "SUCCEEDED" and job.result_kind == "PROPOSAL"
    assert job.result == {"safe": "reviewed-proposal"}
    assert job.reserved_tokens == 0 and job.charged_tokens == 50
    assert job.reserved_cost_microusd == 0 and job.charged_cost_microusd == 500
    attempts = repo.attempts(actors.owner, job.id)
    assert attempts[0].settlement_state == "KNOWN"
    assert (
        attempts[0].usage is not None
        and attempts[0].usage["resolved_model"] == "resolved-test-model"
    )
    with transaction(admin_engine) as session:
        window = session.get(PlanningBudgetWindow, (actors.workspace, job.created_at.date()))
        assert window is not None and window.reserved_tokens == 0 and window.charged_tokens == 50


def test_function_preview_is_private_and_fenced_by_attempt(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors, proposed=submission(input_payload={"purpose": "python_function"}))
    claim = jobs.claim("worker")
    assert claim is not None
    assert not jobs.preview(job.id, uuid4(), "wrong attempt")
    assert jobs.preview(job.id, claim.lease_token, "def main(")
    current = repo.get(actors.owner, job.id)
    assert current.preview_source == "def main(" and current.result is None
    assert repo.list_jobs(actors.owner, actors.workspace)[0].preview_source is None
    with pytest.raises(PlanningNotFoundError):
        repo.get(actors.other, job.id)
    assert repo.cancel(actors.owner, job.id, current.state_version).preview_source is None
    assert not jobs.preview(job.id, claim.lease_token, "late text")


def test_claim_race_never_assigns_one_job_twice(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    accept(repo, actors)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: jobs.claim("worker"), range(2)))
    assert sum(claim is not None for claim in claims) == 1


@pytest.mark.parametrize("dispatched", [False, True])
def test_cancel_accounts_unknown_send_and_late_usage_cannot_write_result(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors, dispatched: bool
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    accepted = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    if dispatched:
        assert jobs.mark_dispatched(accepted.id, claim.lease_token)
    current = repo.get(actors.owner, accepted.id)
    cancelled = repo.cancel(actors.owner, accepted.id, current.state_version)
    assert cancelled.state == "CANCELLED" and cancelled.reserved_tokens == 0
    assert cancelled.charged_tokens == (100 if dispatched else 0)
    assert not jobs.heartbeat(accepted.id, claim.lease_token)
    assert not jobs.mark_dispatched(accepted.id, claim.lease_token)
    if dispatched:
        assert not jobs.complete(
            accepted.id, claim.lease_token, "PROPOSAL", {"late": True}, RECEIPT
        )
        assert repo.get(actors.owner, accepted.id).charged_tokens == 50
        assert jobs.settle_usage(claim.attempt_id, claim.lease_token, RECEIPT)
        with pytest.raises(PlanningConflictError):
            jobs.settle_usage(
                claim.attempt_id, claim.lease_token, replace(RECEIPT, cost_microusd=400)
            )
    assert repo.get(actors.owner, accepted.id).result is None


def test_queued_cancel_requires_current_version(runtime_engine: Engine, actors: Actors) -> None:
    repo = PlanningRepository(runtime_engine)
    job = accept(repo, actors)
    with pytest.raises(PlanningConflictError):
        repo.cancel(actors.owner, job.id, 99)
    cancelled = repo.cancel(actors.owner, job.id, job.state_version)
    assert cancelled.charged_tokens == cancelled.reserved_tokens == 0
    assert cancelled.state == "CANCELLED"


def test_expired_lease_is_fenced_and_retry_keeps_repair_checkpoint(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    first = jobs.claim("worker")
    assert first is not None and jobs.mark_dispatched(job.id, first.lease_token)
    assert jobs.fail(
        job.id,
        first.lease_token,
        "PLANNING_OUTPUT_INVALID",
        retryable=True,
        usage=RECEIPT,
        checkpoint={"candidate": "PRIVATE-REPAIR", "validation_codes": ["INVALID_CONFIG"]},
    )
    with admin_engine.begin() as connection:
        connection.execute(
            update(PlanningJob)
            .where(PlanningJob.id == job.id)
            .values(available_at=text("clock_timestamp()"))
        )
    second = jobs.claim("worker")
    assert second is not None and second.lease_epoch > first.lease_epoch
    assert second.checkpoint == {
        "candidate": "PRIVATE-REPAIR",
        "validation_codes": ["INVALID_CONFIG"],
    }
    assert second.input_payload == first.input_payload
    assert (
        repo.attempts(actors.owner, job.id)[0].request_context_hash
        != repo.attempts(actors.owner, job.id)[1].request_context_hash
    )
    with admin_engine.begin() as connection:
        connection.execute(
            update(PlanningJob)
            .where(PlanningJob.id == job.id)
            .values(lease_expires_at=text("clock_timestamp()-interval '1 second'"))
        )
    assert jobs.reap() == 1
    assert not jobs.complete(job.id, second.lease_token, "PROPOSAL", {"late": True})
    third = jobs.claim("worker")
    assert third is not None and third.lease_epoch > second.lease_epoch
    assert repo.get(actors.owner, job.id).charged_tokens == 50


@pytest.mark.parametrize("revocation", ["membership", "account"])
def test_revocation_blocks_dispatch_completion_and_reaper_releases_budget(
    runtime_engine: Engine,
    planning_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    revocation: str,
) -> None:
    with transaction(admin_engine) as session:
        session.add(Membership(workspace_id=actors.workspace, user_id=actors.other, role="builder"))
    actors = replace(actors, owner=actors.other)
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None
    with transaction(admin_engine) as session:
        if revocation == "membership":
            session.execute(
                delete(Membership).where(
                    Membership.workspace_id == actors.workspace, Membership.user_id == actors.owner
                )
            )
        else:
            session.execute(update(User).where(User.id == actors.owner).values(active=False))
    assert not jobs.mark_dispatched(job.id, claim.lease_token)
    assert not jobs.complete(job.id, claim.lease_token, "PROPOSAL", {"safe": True})
    assert jobs.reap() == 1
    with transaction(admin_engine) as session:
        stored = session.get(PlanningJob, job.id)
        assert stored is not None and stored.state == "FAILED" and stored.reserved_tokens == 0
    with pytest.raises(PlanningNotFoundError):
        repo.get(actors.owner, job.id)


def test_usage_overage_is_recorded_and_blocks_future_admissions(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None and jobs.mark_dispatched(job.id, claim.lease_token)
    overage = PlanningUsage(Usage(80, 30, 110), 2000)
    assert not jobs.complete(job.id, claim.lease_token, "PROPOSAL", {"safe": True}, overage)
    failed = repo.get(actors.owner, job.id)
    assert failed.state == "FAILED" and failed.usage_anomaly
    assert failed.charged_tokens == 110 and failed.charged_cost_microusd == 2000
    with transaction(admin_engine) as session:
        window = session.get(PlanningBudgetWindow, (actors.workspace, failed.created_at.date()))
        assert window is not None and window.blocked and window.charged_tokens == 110
    with pytest.raises(PlanningBudgetError):
        accept(repo, actors)


def test_token_only_policy_keeps_unknown_cost_explicit(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors, limits=replace(LIMITS, attempt_cost_microusd=None))
    claim = jobs.claim("worker")
    assert claim is not None and jobs.mark_dispatched(job.id, claim.lease_token)
    assert jobs.complete(
        job.id, claim.lease_token, "UNSUPPORTED", {"safe": True}, PlanningUsage(Usage(40, 10, 50))
    )
    stored = repo.get(actors.owner, job.id)
    assert stored.cost_mode == "TOKEN_ONLY" and stored.charged_cost_microusd is None
    assert repo.attempts(actors.owner, job.id)[0].cost_unknown
    with transaction(admin_engine) as session:
        window = session.get(PlanningBudgetWindow, (actors.workspace, job.created_at.date()))
        assert window is not None and window.unknown_cost_attempts == 1


def test_apply_creates_unpublished_workflow_once_and_returns_original_application(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(repo, jobs, actors)
    assert job.result_hash is not None

    def prepare(
        identity: UUID, current: dict[str, Any] | None, result: dict[str, Any]
    ) -> dict[str, Any]:
        assert current is None and result == {"safe": "reviewed-proposal"}
        return empty_definition(identity, "Created by review")

    applied = repo.apply_proposal(actors.owner, job.id, job.state_version, job.result_hash, prepare)
    assert applied.applied_workflow_id == job.workflow_id
    workflow, draft = WorkflowRepository(runtime_engine).get(actors.owner, job.workflow_id)
    assert workflow.published_revision is None and draft.definition["revision"] == 0
    assert draft.draft_edit_token == applied.applied_draft_edit_token
    assert (
        repo.apply_proposal(actors.owner, job.id, job.state_version, job.result_hash, prepare)
        == applied
    )
    with pytest.raises(PlanningConflictError):
        repo.apply_proposal(actors.owner, job.id, applied.state_version, "f" * 64, prepare)


def test_apply_callback_failure_rolls_back_new_workflow_and_application(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(repo, jobs, actors)
    assert job.result_hash is not None

    def broken(
        identity: UUID, current: dict[str, Any] | None, result: dict[str, Any]
    ) -> dict[str, Any]:
        raise ValueError("synthetic compile error")

    with pytest.raises(ValueError):
        repo.apply_proposal(actors.owner, job.id, job.state_version, job.result_hash, broken)
    assert repo.get(actors.owner, job.id).applied_at is None
    assert WorkflowRepository(runtime_engine).list_workflows(actors.owner, actors.workspace) == []


def test_existing_draft_apply_uses_immutable_captured_token(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors
) -> None:
    workflows = WorkflowRepository(runtime_engine)
    workflow, draft = workflows.create(
        actors.owner,
        actors.workspace,
        "Before",
        "",
        lambda identity: empty_definition(identity, "Before"),
        uuid4().hex,
        "a" * 64,
    )
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(
        repo,
        jobs,
        actors,
        proposed=submission(
            target_workflow_id=workflow.id, expected_draft_edit_token=draft.draft_edit_token
        ),
    )
    workflows.update_draft(
        actors.owner,
        workflow.id,
        draft.draft_edit_token,
        lambda definition: {**definition, "name": "Concurrent edit"},
    )
    assert job.result_hash is not None
    with pytest.raises(PlanningConflictError):
        repo.apply_proposal(
            actors.owner,
            job.id,
            job.state_version,
            job.result_hash,
            lambda identity, current, result: empty_definition(identity, "Stale overwrite"),
        )
    assert workflows.get(actors.owner, workflow.id)[1].definition["name"] == "Concurrent edit"
    assert repo.get(actors.owner, job.id).applied_at is None


def test_clarification_parent_is_actor_and_workspace_bound(
    runtime_engine: Engine, planning_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    parent = ready(repo, jobs, actors, "CLARIFICATION")
    child = accept(repo, actors, proposed=submission(parent_job_id=parent.id))
    assert child.parent_job_id == parent.id
    with pytest.raises(PlanningNotFoundError):
        repo.accept(
            actors.other,
            actors.other_workspace,
            uuid4().hex,
            "e" * 64,
            submission(parent_job_id=parent.id),
            LIMITS,
        )


def test_payload_retention_can_purge_private_data_without_losing_audit(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(repo, jobs, actors)
    with admin_engine.begin() as connection:
        connection.execute(
            update(PlanningPayload)
            .where(PlanningPayload.job_id == job.id)
            .values(retain_until=text("clock_timestamp()-interval '1 second'"))
        )
    assert repo.get(actors.owner, job.id).result is None
    assert jobs.purge_payloads() == 1
    assert repo.get(actors.owner, job.id).result_hash == job.result_hash
    with pytest.raises(PlanningNotFoundError):
        repo.input_payload(actors.owner, job.id)
    assert job.result_hash is not None
    with pytest.raises(PlanningNotFoundError):
        repo.apply_proposal(
            actors.owner,
            job.id,
            job.state_version,
            job.result_hash,
            lambda identity, current, result: empty_definition(identity, "Expired"),
        )


def test_worker_has_no_workflow_or_artifact_authority(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    verify_planning_worker_role(planning_engine)
    for engine in [runtime_engine, admin_engine]:
        with pytest.raises(RuntimeRoleError):
            verify_planning_worker_role(engine)
    for table in [
        "workflows",
        "workflow_drafts",
        "workflow_revisions",
        "artifacts",
        "auth_sessions",
    ]:
        with pytest.raises(DBAPIError), planning_engine.begin() as connection:
            connection.execute(text(f"SELECT * FROM {table}"))
    with pytest.raises(RuntimeRoleError):
        PlanningRepository(planning_engine).list_jobs(actors.owner, actors.workspace)


@pytest.mark.parametrize(
    "payload", [{"value": float("inf")}, {"value": "\x00"}, {"value": "x" * 262_144}]
)
def test_invalid_private_input_is_rejected_before_storage(
    runtime_engine: Engine, actors: Actors, payload: dict[str, Any]
) -> None:
    with pytest.raises(PlanningInputError):
        accept(
            PlanningRepository(runtime_engine), actors, proposed=submission(input_payload=payload)
        )


def test_replay_survives_payload_retention_and_rejects_changed_command(
    runtime_engine: Engine,
    planning_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors, key="original-command")
    with admin_engine.begin() as connection:
        connection.execute(
            update(PlanningPayload)
            .where(PlanningPayload.job_id == job.id)
            .values(retain_until=text("clock_timestamp()-interval '1 second'"))
        )
    assert jobs.purge_payloads() == 1
    assert repo.replay(actors.owner, actors.workspace, "original-command", "e" * 64) == job
    assert repo.replay(actors.owner, actors.workspace, "missing-command", "e" * 64) is None
    with pytest.raises(PlanningIdempotencyConflict):
        repo.replay(actors.owner, actors.workspace, "original-command", "f" * 64)


def test_unknown_dispatched_attempt_is_charged_before_retry_and_late_receipt_refines_it(
    runtime_engine: Engine,
    planning_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None and jobs.mark_dispatched(job.id, claim.lease_token)
    with admin_engine.begin() as connection:
        connection.execute(
            update(PlanningJob)
            .where(PlanningJob.id == job.id)
            .values(lease_expires_at=text("clock_timestamp()-interval '1 second'"))
        )
    assert jobs.reap() == 1
    waiting = repo.get(actors.owner, job.id)
    assert (
        waiting.state == "QUEUED"
        and waiting.charged_tokens == 100
        and waiting.reserved_tokens == 200
    )
    assert jobs.settle_usage(claim.attempt_id, claim.lease_token, RECEIPT)
    assert repo.get(actors.owner, job.id).charged_tokens == 50
    second = jobs.claim("worker")
    assert second is not None and second.attempt_id != claim.attempt_id
    assert not jobs.complete(job.id, claim.lease_token, "PROPOSAL", {"stale": True}, RECEIPT)
    assert repo.get(actors.owner, job.id).result is None


def test_repeated_retry_exhaustion_cannot_spend_more_than_the_aggregate_reservation(
    runtime_engine: Engine,
    planning_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    for number in range(1, 4):
        claim = jobs.claim("worker")
        assert claim is not None and claim.job.attempts == number
        assert jobs.mark_dispatched(job.id, claim.lease_token)
        assert jobs.fail(job.id, claim.lease_token, "PROVIDER_TIMEOUT", retryable=True)
        with admin_engine.begin() as connection:
            connection.execute(
                update(PlanningJob)
                .where(PlanningJob.id == job.id)
                .values(available_at=text("clock_timestamp()"))
            )
    failed = repo.get(actors.owner, job.id)
    assert failed.state == "FAILED" and failed.charged_tokens == 300 and failed.reserved_tokens == 0
    assert failed.charged_cost_microusd == 3000
    assert jobs.claim("worker") is None


def test_partial_receipt_keeps_known_counters_without_refunding_unknown_usage(
    runtime_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None and jobs.mark_dispatched(job.id, claim.lease_token)
    partial = PlanningUsage(Usage(input_tokens=40), resolved_model="actual-model")
    assert jobs.complete(job.id, claim.lease_token, "CLARIFICATION", {"safe": True}, partial)
    stored = repo.get(actors.owner, job.id)
    assert stored.charged_tokens == 100 and stored.charged_cost_microusd == 1000
    attempt = repo.attempts(actors.owner, job.id)[0]
    assert attempt.settlement_state == "UNKNOWN" and attempt.cost_unknown
    assert attempt.usage is not None and attempt.usage["input_tokens"] == 40
    assert jobs.settle_usage(claim.attempt_id, claim.lease_token, RECEIPT)
    assert repo.get(actors.owner, job.id).charged_tokens == 50


def test_concurrent_apply_commits_one_creation_and_same_application(
    runtime_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(repo, jobs, actors)
    assert job.result_hash is not None
    result_hash = job.result_hash

    def apply(_: int) -> PlanningJobRecord:
        return repo.apply_proposal(
            actors.owner,
            job.id,
            job.state_version,
            result_hash,
            lambda identity, current, result: empty_definition(identity, "Reviewed once"),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        applications = list(pool.map(apply, range(2)))
    assert applications[0] == applications[1]
    assert (
        len(WorkflowRepository(runtime_engine).list_workflows(actors.owner, actors.workspace)) == 1
    )


def test_current_draft_apply_changes_only_editable_draft(
    runtime_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    workflows = WorkflowRepository(runtime_engine)
    workflow, draft = workflows.create(
        actors.owner,
        actors.workspace,
        "Before",
        "",
        lambda identity: empty_definition(identity, "Before"),
        uuid4().hex,
        "a" * 64,
    )
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(
        repo,
        jobs,
        actors,
        proposed=submission(
            target_workflow_id=workflow.id, expected_draft_edit_token=draft.draft_edit_token
        ),
    )
    assert job.result_hash is not None
    applied = repo.apply_proposal(
        actors.owner,
        job.id,
        job.state_version,
        job.result_hash,
        lambda identity, current, result: {**(current or {}), "name": "Reviewed edit"},
    )
    metadata, edited = workflows.get(actors.owner, workflow.id)
    assert metadata.name == edited.definition["name"] == "Reviewed edit"
    assert metadata.published_revision is None and edited.draft_edit_token != draft.draft_edit_token
    assert applied.applied_draft_edit_token == edited.draft_edit_token


def test_nonfinal_complete_looking_usage_keeps_full_unknown_reservation(
    runtime_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None and jobs.mark_dispatched(job.id, claim.lease_token)
    receipt = PlanningUsage(Usage(40, 10, 50), usage_final=False)
    assert jobs.fail(job.id, claim.lease_token, "PROVIDER_INTERRUPTED", usage=receipt)
    failed = repo.get(actors.owner, job.id)
    assert failed.charged_tokens == 100 and failed.charged_cost_microusd == 1000
    attempt = repo.attempts(actors.owner, job.id)[0]
    assert attempt.settlement_state == "UNKNOWN" and attempt.cost_unknown
    assert attempt.usage is not None and attempt.usage["usage_final"] is False
    assert attempt.usage["total_tokens"] == 50
    assert jobs.settle_usage(claim.attempt_id, claim.lease_token, RECEIPT)
    assert repo.get(actors.owner, job.id).charged_tokens == 50


def test_late_overage_fails_unapplied_proposal_and_blocks_review_application(
    runtime_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = accept(repo, actors)
    claim = jobs.claim("worker")
    assert claim is not None and jobs.mark_dispatched(job.id, claim.lease_token)
    assert jobs.complete(job.id, claim.lease_token, "PROPOSAL", {"safe": True})
    succeeded = repo.get(actors.owner, job.id)
    assert succeeded.state == "SUCCEEDED" and succeeded.result_hash is not None
    assert jobs.settle_usage(
        claim.attempt_id, claim.lease_token, PlanningUsage(Usage(90, 30, 120), 1500)
    )
    failed = repo.get(actors.owner, job.id)
    assert failed.state == "FAILED" and failed.error_code == "PLANNING_USAGE_EXCEEDED"
    assert failed.charged_tokens == 120 and failed.charged_cost_microusd == 1500
    with pytest.raises(PlanningConflictError):
        repo.apply_proposal(
            actors.owner,
            job.id,
            failed.state_version,
            succeeded.result_hash,
            lambda identity, current, result: empty_definition(identity, "Unsafe accounting"),
        )


def test_previous_day_usage_anomaly_cannot_be_reset_by_next_day_allowance(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    with transaction(admin_engine) as session:
        session.add(
            PlanningBudgetWindow(
                workspace_id=actors.workspace,
                day=datetime.now(UTC).date() - timedelta(days=1),
                policy_version="old-policy",
                token_limit=600,
                cost_limit_microusd=6000,
                blocked=True,
            )
        )
    with pytest.raises(PlanningBudgetError):
        accept(PlanningRepository(runtime_engine), actors)


def test_app_and_worker_cannot_rewrite_pinned_planning_inputs_or_result(
    runtime_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = PlanningRepository(runtime_engine), PlanningJobs(planning_engine)
    job = ready(repo, jobs, actors)
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, actors.owner, actors.workspace) as session,
    ):
        session.execute(
            update(PlanningJob).where(PlanningJob.id == job.id).values(model="different-model")
        )
    with pytest.raises(DBAPIError), transaction(planning_engine) as session:
        session.execute(
            update(PlanningPayload)
            .where(PlanningPayload.job_id == job.id)
            .values(input_payload={"prompt": "overwritten"})
        )
    with pytest.raises(DBAPIError), transaction(planning_engine) as session:
        session.execute(
            update(PlanningPayload)
            .where(PlanningPayload.job_id == job.id)
            .values(result={"different": "result"})
        )
    assert repo.get(actors.owner, job.id).result == job.result


def test_history_is_chronological_with_stable_ties_and_authorized_anchor(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conceptflowai.planning import repository as persistence

    clock = [datetime(2026, 11, 19, 12, tzinfo=UTC)]
    identifiers = iter(UUID(int=value) for value in [3, 1, 2, 4, 5])
    monkeypatch.setattr(persistence, "_now", lambda session: clock[0])
    monkeypatch.setattr(persistence, "uuid4", lambda: next(identifiers))
    repo = PlanningRepository(runtime_engine)
    limits = replace(LIMITS, daily_tokens=1200, daily_cost_microusd=12000)
    history = []
    for offset in [0, 1, 2, 2]:
        clock[0] = datetime(2026, 11, 19, 12, tzinfo=UTC) + timedelta(seconds=offset)
        history.append(
            accept(repo, actors, limits=limits, proposed=submission(new_workflow_id=uuid4()))
        )
    assert [row.id for row in repo.list_jobs(actors.owner, actors.workspace)] == [
        history[3].id,
        history[2].id,
        history[1].id,
        history[0].id,
    ]
    first = repo.list_jobs(actors.owner, actors.workspace, limit=2)
    assert [row.id for row in first] == [history[3].id, history[2].id]
    assert [
        row.id for row in repo.list_jobs(actors.owner, actors.workspace, before=first[-1].id)
    ] == [
        history[1].id,
        history[0].id,
    ]
    with transaction(admin_engine) as session:
        session.add(Membership(workspace_id=actors.workspace, user_id=actors.other, role="builder"))
        session.add(
            Membership(workspace_id=actors.other_workspace, user_id=actors.owner, role="builder")
        )
    foreign = repo.accept(
        actors.owner,
        actors.other_workspace,
        "foreign-scope",
        "e" * 64,
        submission(new_workflow_id=uuid4()),
        limits,
    )
    for actor, anchor in [
        (actors.owner, foreign.id),
        (actors.other, history[0].id),
        (actors.owner, UUID(int=99)),
    ]:
        with pytest.raises(PlanningNotFoundError):
            repo.list_jobs(actor, actors.workspace, before=anchor)


def test_budget_day_uses_utc_when_database_clock_has_non_utc_timezone(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conceptflowai.planning import repository as persistence

    local_clock = datetime(2026, 11, 20, 0, 30, tzinfo=timezone(timedelta(hours=9)))
    monkeypatch.setattr(persistence, "_now", lambda session: local_clock)
    job = accept(PlanningRepository(runtime_engine), actors)
    assert job.created_at.astimezone(UTC).date() == date(2026, 11, 19)
    with transaction(admin_engine) as session:
        assert session.get(PlanningBudgetWindow, (actors.workspace, date(2026, 11, 19))) is not None
        assert session.get(PlanningBudgetWindow, (actors.workspace, date(2026, 11, 20))) is None
