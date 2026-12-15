"""Private acceptance and fenced, transactional execution transitions."""

import copy
import random
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, and_, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased, load_only

from conceptflowai.artifacts.models import Artifact
from conceptflowai.db import RuntimeRoleError, transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError, next_node
from conceptflowai.runtime.models import (
    ArtifactReference,
    Run,
    RunEvent,
    RunStep,
    RuntimeOutbox,
    RuntimeWorkspaceCapacity,
    StepAttempt,
)
from conceptflowai.tenancy.models import Membership, User, Workspace
from conceptflowai.workflows.control import BRANCH_TYPES, JOIN_NODE, MERGE_NODE, dag_execution
from conceptflowai.workflows.documents import canonical_json
from conceptflowai.workflows.lifecycle import require_active_workflow
from conceptflowai.workflows.models import Workflow, WorkflowDraft, WorkflowRevision
from conceptflowai.workflows.repository import RevisionRecord, WorkflowConflictError, _revision
from conceptflowai.workflows.validation import node_manifests

JsonObject = dict[str, Any]
ACTIVE = {"QUEUED", "RUNNING", "CANCEL_REQUESTED"}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"}
SETTLED_DAG_STEPS = {"SUCCEEDED", "FAILED", "SKIPPED"}
START_ROLES = {"owner", "admin", "builder", "operator"}
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class RuntimeNotFoundError(Exception):
    pass


class RuntimePermissionError(Exception):
    pass


class RuntimeConflictError(Exception):
    pass


class RuntimeIdempotencyConflict(Exception):
    pass


class RuntimeCapacityError(Exception):
    pass


class RuntimeInputError(Exception):
    pass


class RuntimeArtifactBudgetError(RuntimeInputError):
    pass


@dataclass(frozen=True)
class PreparedRun:
    inputs: JsonObject = field(repr=False)
    ordered_node_ids: list[str]
    timeout_seconds: int
    max_attempts: int
    artifact_ids: list[UUID] = field(default_factory=list, repr=False)
    step_timeout_seconds: dict[str, int] = field(default_factory=dict)
    max_active_runs: int = 10
    max_artifact_bytes: int = 104_857_600


@dataclass(frozen=True)
class RunRecord:
    id: UUID
    workspace_id: UUID
    workflow_id: UUID | None
    revision: int
    initiator_user_id: UUID
    definition: JsonObject = field(repr=False)
    definition_hash: str
    execution_hash: str
    pinned_dependencies: list[JsonObject] = field(repr=False)
    inputs: JsonObject = field(repr=False)
    artifact_snapshots: list[JsonObject] = field(repr=False)
    state: str
    state_version: int
    max_attempts: int
    outputs: JsonObject | None = field(repr=False)
    error_code: str | None
    created_at: datetime
    expires_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    connector_snapshots: list[JsonObject] = field(default_factory=list, repr=False)
    resumed_from_run_id: UUID | None = None
    binding_run_id: UUID | None = None


@dataclass(frozen=True)
class StepRecord:
    id: UUID
    workspace_id: UUID
    run_id: UUID
    node_id: str
    ordinal: int
    state: str
    attempts: int
    timeout_seconds: int
    wake_version: int
    available_at: datetime
    lease_token: UUID | None = field(repr=False)
    lease_expires_at: datetime | None
    hard_deadline_at: datetime | None
    output: JsonObject | None = field(repr=False)
    error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    error_details: JsonObject | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ResumeCheckpoint:
    source_id: UUID
    binding_run_id: UUID
    next_node_id: str
    retained_steps: dict[str, StepRecord] = field(repr=False)


@dataclass(frozen=True)
class AttemptRecord:
    id: UUID
    step_id: UUID
    attempt_number: int
    worker_id: str
    state: str
    input_digest: str | None
    output: JsonObject | None = field(repr=False)
    error_code: str | None
    started_at: datetime
    heartbeat_at: datetime
    hard_deadline_at: datetime
    finished_at: datetime | None
    error_details: JsonObject | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ActionInputContext:
    workflow_id: UUID
    node_id: str
    definition: JsonObject = field(repr=False)
    inputs: JsonObject = field(repr=False)
    prior_outputs: dict[str, JsonObject] = field(repr=False)
    input_digest: str
    binding_run_id: UUID


@dataclass(frozen=True)
class RunEventRecord:
    sequence: int
    event_type: str
    state: str
    step_id: UUID | None
    node_id: str | None
    error_code: str | None
    created_at: datetime


@dataclass(frozen=True)
class Claim:
    run: RunRecord
    step: StepRecord
    attempt_id: UUID
    lease_token: UUID = field(repr=False)
    prior_outputs: dict[str, JsonObject] = field(repr=False)
    join_results: list[JsonObject] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class OutboxClaim:
    id: UUID
    workspace_id: UUID
    run_id: UUID
    step_id: UUID
    lease_token: UUID = field(repr=False)
    attempts: int


def _run(row: Run) -> RunRecord:
    return RunRecord(
        **{name: copy.deepcopy(getattr(row, name)) for name in RunRecord.__dataclass_fields__}
    )


def _step(row: RunStep) -> StepRecord:
    return StepRecord(
        **{name: copy.deepcopy(getattr(row, name)) for name in StepRecord.__dataclass_fields__}
    )


def _attempt(row: StepAttempt) -> AttemptRecord:
    return AttemptRecord(
        **{name: copy.deepcopy(getattr(row, name)) for name in AttemptRecord.__dataclass_fields__}
    )


def _now(session: Session) -> datetime:
    return session.scalar(select(func.clock_timestamp()))  # type: ignore[return-value]


def _event(session: Session, run: Run, kind: str, step: RunStep | None = None) -> None:
    # All callers hold the parent run lock (acceptance owns its newly inserted row).
    sequence = (
        session.scalar(select(func.max(RunEvent.sequence)).where(RunEvent.run_id == run.id)) or 0
    ) + 1
    session.add(
        RunEvent(
            id=uuid4(),
            workspace_id=run.workspace_id,
            run_id=run.id,
            sequence=sequence,
            event_type=kind,
            state=run.state,
            step_id=step.id if step else None,
            node_id=step.node_id if step else None,
            error_code=step.error_code if step else run.error_code,
        )
    )
    session.flush()


def _wake(session: Session, run: Run, step: RunStep) -> None:
    session.add(
        RuntimeOutbox(
            id=uuid4(),
            workspace_id=run.workspace_id,
            run_id=run.id,
            step_id=step.id,
            wake_version=step.wake_version,
            available_at=step.available_at,
        )
    )


def _clear_lease(step: RunStep) -> None:
    step.lease_token = None
    step.lease_expires_at = None
    step.hard_deadline_at = None


def _role(session: Session, user_id: UUID, workspace_id: UUID, *, start: bool = False) -> str:
    if not workspace_active(session, workspace_id):
        raise RuntimeNotFoundError
    role = session.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.workspace_id == workspace_id,
            Membership.user_id == user_id,
            User.active.is_(True),
        )
    )
    if role is None:
        raise RuntimeNotFoundError
    if start and role not in START_ROLES:
        raise RuntimePermissionError
    return role


def admit_prepared_run(
    session: Session,
    user_id: UUID,
    published: WorkflowRevision | RevisionRecord,
    prepared: PreparedRun,
    idempotency_key: str,
    request_hash: str,
    *,
    run_id: UUID | None = None,
    preview: bool = False,
    unsaved_preview: bool = False,
    checkpoint: ResumeCheckpoint | None = None,
) -> RunRecord:
    """Admit inside the caller's transaction and held workspace admission lock.

    Scheduling uses the same steps, capacity reservation, pins and outbox write.
    A caller recovering an admission rejection must roll back its savepoint.
    """
    workflow_id, revision = published.workflow_id, published.revision
    if (
        not 1 <= prepared.timeout_seconds <= 1800
        or not 1 <= prepared.max_attempts <= 3
        or not 1 <= prepared.max_active_runs <= 10
        or not 1 <= prepared.max_artifact_bytes <= 104_857_600
    ):
        raise ValueError("Use bounded runtime policy")
    ids = prepared.ordered_node_ids
    if (
        not ids
        or len(ids) > 100
        or len(ids) != len(set(ids))
        or set(ids) != {node["id"] for node in published.definition["nodes"]}
    ):
        raise ValueError("A bounded execution order is required")
    from conceptflowai.connectors.repository import capture_bindings

    connector_snapshots = capture_bindings(
        session, user_id, published.workspace_id, published.definition
    )
    session.execute(
        insert(RuntimeWorkspaceCapacity)
        .values(workspace_id=published.workspace_id, active_runs=0)
        .on_conflict_do_nothing(index_elements=[RuntimeWorkspaceCapacity.workspace_id])
    )
    capacity = session.scalar(
        select(RuntimeWorkspaceCapacity)
        .where(RuntimeWorkspaceCapacity.workspace_id == published.workspace_id)
        .with_for_update(of=RuntimeWorkspaceCapacity)
    )
    assert capacity is not None
    if capacity.active_runs >= prepared.max_active_runs:
        raise RuntimeCapacityError
    capacity.active_runs += 1
    _bounded_output(prepared.inputs)
    now = _now(session)
    artifacts = (
        list(
            session.scalars(
                select(Artifact)
                .options(
                    load_only(
                        Artifact.id,
                        Artifact.workspace_id,
                        Artifact.owner_user_id,
                        Artifact.state,
                        Artifact.expires_at,
                        Artifact.object_key,
                        Artifact.object_version_id,
                        Artifact.verified_sha256,
                        Artifact.verified_size_bytes,
                        Artifact.media_type,
                    )
                )
                .where(
                    Artifact.id.in_(set(prepared.artifact_ids)),
                    Artifact.workspace_id == published.workspace_id,
                    Artifact.owner_user_id == user_id,
                    Artifact.state == "READY",
                    Artifact.expires_at > now,
                )
            )
        )
        if prepared.artifact_ids
        else []
    )
    if {artifact.id for artifact in artifacts} != set(prepared.artifact_ids):
        raise RuntimeInputError
    if (
        sum(artifact.verified_size_bytes or 0 for artifact in artifacts)
        > prepared.max_artifact_bytes
    ):
        raise RuntimeArtifactBudgetError
    snapshots = [
        {
            "artifact_id": str(artifact.id),
            "object_key": artifact.object_key,
            "object_version_id": artifact.object_version_id,
            "sha256": artifact.verified_sha256,
            "size_bytes": artifact.verified_size_bytes,
            "media_type": artifact.media_type,
        }
        for artifact in artifacts
    ]
    row = Run(
        id=run_id or uuid4(),
        workspace_id=published.workspace_id,
        workflow_id=None if unsaved_preview else workflow_id,
        revision=0 if preview else revision,
        initiator_user_id=user_id,
        resumed_from_run_id=checkpoint.source_id if checkpoint else None,
        binding_run_id=checkpoint.binding_run_id if checkpoint else None,
        definition=copy.deepcopy(published.definition),
        definition_hash=published.definition_hash,
        execution_hash=published.execution_hash,
        pinned_dependencies=copy.deepcopy(published.pinned_dependencies),
        inputs=copy.deepcopy(prepared.inputs),
        artifact_snapshots=snapshots,
        connector_snapshots=connector_snapshots,
        max_attempts=prepared.max_attempts,
        state="QUEUED",
        state_version=1,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        created_at=now,
        expires_at=now + timedelta(seconds=prepared.timeout_seconds),
    )
    session.add(row)
    session.flush()
    first_node_id = checkpoint.next_node_id if checkpoint else ids[0]
    for ordinal, node_id in enumerate(ids):
        timeout = prepared.step_timeout_seconds.get(node_id, 60)
        if not 1 <= timeout <= 1800:
            raise ValueError("Use bounded node timeout")
        retained = checkpoint.retained_steps.get(node_id) if checkpoint else None
        state = retained.state if retained else "READY" if node_id == first_node_id else "PENDING"
        step = RunStep(
            id=uuid4(),
            workspace_id=row.workspace_id,
            run_id=row.id,
            node_id=node_id,
            ordinal=ordinal,
            state=state,
            timeout_seconds=timeout,
            attempts=0,
            wake_version=1,
            available_at=now,
            output=copy.deepcopy(retained.output) if retained else None,
            started_at=retained.started_at if retained else None,
            finished_at=retained.finished_at if retained else None,
        )
        session.add(step)
        session.flush()
        if state == "READY":
            _wake(session, row, step)
    for artifact in artifacts:
        session.add(
            ArtifactReference(
                id=uuid4(),
                workspace_id=row.workspace_id,
                run_id=row.id,
                artifact_id=artifact.id,
                purpose="input",
                required_until=row.expires_at,
            )
        )
    session.flush()
    # FK checks now hold key-share locks on inputs. Refresh after any
    # janitor that committed between the initial read and pin insertion.
    for artifact in artifacts:
        session.refresh(artifact, attribute_names=["state", "expires_at"])
        if artifact.state != "READY" or artifact.expires_at <= _now(session):
            raise RuntimeInputError
    _event(session, row, "run.accepted")
    if checkpoint is not None:
        _event(session, row, "run.resumed")
    session.flush()
    return _run(row)


def _resume_checkpoint(session: Session, source: Run) -> ResumeCheckpoint:
    if source.error_code == "CONNECTOR_OUTCOME_UNKNOWN":
        raise KernelError("RUN_RESUME_WRITE_REQUIRES_REVIEW")
    if dag_execution(source.definition):
        raise KernelError("RUN_RESUME_CHECKPOINT_UNAVAILABLE")
    steps = {
        step.node_id: step
        for step in session.scalars(select(RunStep).where(RunStep.run_id == source.id))
    }
    nodes = {node["id"]: node for node in source.definition["nodes"]}
    if steps.keys() != nodes.keys():
        raise KernelError("RUN_RESUME_CHECKPOINT_UNAVAILABLE")
    current: str | None = source.definition["entry_node_id"]
    completed = set()
    # The executed route depends on committed decision outputs, not on ordinal order.
    while current is not None and steps[current].state == "SUCCEEDED":
        output = steps[current].output
        if output is None or current in completed:
            raise KernelError("RUN_RESUME_CHECKPOINT_UNAVAILABLE")
        completed.add(current)
        current = next_node(source.definition, current, output)
    if (
        current is None
        or steps[current].state != "FAILED"
        or completed != {key for key, step in steps.items() if step.state == "SUCCEEDED"}
    ):
        raise KernelError("RUN_RESUME_CHECKPOINT_UNAVAILABLE")
    if source.connector_snapshots:
        from conceptflowai.connectors.catalog import get_operation
        from conceptflowai.connectors.models import ConnectorEffect

        node = nodes[current]
        if (
            node["type"] == "connector.operation"
            and get_operation(node["config"]["operation_id"]).effect == "write"
        ):
            raise KernelError("RUN_RESUME_WRITE_REQUIRES_REVIEW")
        for node_id, effect_state in session.execute(
            select(ConnectorEffect.node_id, ConnectorEffect.state).where(
                ConnectorEffect.run_id == source.id, ConnectorEffect.effect_kind == "write"
            )
        ):
            if effect_state != "SUCCEEDED" or node_id not in completed:
                raise KernelError("RUN_RESUME_WRITE_REQUIRES_REVIEW")
    return ResumeCheckpoint(
        source.id,
        source.binding_run_id or source.id,
        current,
        {
            node_id: _step(step)
            for node_id, step in steps.items()
            if step.state in {"SUCCEEDED", "SKIPPED"}
        },
    )


class RunRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self, user_id: UUID) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id=user_id) as session:
            yield session

    @staticmethod
    def _owned(session: Session, user_id: UUID, run_id: UUID, *, lock: bool = False) -> Run:
        statement = (
            select(Run)
            .join(
                Membership,
                and_(Membership.workspace_id == Run.workspace_id, Membership.user_id == user_id),
            )
            .join(User, User.id == Membership.user_id)
            .where(Run.id == run_id, Run.initiator_user_id == user_id, User.active.is_(True))
        )
        if lock:
            statement = statement.with_for_update(of=Run)
        row = session.scalar(statement)
        if row is None:
            raise RuntimeNotFoundError
        return row

    def accept(
        self,
        user_id: UUID,
        workflow_id: UUID,
        revision: int,
        idempotency_key: str,
        request_hash: str,
        prepare: Callable[[Session, RevisionRecord], PreparedRun],
    ) -> RunRecord:
        with self._transaction(user_id) as session:
            published = session.scalar(
                select(WorkflowRevision).where(
                    WorkflowRevision.workflow_id == workflow_id,
                    WorkflowRevision.revision == revision,
                )
            )
            if published is None:
                raise RuntimeNotFoundError
            _role(session, user_id, published.workspace_id, start=True)
            # Transaction-scoped workspace reservation serializes concurrent quota checks.
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace, 0))"),
                {"workspace": str(published.workspace_id)},
            )
            existing = session.scalar(
                select(Run).where(
                    Run.workflow_id == workflow_id,
                    Run.initiator_user_id == user_id,
                    Run.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise RuntimeIdempotencyConflict
                return _run(existing)
            require_active_workflow(session, workflow_id, published.workspace_id)
            prepared = prepare(session, _revision(published))
            return admit_prepared_run(
                session, user_id, published, prepared, idempotency_key, request_hash
            )

    def get(self, user_id: UUID, run_id: UUID) -> RunRecord:
        with self._transaction(user_id) as session:
            return _run(self._owned(session, user_id, run_id))

    def resume(
        self,
        user_id: UUID,
        run_id: UUID,
        expected_version: int,
        key: str,
        request_hash: str,
        prepare: Callable[[RunRecord], tuple[RevisionRecord, PreparedRun]],
    ) -> RunRecord:
        with self._transaction(user_id) as session:
            source = self._owned(session, user_id, run_id)
            if source.workflow_id is None:
                raise RuntimeConflictError
            role = _role(session, user_id, source.workspace_id, start=True)
            if source.revision == 0 and role not in {"owner", "admin", "builder"}:
                raise RuntimePermissionError
            if source.state != "FAILED" or source.state_version != expected_version:
                raise RuntimeConflictError
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace, 0))"),
                {"workspace": str(source.workspace_id)},
            )
            existing = session.scalar(
                select(Run).where(
                    Run.workflow_id == source.workflow_id,
                    Run.initiator_user_id == user_id,
                    Run.idempotency_key == key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash or existing.resumed_from_run_id != run_id:
                    raise RuntimeIdempotencyConflict
                return _run(existing)
            continuation = session.scalar(
                select(Run).where(
                    Run.resumed_from_run_id == run_id, Run.initiator_user_id == user_id
                )
            )
            if continuation is not None:
                return _run(continuation)
            require_active_workflow(session, source.workflow_id, source.workspace_id)
            revision, prepared = prepare(_run(source))
            return admit_prepared_run(
                session,
                user_id,
                revision,
                prepared,
                key,
                request_hash,
                preview=source.revision == 0,
                checkpoint=_resume_checkpoint(session, source),
            )

    def preview(
        self,
        user_id: UUID,
        workflow_id: UUID,
        token: str,
        idempotency_key: str,
        request_hash: str,
        prepare: Callable[[WorkflowDraft], tuple[RevisionRecord, PreparedRun]],
    ) -> RunRecord:
        with self._transaction(user_id) as session:
            workflow = session.scalar(select(Workflow).where(Workflow.id == workflow_id))
            if workflow is None:
                raise RuntimeNotFoundError
            workspace_id = workflow.workspace_id
            if _role(session, user_id, workspace_id) not in {"owner", "admin", "builder"}:
                raise RuntimePermissionError
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace, 0))"),
                {"workspace": str(workspace_id)},
            )
            existing = session.scalar(
                select(Run).where(
                    Run.workflow_id == workflow_id,
                    Run.initiator_user_id == user_id,
                    Run.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.revision != 0 or existing.request_hash != request_hash:
                    raise RuntimeIdempotencyConflict
                return _run(existing)
            require_active_workflow(session, workflow_id, workspace_id)
            draft = session.scalar(
                select(WorkflowDraft)
                .where(WorkflowDraft.workflow_id == workflow_id)
                .with_for_update(read=True)
            )
            if draft is None or draft.draft_edit_token != token:
                raise WorkflowConflictError
            snapshot, prepared = prepare(draft)
            return admit_prepared_run(
                session, user_id, snapshot, prepared, idempotency_key, request_hash, preview=True
            )

    def preview_unsaved(
        self,
        user_id: UUID,
        workspace_id: UUID,
        key: str,
        request_hash: str,
        prepare: Callable[[], tuple[RevisionRecord, PreparedRun]],
    ) -> RunRecord:
        with self._transaction(user_id) as session:
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace, 0))"),
                {"workspace": str(workspace_id)},
            )
            if _role(session, user_id, workspace_id) not in {"owner", "admin", "builder"}:
                raise RuntimePermissionError
            existing = session.scalar(
                select(Run).where(
                    Run.workspace_id == workspace_id,
                    Run.workflow_id.is_(None),
                    Run.initiator_user_id == user_id,
                    Run.idempotency_key == key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise RuntimeIdempotencyConflict
                return _run(existing)
            snapshot, prepared = prepare()
            return admit_prepared_run(
                session,
                user_id,
                snapshot,
                prepared,
                key,
                request_hash,
                preview=True,
                unsaved_preview=True,
            )

    def list_own(
        self, user_id: UUID, workflow_id: UUID, limit: int = 50, before: UUID | None = None
    ) -> list[RunRecord]:
        if not 1 <= limit <= 100:
            raise ValueError("Invalid runtime page size")
        with self._transaction(user_id) as session:
            published = session.scalar(
                select(WorkflowRevision).where(WorkflowRevision.workflow_id == workflow_id).limit(1)
            )
            if published is None:
                # A workflow with no revision can still be an authorized empty list.
                workflow = session.scalar(select(Workflow).where(Workflow.id == workflow_id))
                if workflow is None:
                    raise RuntimeNotFoundError
                _role(session, user_id, workflow.workspace_id)
            else:
                _role(session, user_id, published.workspace_id)
            statement = select(Run).where(
                Run.workflow_id == workflow_id, Run.initiator_user_id == user_id, Run.revision > 0
            )
            if before:
                statement = statement.where(Run.id < before)
            return [
                _run(row) for row in session.scalars(statement.order_by(Run.id.desc()).limit(limit))
            ]

    def steps(self, user_id: UUID, run_id: UUID) -> list[StepRecord]:
        with self._transaction(user_id) as session:
            self._owned(session, user_id, run_id)
            return [
                _step(row)
                for row in session.scalars(
                    select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.ordinal)
                )
            ]

    def get_step(
        self, user_id: UUID, run_id: UUID, step_id: UUID
    ) -> tuple[StepRecord, list[AttemptRecord]]:
        with self._transaction(user_id) as session:
            self._owned(session, user_id, run_id)
            row = self._step_for_run(session, run_id, step_id)
            attempts = [
                _attempt(attempt)
                for attempt in session.scalars(
                    select(StepAttempt)
                    .where(StepAttempt.step_id == step_id)
                    .order_by(StepAttempt.attempt_number)
                )
            ]
            return _step(row), attempts

    @staticmethod
    def _step_for_run(session: Session, run_id: UUID, step_id: UUID) -> RunStep:
        row = session.scalar(select(RunStep).where(RunStep.id == step_id, RunStep.run_id == run_id))
        if row is None:
            raise RuntimeNotFoundError
        return row

    def action_input_context(
        self, user_id: UUID, run_id: UUID, step_id: UUID
    ) -> ActionInputContext | None:
        with self._transaction(user_id) as session:
            run = self._owned(session, user_id, run_id)
            if run.workflow_id is None:
                return None
            step = self._step_for_run(session, run_id, step_id)
            node = next(
                (item for item in run.definition["nodes"] if item["id"] == step.node_id), None
            )
            if node is None or node["type"] != "python.function":
                return None
            digest = session.scalar(
                select(StepAttempt.input_digest).where(
                    StepAttempt.step_id == step_id,
                    StepAttempt.attempt_number == step.attempts,
                )
            )
            if digest is None:
                return None
            prior = {}
            binding = node["inputs"]["value"]
            if binding["source"] == "node":
                producer = binding["node_id"]
                output = session.scalar(
                    select(RunStep.output).where(
                        RunStep.run_id == run_id,
                        RunStep.node_id == producer,
                        RunStep.ordinal < step.ordinal,
                        RunStep.state == "SUCCEEDED",
                    )
                )
                if output is not None:
                    prior[producer] = output
            return ActionInputContext(
                run.workflow_id,
                step.node_id,
                run.definition,
                run.inputs,
                prior,
                digest,
                run.binding_run_id or run.id,
            )

    def events(
        self, user_id: UUID, run_id: UUID, after: int = 0, limit: int = 100
    ) -> list[RunEventRecord]:
        if after < 0 or not 1 <= limit <= 100:
            raise ValueError("Invalid runtime event page")
        with self._transaction(user_id) as session:
            self._owned(session, user_id, run_id)
            return [
                RunEventRecord(
                    **{name: getattr(row, name) for name in RunEventRecord.__dataclass_fields__}
                )
                for row in session.scalars(
                    select(RunEvent)
                    .where(RunEvent.run_id == run_id, RunEvent.sequence > after)
                    .order_by(RunEvent.sequence)
                    .limit(limit)
                )
            ]

    def cancel(self, user_id: UUID, run_id: UUID, expected_state_version: int) -> RunRecord:
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, run_id)
            _role(session, user_id, row.workspace_id, start=True)
            row = self._owned(session, user_id, run_id, lock=True)
            if row.state_version != expected_state_version:
                raise RuntimeConflictError
            if row.state in TERMINAL or row.state == "CANCEL_REQUESTED":
                return _run(row)
            now = _now(session)
            running = session.scalar(
                select(RunStep.id)
                .where(RunStep.run_id == row.id, RunStep.state.in_({"RUNNING", "WAITING_APPROVAL"}))
                .limit(1)
            )
            for step in session.scalars(
                select(RunStep).where(
                    RunStep.run_id == row.id, RunStep.state.in_({"PENDING", "READY", "RETRY_WAIT"})
                )
            ):
                step.state = "CANCELLED"
                step.finished_at = now
            row.state = "CANCEL_REQUESTED" if running else "CANCELLED"
            row.state_version += 1
            if not running:
                row.finished_at = now
                _settle_scheduled_input(session, row, now, "CANCELLED")
                _release_capacity(session, row)
                session.execute(delete(ArtifactReference).where(ArtifactReference.run_id == row.id))
            _event(session, row, "run.cancel_requested" if running else "run.cancelled")
            session.flush()
            return _run(row)


def verify_runtime_worker_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user = 'conceptflowai_runtime_worker' "
                "AND session_user = current_user "
                "AND NOT r.rolsuper AND NOT r.rolbypassrls "
                "AND NOT r.rolcreatedb AND NOT r.rolcreaterole "
                "AND NOT EXISTS (SELECT 1 FROM pg_roles privileged WHERE (privileged.rolsuper "
                "OR privileged.rolbypassrls OR privileged.oid IN (SELECT relowner FROM pg_class "
                "WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r','p'))) "
                "AND pg_has_role(current_user, privileged.oid, 'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError("Workflow execution requires its restricted worker database role")


def _blocked_code(session: Session, run: Run, now: datetime) -> str | None:
    if not workspace_active(session, run.workspace_id, lock=True):
        return "WORKSPACE_DELETING"
    current_role = session.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.workspace_id == run.workspace_id,
            Membership.user_id == run.initiator_user_id,
            User.active.is_(True),
        )
    )
    if current_role not in START_ROLES:
        return "AUTHORIZATION_REVOKED"
    if run.connector_snapshots:
        from conceptflowai.connectors.models import ConnectorConnection, ConnectorEffect

        for snapshot in run.connector_snapshots:
            connection = session.get(ConnectorConnection, UUID(snapshot["connection_id"]))
            if connection is None or connection.state != "ACTIVE" or connection.expires_at <= now:
                return "CONNECTOR_GRANT_UNAVAILABLE"
            if (
                connection.state_version != snapshot["connection_version"]
                or connection.revocation_generation != snapshot["grant_generation"]
                or connection.scope_hash != snapshot["scope_hash"]
                or connection.policy_hash != snapshot["policy_hash"]
            ):
                return "CONNECTOR_SCOPE_CHANGED"
        if session.scalar(
            select(ConnectorEffect.id)
            .where(
                ConnectorEffect.run_id == run.id,
                ConnectorEffect.state.in_({"WAITING_APPROVAL", "APPROVED"}),
                ConnectorEffect.expires_at <= now,
            )
            .limit(1)
        ):
            return "CONNECTOR_APPROVAL_EXPIRED"
    if run.artifact_snapshots:
        found = {
            row.id: row
            for row in session.execute(
                select(
                    Artifact.id,
                    Artifact.object_version_id,
                    Artifact.verified_sha256,
                    Artifact.verified_size_bytes,
                )
                .join(
                    ArtifactReference,
                    and_(
                        ArtifactReference.artifact_id == Artifact.id,
                        ArtifactReference.workspace_id == Artifact.workspace_id,
                    ),
                )
                .where(
                    ArtifactReference.run_id == run.id,
                    ArtifactReference.required_until > now,
                    Artifact.workspace_id == run.workspace_id,
                    Artifact.owner_user_id == run.initiator_user_id,
                    Artifact.state == "READY",
                )
            )
        }
        for snapshot in run.artifact_snapshots:
            artifact = found.get(UUID(snapshot["artifact_id"]))
            if artifact is None or (
                artifact.object_version_id != snapshot["object_version_id"]
                or artifact.verified_sha256 != snapshot["sha256"]
                or artifact.verified_size_bytes != snapshot["size_bytes"]
            ):
                return "INPUT_UNAVAILABLE"
    return None


def _attempt_row(session: Session, step: RunStep) -> StepAttempt:
    row = session.scalar(
        select(StepAttempt).where(
            StepAttempt.step_id == step.id,
            StepAttempt.attempt_number == step.attempts,
            StepAttempt.lease_token == step.lease_token,
        )
    )
    if row is None:
        raise RuntimeConflictError
    return row


def _terminate(
    session: Session,
    run: Run,
    state: str,
    code: str | None,
    now: datetime,
    *,
    invalid_source_node: str | None = None,
) -> None:
    target = "CANCELLED" if state == "CANCELLED" else "FAILED"
    for step in session.scalars(
        select(RunStep).where(
            RunStep.run_id == run.id,
            RunStep.state.in_({"PENDING", "READY", "RETRY_WAIT", "RUNNING", "WAITING_APPROVAL"}),
        )
    ):
        if step.state == "RUNNING":
            attempt = _attempt_row(session, step)
            attempt.state = target
            attempt.error_code = code
            attempt.finished_at = now
        step.state = target
        step.error_code = code
        step.finished_at = now
        _clear_lease(step)
    run.state = state
    run.state_version += 1
    run.error_code = code
    run.finished_at = now
    if run.connector_snapshots:
        from conceptflowai.connectors.repository import retire_connector_effects

        session.flush()
        retire_connector_effects(session, run, state, code, now)
    _settle_scheduled_input(
        session, run, now, code or state, invalid_source_node=invalid_source_node
    )
    _release_capacity(session, run)
    session.execute(delete(ArtifactReference).where(ArtifactReference.run_id == run.id))
    _event(session, run, "run." + state.lower())


def _release_capacity(session: Session, run: Run) -> None:
    capacity = session.scalar(
        select(RuntimeWorkspaceCapacity)
        .where(RuntimeWorkspaceCapacity.workspace_id == run.workspace_id)
        .with_for_update(of=RuntimeWorkspaceCapacity)
    )
    if capacity is None or capacity.active_runs < 1:
        raise RuntimeConflictError
    capacity.active_runs -= 1


def _succeed_run(session: Session, run: Run, now: datetime) -> None:
    run.state = "SUCCEEDED"
    run.state_version += 1
    run.finished_at = now
    _release_capacity(session, run)
    session.execute(delete(ArtifactReference).where(ArtifactReference.run_id == run.id))
    _event(session, run, "run.succeeded")


def _retry_delay(attempts: int) -> timedelta:
    return timedelta(seconds=min(60, 2 ** max(0, attempts - 1)) + random.uniform(0, 1))


def _dependency_state(parent: RunStep, source_type: str, port: str) -> str:
    if (
        parent.state == "SUCCEEDED"
        and source_type in BRANCH_TYPES
        and (parent.output or {}).get("selected_port") != port
    ):
        return "SKIPPED"
    return parent.state


def _attempt_limit(run: Run, node: JsonObject) -> int:
    if dag_execution(run.definition):
        manifest = node_manifests().get((node["type"], node["type_version"]), {})
        # Trigger admission pins the run-wide attempt column to one. The DAG
        # policy permits extra attempts only for replay-safe steps.
        if manifest.get("retry_class") == "safe_compute":
            return int(run.definition["policy"]["max_attempts"])
        return 1
    return run.max_attempts


class RuntimeJobs:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.kernel: ExecutionKernel | None = None

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_runtime_worker_role(self.engine)
        with transaction(self.engine) as session:
            session.execute(text("SET LOCAL app.runtime_execution_profile = 'dag.v1'"))
            yield session

    @staticmethod
    def _locked(session: Session, step_id: UUID) -> tuple[Run, RunStep] | None:
        run_id = session.scalar(select(RunStep.run_id).where(RunStep.id == step_id))
        if run_id is None:
            return None
        run = session.scalar(select(Run).where(Run.id == run_id).with_for_update(of=Run))
        step = session.scalar(
            select(RunStep).where(RunStep.id == step_id).with_for_update(of=RunStep)
        )
        if run is None or step is None:
            return None
        return run, step

    @staticmethod
    def _fenced(
        session: Session, step_id: UUID, token: UUID
    ) -> tuple[Run, RunStep, datetime] | None:
        locked = RuntimeJobs._locked(session, step_id)
        if locked is None:
            return None
        run, step = locked
        now = _now(session)
        if step.state != "RUNNING" or step.lease_token != token or run.state in TERMINAL:
            return None
        if run.state == "CANCEL_REQUESTED":
            _terminate(session, run, "CANCELLED", None, now)
            return None
        if run.expires_at <= now:
            _terminate(session, run, "EXPIRED", "RUN_EXPIRED", now)
            return None
        denied = _blocked_code(session, run, now)
        if denied:
            _terminate(session, run, "FAILED", denied, now)
            return None
        if (
            step.lease_expires_at is None
            or step.lease_expires_at <= now
            or step.hard_deadline_at is None
            or step.hard_deadline_at <= now
        ):
            return None
        return run, step, now

    def claim(self, worker_id: str, lease_seconds: int = 30) -> Claim | None:
        if not 1 <= lease_seconds <= 600 or not worker_id or len(worker_id) > 100:
            raise ValueError("Use bounded worker identity and lease")
        with self._transaction() as session:
            active = aliased(RunStep)
            running_count = (
                select(func.count())
                .where(active.run_id == Run.id, active.state == "RUNNING")
                .correlate(Run)
                .scalar_subquery()
            )
            checked_runs: set[UUID] = set()
            for _ in range(100):
                now = _now(session)
                run = session.scalar(
                    select(Run)
                    .join(RunStep, RunStep.run_id == Run.id)
                    .where(
                        Run.state.in_({"QUEUED", "RUNNING"}),
                        RunStep.state == "READY",
                        RunStep.available_at <= now,
                        running_count < Run.definition["policy"]["max_parallel_steps"].as_integer(),
                        Run.id.not_in(checked_runs),
                    )
                    .order_by(Run.created_at, Run.id)
                    .with_for_update(of=Run, skip_locked=True)
                    .limit(1)
                )
                if run is None:
                    return None
                # The candidate query can observe an older step snapshot while
                # acquiring the run lock. Recheck capacity under that lock.
                active_count = session.scalar(select(running_count).where(Run.id == run.id))
                if (active_count or 0) >= run.definition["policy"]["max_parallel_steps"]:
                    checked_runs.add(run.id)
                    continue
                if run.expires_at <= now:
                    _terminate(session, run, "EXPIRED", "RUN_EXPIRED", now)
                    continue
                denied = _blocked_code(session, run, now)
                if denied:
                    _terminate(session, run, "FAILED", denied, now)
                    continue
                step = session.scalar(
                    select(RunStep)
                    .where(
                        RunStep.run_id == run.id,
                        RunStep.state == "READY",
                        RunStep.available_at <= now,
                    )
                    .order_by(RunStep.ordinal)
                    .with_for_update(of=RunStep)
                    .limit(1)
                )
                assert step is not None
                node = next(n for n in run.definition["nodes"] if n["id"] == step.node_id)
                if node["type"] == "connector.operation":
                    from conceptflowai.connectors.contracts import ConnectorError
                    from conceptflowai.connectors.repository import prepare_connector_step
                    from conceptflowai.runtime.kernel import KernelError

                    try:
                        if self.kernel is None:
                            raise KernelError("CONNECTOR_UNAVAILABLE")
                        if not prepare_connector_step(session, run, step, self.kernel, now):
                            continue
                    except (ConnectorError, KernelError) as error:
                        _terminate(session, run, "FAILED", error.code, now)
                        continue
                if step.attempts >= _attempt_limit(run, node):
                    _terminate(session, run, "FAILED", "WORKER_ATTEMPTS_EXCEEDED", now)
                    continue
                token = uuid4()
                step.state = "RUNNING"
                step.attempts += 1
                step.started_at = now
                step.error_code = None
                step.error_details = None
                step.hard_deadline_at = min(
                    run.expires_at, now + timedelta(seconds=step.timeout_seconds)
                )
                step.lease_token = token
                step.lease_expires_at = min(
                    step.hard_deadline_at, now + timedelta(seconds=lease_seconds)
                )
                attempt = StepAttempt(
                    id=uuid4(),
                    workspace_id=run.workspace_id,
                    run_id=run.id,
                    step_id=step.id,
                    attempt_number=step.attempts,
                    worker_id=worker_id,
                    lease_token=token,
                    state="RUNNING",
                    started_at=now,
                    heartbeat_at=now,
                    hard_deadline_at=step.hard_deadline_at,
                )
                session.add(attempt)
                run.state = "RUNNING"
                run.state_version += 1
                if run.started_at is None:
                    run.started_at = now
                _event(session, run, "step.started", step)
                prior = {
                    row.node_id: copy.deepcopy(row.output)
                    for row in session.scalars(
                        select(RunStep).where(
                            RunStep.run_id == run.id, RunStep.state == "SUCCEEDED"
                        )
                    )
                    if row.output is not None
                }
                session.flush()
                join_results = (
                    self._join_results(session, run, step.node_id)
                    if node["type"] == JOIN_NODE
                    else None
                )
                return Claim(_run(run), _step(step), attempt.id, token, prior, join_results)
            return None

    def mark_started(self, step_id: UUID, lease_token: UUID, input_digest: str) -> bool:
        if re.fullmatch(r"[0-9a-f]{64}", input_digest) is None:
            raise ValueError("Use a SHA-256 input digest")
        with self._transaction() as session:
            fenced = self._fenced(session, step_id, lease_token)
            if fenced is None:
                return False
            _, step, _ = fenced
            attempt = _attempt_row(session, step)
            if attempt.input_digest not in {None, input_digest}:
                return False
            attempt.input_digest = input_digest
            return True

    def heartbeat(self, step_id: UUID, lease_token: UUID, lease_seconds: int = 30) -> bool:
        if not 1 <= lease_seconds <= 600:
            raise ValueError("Use a bounded lease")
        with self._transaction() as session:
            fenced = self._fenced(session, step_id, lease_token)
            if fenced is None:
                return False
            _, step, now = fenced
            assert step.hard_deadline_at is not None
            step.lease_expires_at = min(
                step.hard_deadline_at, now + timedelta(seconds=lease_seconds)
            )
            _attempt_row(session, step).heartbeat_at = now
            return True

    def finish(
        self,
        step_id: UUID,
        lease_token: UUID,
        output: JsonObject,
        *,
        run_outputs: JsonObject | None = None,
        generated_artifact_ids: list[UUID] | None = None,
    ) -> bool:
        _bounded_output(output)
        if run_outputs is not None:
            _bounded_output(run_outputs)
        with self._transaction() as session:
            fenced = self._fenced(session, step_id, lease_token)
            if fenced is None:
                return False
            run, step, now = fenced
            dag = dag_execution(run.definition)
            successor_id = None if dag else next_node(run.definition, step.node_id, output)
            successor = None
            if successor_id is not None:
                successor = session.scalar(
                    select(RunStep).where(RunStep.run_id == run.id, RunStep.node_id == successor_id)
                )
                if successor is None or successor.state != "PENDING":
                    raise RuntimeConflictError
            if not dag and successor is None and run_outputs is None:
                raise ValueError("Final completion requires resolved workflow outputs")
            attempt = _attempt_row(session, step)
            if attempt.input_digest is None:
                return False
            from conceptflowai.artifacts.generated import promote_generated

            if not promote_generated(session, run, step, attempt, output, generated_artifact_ids):
                return False
            attempt.state = "SUCCEEDED"
            attempt.output = copy.deepcopy(output)
            attempt.finished_at = now
            step.state = "SUCCEEDED"
            step.output = copy.deepcopy(output)
            step.finished_at = now
            step.error_code = None
            step.error_details = None
            _clear_lease(step)
            session.flush()
            _consume_scheduled_input(session, run, step, attempt, now)
            run.state_version += 1
            _event(session, run, "step.succeeded", step)
            if dag:
                self._advance_dag(session, run, now)
                return True
            edges = run.definition["edges"]
            bypassed = [
                edge["to"]
                for edge in edges
                if edge["from"] == step.node_id and edge["to"] != successor_id
            ]
            if bypassed:
                branch = next(
                    node for node in run.definition["nodes"] if node["id"] == step.node_id
                )
                merge_id = branch["config"].get("merge_node_id")
                skipped: set[str] = set()
                while bypassed:
                    node_id = bypassed.pop()
                    if node_id != merge_id and node_id not in skipped:
                        skipped.add(node_id)
                        bypassed.extend(edge["to"] for edge in edges if edge["from"] == node_id)
                for other in session.scalars(
                    select(RunStep)
                    .where(RunStep.run_id == run.id, RunStep.node_id.in_(skipped))
                    .order_by(RunStep.ordinal)
                ):
                    if other.state != "PENDING":
                        raise RuntimeConflictError
                    other.state = "SKIPPED"
                    other.finished_at = now
                    _event(session, run, "step.skipped", other)
            if successor is not None:
                successor.state = "READY"
                successor.available_at = now
                _wake(session, run, successor)
                _event(session, run, "step.ready", successor)
            else:
                run.outputs = copy.deepcopy(run_outputs)
                _succeed_run(session, run, now)
            session.flush()
            return True

    def fail(
        self,
        step_id: UUID,
        lease_token: UUID,
        code: str,
        *,
        retryable: bool = False,
        error_details: JsonObject | None = None,
    ) -> bool:
        if error_details is not None and (
            not isinstance(error_details, dict)
            or not set(error_details).issubset({"row", "column"})
            or any(
                type(value) is not int or not 1 <= value <= (10001 if key == "row" else 200)
                for key, value in error_details.items()
            )
        ):
            raise ValueError("Use bounded row/column error locations only")
        if not _CODE.fullmatch(code):
            raise ValueError("Use a safe bounded runtime error code")
        with self._transaction() as session:
            fenced = self._fenced(session, step_id, lease_token)
            if fenced is None:
                return False
            run, step, now = fenced
            node = next(node for node in run.definition["nodes"] if node["id"] == step.node_id)
            step.error_details = copy.deepcopy(error_details)
            _attempt_row(session, step).error_details = copy.deepcopy(error_details)
            if not retryable or step.attempts >= _attempt_limit(run, node):
                invalid_source = (
                    not retryable
                    and code.startswith(("CSV_", "XLSX_"))
                    and code
                    not in {
                        "XLSX_TIMEOUT",
                        "XLSX_RESOURCE_MONITOR_FAILED",
                        "XLSX_PARSER_FAILED",
                        "XLSX_MEMORY_LIMIT_EXCEEDED",
                    }
                )
                if (
                    dag_execution(run.definition)
                    and node["type"] != "connector.operation"
                    and code
                    not in {
                        "INTERNAL_ERROR",
                        "NODE_IMPLEMENTATION_CHANGED",
                        "NODE_IMPLEMENTATION_UNAVAILABLE",
                        "NODE_PROFILE_UNSUPPORTED",
                        "WORKFLOW_NODE_RETIRED",
                        "WORKFLOW_SNAPSHOT_INVALID",
                        "WORKFLOW_SNAPSHOT_MISMATCH",
                    }
                ):
                    self._fail_dag_step(session, run, step, code, now)
                else:
                    _terminate(
                        session,
                        run,
                        "FAILED",
                        code,
                        now,
                        invalid_source_node=step.node_id if invalid_source else None,
                    )
            else:
                self._release_retry(session, run, step, code, now)
            return True

    @staticmethod
    def _release_retry(session: Session, run: Run, step: RunStep, code: str, now: datetime) -> None:
        attempt = _attempt_row(session, step)
        attempt.state = "FAILED"
        attempt.error_code = code
        attempt.finished_at = now
        step.state = "RETRY_WAIT"
        step.error_code = code
        step.available_at = now + _retry_delay(step.attempts)
        _clear_lease(step)
        run.state_version += 1
        _event(session, run, "step.retry_wait", step)

    @staticmethod
    def _join_results(session: Session, run: Run, node_id: str) -> list[JsonObject]:
        edges = [edge for edge in run.definition["edges"] if edge["to"] == node_id]
        nodes = {node["id"]: node for node in run.definition["nodes"]}
        rows = {
            step.node_id: step
            for step in session.scalars(
                select(RunStep).where(
                    RunStep.run_id == run.id, RunStep.node_id.in_([edge["from"] for edge in edges])
                )
            )
        }
        results = []
        for edge in edges:
            parent_id = edge["from"]
            parent = rows[parent_id]
            state = _dependency_state(parent, nodes[parent_id]["type"], edge["port"])
            result = {"node_id": parent_id, "state": state}
            if state == "SUCCEEDED" and parent.output is not None:
                result["output_json"] = canonical_json(parent.output).decode()
            if parent.error_code is not None:
                result["error_code"] = parent.error_code
            results.append(result)
        return results

    def _fail_dag_step(
        self, session: Session, run: Run, step: RunStep, code: str, now: datetime
    ) -> None:
        attempt = _attempt_row(session, step)
        attempt.state = step.state = "FAILED"
        attempt.error_code = step.error_code = code
        attempt.finished_at = step.finished_at = now
        _clear_lease(step)
        run.state_version += 1
        _event(session, run, "step.failed", step)
        self._advance_dag(session, run, now)

    def _advance_dag(self, session: Session, run: Run, now: datetime) -> None:
        """Settle and release dependencies in topological order under the run lock."""
        steps = {
            step.node_id: step
            for step in session.scalars(
                select(RunStep).where(RunStep.run_id == run.id).order_by(RunStep.ordinal)
            )
        }
        nodes = {node["id"]: node for node in run.definition["nodes"]}
        incoming: dict[str, list[JsonObject]] = {node_id: [] for node_id in steps}
        for edge in run.definition["edges"]:
            incoming[edge["to"]].append(edge)
        for node_id, step in steps.items():
            if step.state != "PENDING":
                continue
            edges = incoming[node_id]
            parents = [steps[edge["from"]] for edge in edges]
            if not all(parent.state in SETTLED_DAG_STEPS for parent in parents):
                continue
            successful = 0
            failed = False
            for parent, edge in zip(parents, edges, strict=True):
                state = _dependency_state(parent, nodes[parent.node_id]["type"], edge["port"])
                if state == "SUCCEEDED":
                    successful += 1
                elif state == "FAILED" or parent.error_code == "UPSTREAM_FAILED":
                    failed = True
            node = nodes[node_id]
            if node["type"] == JOIN_NODE and node["config"]["trigger_rule"] == "all_terminal":
                ready = bool(successful or failed)
            elif node["type"] == MERGE_NODE:
                ready = successful == 1
            else:
                ready = successful == len(parents)
            if ready:
                step.state = "READY"
                step.available_at = now
                _wake(session, run, step)
                _event(session, run, "step.ready", step)
            else:
                step.state = "SKIPPED"
                step.finished_at = now
                step.error_code = "UPSTREAM_FAILED" if failed else None
                _event(session, run, "step.skipped", step)
        if any(step.state not in SETTLED_DAG_STEPS for step in steps.values()):
            return
        failed_step = next((step for step in steps.values() if step.state == "FAILED"), None)
        try:
            kernel = self.kernel or ExecutionKernel()
            outputs = {
                step.node_id: step.output
                for step in steps.values()
                if step.state == "SUCCEEDED" and step.output is not None
            }
            resolved_outputs = kernel.resolve_outputs(
                run.definition, run.inputs, outputs, run.binding_run_id or run.id
            )
            _bounded_output(resolved_outputs)
            run.outputs = resolved_outputs
        except (KernelError, ValueError) as error:
            code = error.code if isinstance(error, KernelError) else "WORKFLOW_OUTPUT_INVALID"
            _terminate(session, run, "FAILED", failed_step.error_code if failed_step else code, now)
            return
        if failed_step is not None:
            _terminate(session, run, "FAILED", failed_step.error_code, now)
        else:
            _succeed_run(session, run, now)

    def reconcile(self, limit: int = 100) -> int:
        if not 1 <= limit <= 1000:
            raise ValueError("Use a bounded reconciliation batch")
        with self._transaction() as session:
            now = _now(session)
            candidates = list(
                session.scalars(
                    select(Run)
                    .where(Run.state.in_(ACTIVE))
                    .order_by(Run.last_reconciled_at.asc().nulls_first(), Run.created_at, Run.id)
                    .with_for_update(of=Run, skip_locked=True)
                    .limit(limit)
                )
            )
            changed = 0
            for run in candidates:
                run.last_reconciled_at = now
                if run.expires_at <= now:
                    _terminate(session, run, "EXPIRED", "RUN_EXPIRED", now)
                    changed += 1
                    continue
                denied = _blocked_code(session, run, now)
                if denied:
                    _terminate(session, run, "FAILED", denied, now)
                    changed += 1
                    continue
                active_steps = list(
                    session.scalars(
                        select(RunStep)
                        .where(RunStep.run_id == run.id, RunStep.state == "RUNNING")
                        .order_by(RunStep.ordinal)
                    )
                )
                expired_steps = [
                    step
                    for step in active_steps
                    if step.lease_expires_at is None or step.lease_expires_at <= now
                ]
                if run.state == "CANCEL_REQUESTED":
                    if len(expired_steps) == len(active_steps):
                        _terminate(session, run, "CANCELLED", None, now)
                        changed += 1
                    continue
                dag = dag_execution(run.definition)
                nodes = {node["id"]: node for node in run.definition["nodes"]}
                for active_step in expired_steps:
                    node = nodes[active_step.node_id]
                    if active_step.attempts >= _attempt_limit(run, node):
                        if dag and node["type"] != "connector.operation":
                            self._fail_dag_step(
                                session, run, active_step, "WORKER_ATTEMPTS_EXCEEDED", now
                            )
                        else:
                            _terminate(session, run, "FAILED", "WORKER_ATTEMPTS_EXCEEDED", now)
                    else:
                        self._release_retry(session, run, active_step, "WORKER_LEASE_EXPIRED", now)
                    changed += 1
                    if run.state in TERMINAL:
                        break
                if run.state in TERMINAL or (active_steps and not dag):
                    continue
                ready_steps = session.scalars(
                    select(RunStep)
                    .where(
                        RunStep.run_id == run.id,
                        RunStep.state.in_({"READY", "RETRY_WAIT"}),
                        RunStep.available_at <= now,
                    )
                    .order_by(RunStep.ordinal)
                    .limit(100 if dag else 1)
                )
                for ready in ready_steps:
                    pending = session.scalar(
                        select(RuntimeOutbox.id)
                        .where(
                            RuntimeOutbox.step_id == ready.id, RuntimeOutbox.delivered_at.is_(None)
                        )
                        .limit(1)
                    )
                    if ready.state == "RETRY_WAIT" or pending is None:
                        ready.state = "READY"
                        ready.wake_version += 1
                        ready.error_code = None
                        ready.error_details = None
                        _wake(session, run, ready)
                        run.state_version += 1
                        _event(session, run, "step.ready", ready)
                        changed += 1
            return changed

    def claim_outbox(self, lease_seconds: int = 30) -> OutboxClaim | None:
        if not 1 <= lease_seconds <= 600:
            raise ValueError("Use a bounded outbox lease")
        with self._transaction() as session:
            now = _now(session)
            row = session.scalar(
                select(RuntimeOutbox)
                .join(Run, Run.id == RuntimeOutbox.run_id)
                .where(
                    RuntimeOutbox.delivered_at.is_(None),
                    RuntimeOutbox.available_at <= now,
                    or_(RuntimeOutbox.lease_token.is_(None), RuntimeOutbox.lease_expires_at <= now),
                    Run.state.in_({"QUEUED", "RUNNING"}),
                    Run.expires_at > now,
                    select(Workspace.id)
                    .where(Workspace.id == Run.workspace_id, Workspace.lifecycle_state == "ACTIVE")
                    .exists(),
                )
                .order_by(RuntimeOutbox.created_at, RuntimeOutbox.id)
                .with_for_update(of=RuntimeOutbox, skip_locked=True)
                .limit(1)
            )
            if row is None:
                return None
            row.lease_token = uuid4()
            row.lease_expires_at = now + timedelta(seconds=lease_seconds)
            row.attempts += 1
            session.flush()
            return OutboxClaim(
                row.id, row.workspace_id, row.run_id, row.step_id, row.lease_token, row.attempts
            )

    def complete_outbox(self, outbox_id: UUID, lease_token: UUID) -> bool:
        with self._transaction() as session:
            result = session.execute(
                update(RuntimeOutbox)
                .where(
                    RuntimeOutbox.id == outbox_id,
                    RuntimeOutbox.lease_token == lease_token,
                    RuntimeOutbox.lease_expires_at > func.clock_timestamp(),
                    RuntimeOutbox.delivered_at.is_(None),
                )
                .values(
                    delivered_at=func.clock_timestamp(), lease_token=None, lease_expires_at=None
                )
                .returning(RuntimeOutbox.id)
            )
            return result.scalar_one_or_none() is not None

    def retry_outbox(self, outbox_id: UUID, lease_token: UUID) -> bool:
        with self._transaction() as session:
            row = session.scalar(
                select(RuntimeOutbox)
                .where(
                    RuntimeOutbox.id == outbox_id,
                    RuntimeOutbox.lease_token == lease_token,
                    RuntimeOutbox.lease_expires_at > func.clock_timestamp(),
                    RuntimeOutbox.delivered_at.is_(None),
                )
                .with_for_update(of=RuntimeOutbox)
            )
            if row is None:
                return False
            row.available_at = _now(session) + _retry_delay(min(row.attempts, 6))
            row.lease_token = None
            row.lease_expires_at = None
            return True


def _bounded_output(value: JsonObject) -> None:
    from conceptflowai.workflows.documents import _bounded, _storage_json_size

    try:
        _bounded(value)
        if not isinstance(value, dict) or _storage_json_size(value) > 262144:
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Use finite bounded runtime JSON objects") from None


def _consume_scheduled_input(
    session: Session, run: Run, step: RunStep, attempt: StepAttempt, now: datetime
) -> None:
    from conceptflowai.scheduling.models import InputItem, RunInputAssignment

    assignment = session.scalar(
        select(RunInputAssignment)
        .where(
            RunInputAssignment.run_id == run.id,
            RunInputAssignment.released_at.is_(None),
        )
        .with_for_update(of=RunInputAssignment)
    )
    if assignment is None or assignment.source_node_id != step.node_id:
        return
    if assignment.consumed_at is not None:
        raise RuntimeConflictError
    table_id = (step.output or {}).get("table_artifact")
    try:
        table_uuid = UUID(table_id)
    except (ValueError, TypeError, AttributeError):
        raise RuntimeInputError from None
    table = session.scalar(
        select(Artifact).where(
            Artifact.id == table_uuid,
            Artifact.generated_run_id == run.id,
            Artifact.generated_step_id == step.id,
            Artifact.generated_attempt_id == attempt.id,
            Artifact.profile == "table-json-v1",
            Artifact.state == "READY",
        )
    )
    item = session.scalar(
        select(InputItem).where(InputItem.id == assignment.item_id).with_for_update(of=InputItem)
    )
    if table is None or item is None or item.state != "RESERVED" or item.reserved_run_id != run.id:
        raise RuntimeInputError
    assignment.consumed_at = now
    assignment.consumption_receipt = {
        "attempt_id": str(attempt.id),
        "source_node_id": step.node_id,
        "input_pointer": assignment.input_pointer,
        "source": copy.deepcopy(assignment.source_snapshot),
        "table_artifact_id": str(table.id),
        "table_version_id": table.object_version_id,
        "table_sha256": table.verified_sha256,
        "consumed_at": now.isoformat(),
    }
    item.state, item.consumed_at, item.updated_at = "CONSUMED", now, now
    item.state_version += 1
    session.flush()


def _settle_scheduled_input(
    session: Session, run: Run, now: datetime, code: str, *, invalid_source_node: str | None = None
) -> None:
    from conceptflowai.scheduling.models import InputItem, RunInputAssignment

    assignment = session.scalar(
        select(RunInputAssignment)
        .where(
            RunInputAssignment.run_id == run.id,
            RunInputAssignment.released_at.is_(None),
        )
        .with_for_update(of=RunInputAssignment)
    )
    if assignment is None or assignment.consumed_at is not None:
        return
    item = session.scalar(
        select(InputItem).where(InputItem.id == assignment.item_id).with_for_update(of=InputItem)
    )
    if item is None or item.state != "RESERVED":
        return
    invalid = invalid_source_node == assignment.source_node_id
    item.state = "QUARANTINED" if invalid else "NEEDS_ATTENTION"
    item.error_code, item.updated_at = code, now
    item.state_version += 1
    session.flush()
