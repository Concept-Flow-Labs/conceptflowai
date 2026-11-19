"""Real PostgreSQL recurring authority, FIFO reservation and parse consumption."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from dotenv import dotenv_values
from sqlalchemy import Engine, delete, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from conceptflowai.artifacts.generated import GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.db import RuntimeRoleError, create_database_engine, transaction
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.models import (
    ArtifactReference,
    RunStep,
    RuntimeOutbox,
)
from conceptflowai.runtime.repository import RunRepository, RuntimeJobs
from conceptflowai.runtime.service import RunAdmissionLimits
from conceptflowai.scheduling.models import (
    InputCollection,
    InputItem,
    RunInputAssignment,
    ScheduleBinding,
    ScheduleOccurrence,
)
from conceptflowai.scheduling.repository import (
    BindingRecord,
    BindingSpec,
    CollectionSpec,
    InputItemRecord,
    SchedulerJobs,
    SchedulingCapacityError,
    SchedulingConflictError,
    SchedulingIdempotencyConflict,
    SchedulingInputError,
    SchedulingLimits,
    SchedulingNotFoundError,
    SchedulingPermissionError,
    SchedulingRepository,
    verify_scheduler_worker_role,
)
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.models import WorkflowRevision
from tests.integration.test_generated_artifacts import stage
from tests.integration.test_runtime_repository import Actors, accept
from tests.integration.test_runtime_repository import actors as _runtime_actors
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine

pytestmark = pytest.mark.integration
COLUMNS = ["region", "product", "revenue"]
LIMITS = SchedulingLimits()
# Keep the base fixture registered under a distinct name before overriding actors.
runtime_actors = _runtime_actors


@pytest.fixture
def actors(runtime_actors: Actors, admin_engine: Engine) -> Iterator[Actors]:
    try:
        yield runtime_actors
    finally:
        with transaction(admin_engine) as session:
            for kind in (
                RunInputAssignment,
                ScheduleOccurrence,
                ScheduleBinding,
                InputItem,
                InputCollection,
            ):
                session.execute(delete(kind))


@pytest.fixture
def scheduler_engine(runtime_engine: Engine) -> Iterator[Engine]:
    configured = os.environ.get("SCHEDULER_DATABASE_URL") or dotenv_values(
        Path(__file__).resolve().parents[2] / ".env.scheduler"
    ).get("SCHEDULER_DATABASE_URL")
    if not configured:
        if os.environ.get("CFA_REQUIRE_INTEGRATION") == "1":
            pytest.fail("Provision the restricted local scheduler URL before integration tests")
        pytest.skip("Scheduler integration requires the generated private local worker URL")
    engine = create_database_engine(
        make_url(configured)
        .set(
            database=runtime_engine.url.database,
        )
        .render_as_string(hide_password=False)
    )
    try:
        yield engine
    finally:
        engine.dispose()


def kernel() -> ExecutionKernel:
    result = Mock(spec=ExecutionKernel)
    result.verify_snapshot.return_value = ("parse", "aggregate", "pdf", "download")
    result.validate_inputs.side_effect = lambda definition, inputs: dict(inputs)
    return cast(ExecutionKernel, result)


def artifact(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    *,
    rows: int = 2,
    owner: UUID | None = None,
    workspace: UUID | None = None,
    expires: datetime | None = None,
    version: str = "version-1",
) -> UUID:
    repository = ArtifactRepository(runtime_engine)
    user = owner or actors.owner
    row = repository.reserve(
        user,
        workspace or actors.workspace,
        "input.csv",
        "text/csv",
        42,
        "a" * 64,
        uuid4().hex,
        "b" * 64,
        600,
        604800,
    )
    repository.finalize(user, row.id, version)
    with transaction(admin_engine) as session:
        session.execute(
            update(Artifact)
            .where(Artifact.id == row.id)
            .values(
                state="READY",
                verified_sha256="a" * 64,
                verified_size_bytes=42,
                scan_policy="csv-structural-v1",
                preview={"columns": COLUMNS, "rows": [], "row_count": rows},
                expires_at=expires or datetime.now(UTC) + timedelta(days=1),
            )
        )
    return row.id


def setup(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    *,
    attach: bool = True,
    rule: dict[str, Any] | None = None,
    run_limit: int = 10,
    limits: SchedulingLimits = LIMITS,
) -> tuple[SchedulingRepository, BindingRecord, InputItemRecord | None]:
    repository = SchedulingRepository(runtime_engine)
    collection = repository.create_collection(
        actors.owner,
        actors.workspace,
        CollectionSpec("Fresh reports", required_columns=tuple(COLUMNS)),
        uuid4().hex,
        "c" * 64,
    )
    item = (
        repository.attach_item(
            actors.owner,
            collection.id,
            artifact(runtime_engine, admin_engine, actors),
            uuid4().hex,
            "d" * 64,
        )
        if attach
        else None
    )
    with transaction(admin_engine) as session:
        revision = session.scalar(
            select(WorkflowRevision).where(WorkflowRevision.workflow_id == actors.workflow)
        )
        assert revision is not None
        execution_hash = revision.execution_hash
    now = datetime.now(UTC)
    recurrence = rule or {
        "kind": "interval",
        "timezone": "UTC",
        "interval_minutes": 5,
        "anchor": (now - timedelta(minutes=10)).isoformat(),
    }
    binding = repository.create_binding(
        actors.owner,
        actors.workspace,
        BindingSpec(
            actors.workflow,
            1,
            execution_hash,
            collection.id,
            1,
            recurrence,
            max_active_runs=run_limit,
        ),
        uuid4().hex,
        "e" * 64,
        limits,
    )
    binding = repository.activate_binding(
        actors.owner, binding.id, binding.state_version, binding.scope_hash
    )
    # Move only the due cursor to a genuine past occurrence of this exact rule.
    if rule is None:
        with transaction(admin_engine) as session:
            session.execute(
                update(ScheduleBinding)
                .where(ScheduleBinding.id == binding.id)
                .values(next_due_at=now - timedelta(minutes=5))
            )
    return repository, binding, item


def advance(scheduler_engine: Engine, binding: BindingRecord, *, max_active: int = 10) -> Any:
    return SchedulerJobs(scheduler_engine).advance(
        binding.id, kernel(), RunAdmissionLimits(max_active_runs=max_active)
    )


def test_private_collection_and_binding_commands_are_idempotent_and_versioned(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository = SchedulingRepository(runtime_engine)
    spec = CollectionSpec("Fresh", required_columns=tuple(COLUMNS))
    row = repository.create_collection(actors.owner, actors.workspace, spec, "same", "1" * 64)
    assert (
        repository.create_collection(actors.owner, actors.workspace, spec, "same", "1" * 64) == row
    )
    with pytest.raises(SchedulingIdempotencyConflict):
        repository.create_collection(actors.owner, actors.workspace, spec, "same", "2" * 64)
    with pytest.raises(SchedulingNotFoundError):
        repository.get_collection(actors.outsider, row.id)
    paused = repository.pause_collection(actors.owner, row.id, row.state_version)
    with pytest.raises(SchedulingConflictError):
        repository.resume_collection(actors.owner, row.id, row.state_version)
    resumed = repository.resume_collection(actors.owner, row.id, paused.state_version)
    assert resumed.state == "ACTIVE"
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.owner) as session:
        session.execute(
            update(InputCollection)
            .where(InputCollection.id == row.id)
            .values(state_version=resumed.state_version + 2)
        )


def test_attach_requires_exact_owned_ready_inspected_receipt_and_long_version_is_valid(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository = SchedulingRepository(runtime_engine)
    collection = repository.create_collection(
        actors.owner,
        actors.workspace,
        CollectionSpec("Fresh", required_columns=tuple(COLUMNS)),
        "collection",
        "1" * 64,
    )
    source = artifact(runtime_engine, admin_engine, actors, version="v" * 1024)
    readable = ArtifactRepository(runtime_engine).get(actors.owner, source)
    assert readable is not None and readable.state == "READY"
    item = repository.attach_item(actors.owner, collection.id, source, "attach", "2" * 64)
    assert item.artifact_version_id == "v" * 1024 and item.row_count == 2
    assert repository.attach_item(actors.owner, collection.id, source, "attach", "2" * 64) == item
    with pytest.raises(SchedulingConflictError):
        repository.attach_item(actors.owner, collection.id, source, "again", "2" * 64)
    foreign = artifact(
        runtime_engine,
        admin_engine,
        actors,
        owner=actors.outsider,
        workspace=actors.other_workspace,
    )
    with pytest.raises(SchedulingInputError):
        repository.attach_item(actors.owner, collection.id, foreign, "foreign", "2" * 64)
    with transaction(admin_engine) as session:
        session.execute(update(Artifact).where(Artifact.id == source).values(preview={}))
    another = repository.create_collection(
        actors.owner,
        actors.workspace,
        CollectionSpec("Other", required_columns=tuple(COLUMNS)),
        "other",
        "3" * 64,
    )
    with pytest.raises(SchedulingInputError):
        repository.attach_item(actors.owner, another.id, source, "missing", "3" * 64)


def test_activation_pins_scope_current_role_and_never_resets_active_cursor(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    # Exercise revocation on a nonowner builder; a personal workspace's
    # permanent owner membership cannot legally be downgraded.
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="builder")
        )
    actors = replace(actors, owner=actors.outsider, outsider=actors.owner)
    repository, binding, _ = setup(runtime_engine, admin_engine, actors)
    with pytest.raises(SchedulingConflictError):
        repository.activate_binding(
            actors.owner, binding.id, binding.state_version, binding.scope_hash
        )
    paused = repository.pause_binding(actors.owner, binding.id, binding.state_version)
    with pytest.raises(SchedulingConflictError):
        repository.activate_binding(actors.owner, binding.id, paused.state_version, "f" * 64)
    with transaction(admin_engine) as session:
        session.execute(
            update(Membership)
            .where(Membership.workspace_id == actors.workspace, Membership.user_id == actors.owner)
            .values(role="operator")
        )
    with pytest.raises(SchedulingPermissionError):
        repository.activate_binding(
            actors.owner, binding.id, paused.state_version, paused.scope_hash
        )


def test_atomic_admission_persists_one_fifo_input_run_steps_pins_and_outbox(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, first = setup(runtime_engine, admin_engine, actors)
    assert first is not None
    second = repository.attach_item(
        actors.owner,
        binding.collection_id,
        artifact(runtime_engine, admin_engine, actors),
        "second",
        "3" * 64,
    )
    occurrence = advance(scheduler_engine, binding)
    assert (
        occurrence is not None and occurrence.state == "ACCEPTED" and occurrence.item_id == first.id
    )
    assert occurrence.run_id is not None
    run = RunRepository(runtime_engine).get(actors.owner, occurrence.run_id)
    assert run.inputs == {"sales_file": str(first.artifact_id)}
    assert [step.state for step in RunRepository(runtime_engine).steps(actors.owner, run.id)] == [
        "READY",
        "PENDING",
        "PENDING",
        "PENDING",
    ]
    with transaction(admin_engine) as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(ArtifactReference)
                .where(ArtifactReference.run_id == run.id)
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(RuntimeOutbox)
                .where(RuntimeOutbox.run_id == run.id)
            )
            == 1
        )
        assert session.scalar(select(InputItem.state).where(InputItem.id == first.id)) == "RESERVED"
        assert (
            session.scalar(select(InputItem.state).where(InputItem.id == second.id)) == "AVAILABLE"
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(RunInputAssignment)
                .where(RunInputAssignment.run_id == run.id)
            )
            == 1
        )
    assert advance(scheduler_engine, binding) is None


def test_two_schedulers_produce_one_occurrence_and_assignment(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    _, binding, _ = setup(runtime_engine, admin_engine, actors)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: advance(scheduler_engine, binding), range(2)))
    assert sum(value is not None and value.state == "ACCEPTED" for value in outcomes) == 1
    with transaction(admin_engine) as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(ScheduleOccurrence)
                .where(ScheduleOccurrence.binding_id == binding.id)
            )
            == 1
        )
        assert session.scalar(select(func.count()).select_from(RunInputAssignment)) == 1


@pytest.mark.parametrize("reason", ["no_input", "overlap", "quota", "expired", "revoked", "pins"])
def test_blocked_occurrence_advances_without_reserving_or_leaking_capacity(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
    reason: str,
) -> None:
    repository, binding, item = setup(
        runtime_engine, admin_engine, actors, attach=reason != "no_input"
    )
    current_kernel = kernel()
    if reason == "overlap":
        accept(RunRepository(runtime_engine), actors)
    elif reason == "quota":
        with transaction(admin_engine) as session:
            session.execute(
                text(
                    "INSERT INTO runtime_workspace_capacity(workspace_id,active_runs) "
                    "VALUES(:workspace,10) ON CONFLICT(workspace_id) DO UPDATE SET "
                    "active_runs=10"
                ),
                {"workspace": actors.workspace},
            )
    elif reason == "expired":
        assert item is not None
        with transaction(admin_engine) as session:
            expired = datetime.now(UTC) - timedelta(seconds=1)
            session.execute(
                update(Artifact)
                .where(Artifact.id == item.artifact_id)
                .values(expires_at=expired, upload_expires_at=expired)
            )
    elif reason == "revoked":
        with transaction(admin_engine) as session:
            session.execute(update(User).where(User.id == actors.owner).values(active=False))
    elif reason == "pins":
        cast(Mock, current_kernel).verify_snapshot.side_effect = KernelError(
            "IMPLEMENTATION_PIN_MISMATCH"
        )
    occurrence = SchedulerJobs(scheduler_engine).advance(
        binding.id, current_kernel, RunAdmissionLimits()
    )
    assert occurrence is not None and occurrence.state == "SKIPPED" and occurrence.run_id is None
    expected = {
        "no_input": "SCHEDULE_NO_INPUT",
        "overlap": "SCHEDULE_OVERLAP",
        "quota": "SCHEDULE_QUOTA",
        "expired": "SCHEDULE_NO_INPUT",
        "revoked": "SCHEDULE_AUTHORITY_REVOKED",
        "pins": "IMPLEMENTATION_PIN_MISMATCH",
    }
    assert occurrence.error_code == expected[reason]
    with transaction(admin_engine) as session:
        assert session.scalar(select(func.count()).select_from(RunInputAssignment)) == 0
        if item is not None:
            assert session.scalar(select(InputItem.state).where(InputItem.id == item.id)) == (
                "NEEDS_ATTENTION" if reason == "expired" else "AVAILABLE"
            )
        if reason in {"revoked", "pins"}:
            assert (
                session.scalar(
                    select(ScheduleBinding.state).where(ScheduleBinding.id == binding.id)
                )
                == "NEEDS_ATTENTION"
            )
    if reason != "revoked":
        assert repository.list_occurrences(actors.owner, binding.id)[0].id == occurrence.id


def test_queued_cancel_requires_fenced_explicit_release_with_lineage(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    occurrence = advance(scheduler_engine, binding)
    assert occurrence is not None and occurrence.run_id is not None
    reserved = repository.list_items(actors.owner, binding.collection_id)[0]
    with pytest.raises(SchedulingConflictError):
        repository.release_item(actors.owner, item.id, reserved.state_version)
    runs = RunRepository(runtime_engine)
    run = runs.get(actors.owner, occurrence.run_id)
    runs.cancel(actors.owner, run.id, run.state_version)
    stopped = repository.list_items(actors.owner, binding.collection_id)[0]
    assert stopped.state == "NEEDS_ATTENTION"
    with pytest.raises(SchedulingConflictError):
        repository.release_item(actors.owner, item.id, reserved.state_version)
    released = repository.release_item(actors.owner, item.id, stopped.state_version)
    assert released.state == "AVAILABLE" and released.reserved_run_id is None
    with transaction(admin_engine) as session:
        previous = session.scalar(
            select(RunInputAssignment).where(RunInputAssignment.run_id == run.id)
        )
        assert (
            previous is not None
            and previous.released_by == actors.owner
            and previous.released_at is not None
        )


def test_source_success_consumes_atomically_and_downstream_failure_never_requeues(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    runtime_worker_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    occurrence = advance(scheduler_engine, binding)
    assert occurrence is not None and occurrence.run_id is not None
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("scheduled-source")
    assert claim is not None
    generated = GeneratedArtifacts(runtime_worker_engine)
    table = stage(generated, claim.step.id, claim.lease_token)
    generated.bind_version(table.id, claim.step.id, claim.lease_token, "table-version")
    assert jobs.mark_started(claim.step.id, claim.lease_token, "f" * 64)
    assert jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"table_artifact": str(table.id)},
        generated_artifact_ids=[table.id],
    )
    consumed = repository.list_items(actors.owner, binding.collection_id)[0]
    assert consumed.state == "CONSUMED" and consumed.consumed_at is not None
    with transaction(admin_engine) as session:
        receipt = session.scalar(
            select(RunInputAssignment.consumption_receipt).where(
                RunInputAssignment.run_id == occurrence.run_id
            )
        )
        assert receipt is not None
        assert (
            receipt["table_artifact_id"] == str(table.id)
            and receipt["source"]["sha256"] == item.artifact_sha256
        )
    successor = jobs.claim("scheduled-downstream")
    assert successor is not None and jobs.fail(
        successor.step.id, successor.lease_token, "DOWNSTREAM_INVALID"
    )
    assert repository.list_items(actors.owner, binding.collection_id)[0].state == "CONSUMED"
    with pytest.raises(SchedulingConflictError):
        repository.release_item(actors.owner, item.id, consumed.state_version)
    # Lifetime history does not exhaust the bounded pending-input allowance.
    next_item = repository.attach_item(
        actors.owner,
        binding.collection_id,
        artifact(runtime_engine, admin_engine, actors),
        "after-consumption",
        "f" * 64,
        SchedulingLimits(max_items_per_collection=1),
    )
    assert next_item.state == "AVAILABLE"


@pytest.mark.parametrize(
    "code,state",
    [("CSV_HEADER_INVALID", "QUARANTINED"), ("OBJECT_STORE_UNAVAILABLE", "NEEDS_ATTENTION")],
)
def test_terminal_source_outcome_is_visible_and_invalid_input_never_replays(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    runtime_worker_engine: Engine,
    actors: Actors,
    code: str,
    state: str,
) -> None:
    repository, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    advance(scheduler_engine, binding)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("scheduled-failure")
    assert claim is not None and jobs.fail(claim.step.id, claim.lease_token, code)
    current = repository.list_items(actors.owner, binding.collection_id)[0]
    assert current.state == state and current.error_code == code
    if state == "QUARANTINED":
        with pytest.raises(SchedulingConflictError):
            repository.release_item(actors.owner, item.id, current.state_version)


def test_scheduler_role_rejects_app_admin_and_has_no_unrelated_source_or_mutation_grants(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    for engine in (runtime_engine, admin_engine):
        with pytest.raises(RuntimeRoleError):
            verify_scheduler_worker_role(engine)
    repository, binding, _ = setup(runtime_engine, admin_engine, actors)
    for sql in (
        "SELECT email FROM users",
        "SELECT * FROM auth_sessions",
        "SELECT * FROM workflow_drafts",
        "SELECT preview FROM artifacts",
        "UPDATE runs SET state='SUCCEEDED'",
        "DELETE FROM input_items",
    ):
        with pytest.raises(DBAPIError), transaction(scheduler_engine) as session:
            session.execute(text(sql))
    with pytest.raises(DBAPIError), transaction(scheduler_engine) as session:
        session.execute(
            update(ScheduleBinding)
            .where(ScheduleBinding.id == binding.id)
            .values(scope_hash="f" * 64)
        )
    paused = repository.pause_binding(actors.owner, binding.id, binding.state_version)
    with pytest.raises(DBAPIError), transaction(scheduler_engine) as session:
        session.execute(
            update(ScheduleBinding)
            .where(ScheduleBinding.id == paused.id)
            .values(state="ACTIVE", state_version=paused.state_version + 1)
        )


def test_item_pagination_digest_filter_and_foreign_parent_cursor_are_authorized(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, first = setup(runtime_engine, admin_engine, actors)
    assert first is not None
    second = repository.attach_item(
        actors.owner,
        binding.collection_id,
        artifact(runtime_engine, admin_engine, actors),
        "next",
        "f" * 64,
    )
    assert [item.id for item in repository.list_items(actors.owner, binding.collection_id, 1)] == [
        first.id
    ]
    assert [
        item.id
        for item in repository.list_items(actors.owner, binding.collection_id, 1, after=first.id)
    ] == [second.id]
    assert (
        len(
            repository.list_items(
                actors.owner, binding.collection_id, artifact_sha256=first.artifact_sha256
            )
        )
        == 2
    )
    assert (
        repository.list_items(actors.owner, binding.collection_id, artifact_sha256="0" * 64) == []
    )
    with pytest.raises(SchedulingInputError):
        repository.list_items(actors.owner, binding.collection_id, artifact_sha256="INVALID")
    other = repository.create_collection(
        actors.owner, actors.workspace, CollectionSpec("Other"), "other", "e" * 64
    )
    with pytest.raises(SchedulingNotFoundError):
        repository.list_items(actors.owner, other.id, after=first.id)


def test_pending_item_cap_rejects_overflow(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, _ = setup(runtime_engine, admin_engine, actors)
    with pytest.raises(SchedulingCapacityError):
        repository.attach_item(
            actors.owner,
            binding.collection_id,
            artifact(runtime_engine, admin_engine, actors),
            "overflow",
            "f" * 64,
            SchedulingLimits(max_items_per_collection=1),
        )


def test_unowned_same_workspace_actor_cannot_read_or_activate_collections(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, _ = setup(runtime_engine, admin_engine, actors)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="builder")
        )
    assert repository.list_bindings(actors.outsider, actors.workspace) == []
    assert repository.list_collections(actors.outsider, actors.workspace) == []
    with pytest.raises(SchedulingNotFoundError):
        repository.get_binding(actors.outsider, binding.id)
    with pytest.raises(SchedulingNotFoundError):
        repository.activate_binding(
            actors.outsider, binding.id, binding.state_version, binding.scope_hash
        )


@pytest.mark.parametrize("target", ["CONSUMED", "QUARANTINED"])
def test_scheduler_cannot_dispose_an_input_by_direct_sql(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
    target: str,
) -> None:
    _, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    advance(scheduler_engine, binding)
    with pytest.raises(DBAPIError), transaction(scheduler_engine) as session:
        session.execute(
            update(InputItem)
            .where(InputItem.id == item.id)
            .values(state=target, state_version=InputItem.state_version + 1)
        )


def test_runtime_cannot_consume_before_source_success_and_aggregate_scope_is_private(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    runtime_worker_engine: Engine,
    actors: Actors,
) -> None:
    _, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    advance(scheduler_engine, binding)
    with pytest.raises(DBAPIError), transaction(runtime_worker_engine) as session:
        session.execute(
            update(InputItem)
            .where(InputItem.id == item.id)
            .values(
                state="CONSUMED",
                state_version=InputItem.state_version + 1,
                consumed_at=datetime.now(UTC),
            )
        )
    with transaction(runtime_engine, actors.owner) as session:
        assert (
            session.scalar(
                text("SELECT scheduling_binding_count(:workspace)"), {"workspace": actors.workspace}
            )
            == 1
        )
    with transaction(runtime_engine, actors.outsider) as session:
        assert (
            session.scalar(
                text("SELECT scheduling_binding_count(:workspace)"), {"workspace": actors.workspace}
            )
            == 0
        )
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.owner) as session:
        session.execute(
            text("SELECT scheduling_workflow_busy(:workspace,:workflow)"),
            {"workspace": actors.workspace, "workflow": actors.workflow},
        )


def test_misfire_summary_has_no_fabricated_runs_and_bad_cursor_requires_attention(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    rule = {
        "kind": "interval",
        "timezone": "UTC",
        "interval_minutes": 5,
        "anchor": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
    }
    repository, binding, item = setup(runtime_engine, admin_engine, actors, rule=rule)
    assert item is not None
    with transaction(admin_engine) as session:
        row = session.get(ScheduleBinding, binding.id)
        assert row is not None and row.next_due_at is not None
        old = row.next_due_at
        # Exact rule occurrence, one hour behind current cursor, with no catchup allowance.
        row.next_due_at = old - timedelta(hours=1)
    result = SchedulerJobs(scheduler_engine).advance(
        binding.id, kernel(), RunAdmissionLimits(), SchedulingLimits(misfire_grace_seconds=0)
    )
    assert (
        result is not None
        and result.error_code == "SCHEDULE_MISFIRE"
        and result.skipped_count >= 12
    )
    assert repository.list_items(actors.owner, binding.collection_id)[0].state == "AVAILABLE"
    with transaction(admin_engine) as session:
        row = session.get(ScheduleBinding, binding.id)
        assert row is not None
        row.next_due_at = old - timedelta(seconds=1)
    invalid = advance(scheduler_engine, binding)
    assert invalid is not None and invalid.error_code == "SCHEDULE_CURSOR_INVALID"
    assert repository.get_binding(actors.owner, binding.id).state == "NEEDS_ATTENTION"


def test_failed_source_completion_rolls_back_generated_promotion_and_input_disposition(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    runtime_worker_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    result = advance(scheduler_engine, binding)
    assert result is not None
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("scheduled-unbound-table")
    assert claim is not None
    generated = GeneratedArtifacts(runtime_worker_engine)
    table = stage(generated, claim.step.id, claim.lease_token)
    assert jobs.mark_started(claim.step.id, claim.lease_token, "f" * 64)
    assert not jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"table_artifact": str(table.id)},
        generated_artifact_ids=[table.id],
    )
    assert repository.list_items(actors.owner, binding.collection_id)[0].state == "RESERVED"
    with transaction(admin_engine) as session:
        assert session.scalar(select(Artifact.state).where(Artifact.id == table.id)) == "STAGING"
        assert session.scalar(select(RunStep.state).where(RunStep.id == claim.step.id)) == "RUNNING"


def test_missing_reader_runtime_capacity_and_artifact_policy_cannot_silently_expand(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, _ = setup(runtime_engine, admin_engine, actors)
    with pytest.raises(SchedulingConflictError):
        repository.create_binding(
            actors.owner,
            actors.workspace,
            BindingSpec(actors.workflow, 1, "f" * 64, binding.collection_id, 1, binding.recurrence),
            "changed-execution",
            "f" * 64,
        )
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.owner) as session:
        session.execute(
            update(InputCollection)
            .where(InputCollection.id == binding.collection_id)
            .values(max_size_bytes=1)
        )
