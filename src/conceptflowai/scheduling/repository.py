"""Actor-private fresh inputs and atomic recurring run admission."""

import copy
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, select, text, tuple_
from sqlalchemy.orm import Session

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, UPLOAD_PROFILES, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.worksheet_preview import worksheet_preview
from conceptflowai.db import RuntimeRoleError, transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.models import Run, RunStep
from conceptflowai.runtime.repository import (
    TERMINAL,
    RuntimeCapacityError,
    RuntimeInputError,
    admit_prepared_run,
)
from conceptflowai.runtime.service import RunAdmissionLimits, prepare_run
from conceptflowai.scheduling.models import (
    InputCollection,
    InputItem,
    RunInputAssignment,
    ScheduleBinding,
    ScheduleOccurrence,
)
from conceptflowai.scheduling.recurrence import (
    Recurrence,
    RecurrenceError,
    due_decision,
    next_occurrences,
)
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.lifecycle import WorkflowArchivedError, require_active_workflow
from conceptflowai.workflows.models import WorkflowRevision
from conceptflowai.workflows.repository import _revision
from conceptflowai.workflows.service import command_hash


class SchedulingNotFoundError(Exception):
    pass


class SchedulingPermissionError(Exception):
    pass


class SchedulingConflictError(Exception):
    pass


class SchedulingIdempotencyConflict(Exception):
    pass


class SchedulingInputError(Exception):
    def __init__(self, code: str = "SCHEDULE_INPUT_INVALID") -> None:
        self.code = code
        super().__init__(code)


class SchedulingCapacityError(Exception):
    pass


@dataclass(frozen=True)
class SchedulingLimits:
    max_bindings_per_workspace: int = 20
    max_items_per_collection: int = 1000
    misfire_grace_seconds: int = 900


@dataclass(frozen=True)
class CollectionSpec:
    name: str = field(repr=False)
    source_format: Literal["csv", "xlsx"] = "csv"
    required_columns: tuple[str, ...] = field(default=(), repr=False)
    sheet_name: str | None = field(default=None, repr=False)
    header_row: int = 1
    max_size_bytes: int = 26_214_400


@dataclass(frozen=True)
class CollectionRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str = field(repr=False)
    source_format: str
    required_columns: list[str] = field(repr=False)
    sheet_name: str | None = field(repr=False)
    header_row: int
    max_size_bytes: int
    policy_version: int
    policy_hash: str
    state: str
    state_version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class InputItemRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    collection_id: UUID
    artifact_id: UUID
    artifact_version_id: str = field(repr=False)
    artifact_sha256: str
    artifact_size_bytes: int
    media_type: str
    columns: list[str] = field(repr=False)
    row_count: int
    state: str
    state_version: int
    reserved_run_id: UUID | None
    error_code: str | None
    consumed_at: datetime | None
    finalized_at: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class BindingSpec:
    workflow_id: UUID
    revision: int
    execution_hash: str
    collection_id: UUID
    collection_policy_version: int
    recurrence: dict[str, Any]
    misfire_grace_seconds: int = 900
    run_timeout_seconds: int = 1800
    max_active_runs: int = 10
    max_artifact_bytes: int = 104_857_600


@dataclass(frozen=True)
class BindingRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    collection_id: UUID
    collection_policy_version: int
    collection_policy_hash: str
    misfire_grace_seconds: int
    run_timeout_seconds: int
    max_active_runs: int
    max_artifact_bytes: int
    source_node_id: str
    input_pointer: str
    recurrence: dict[str, Any]
    scope_hash: str
    state: str
    state_version: int
    next_due_at: datetime | None
    authorized_at: datetime | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime

    @property
    def source_input_name(self) -> str:
        return self.input_pointer[1:].replace("~1", "/").replace("~0", "~")


@dataclass(frozen=True)
class OccurrenceRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    binding_id: UUID
    binding_version: int
    scheduled_for: datetime
    state: str
    skipped_count: int
    error_code: str | None
    run_id: UUID | None
    item_id: UUID | None
    snapshot: dict[str, Any] = field(repr=False)
    created_at: datetime


def _record[RecordT](kind: type[RecordT], row: Any) -> RecordT:
    return kind(
        **{name: copy.deepcopy(getattr(row, name)) for name in vars(kind)["__dataclass_fields__"]}
    )


class SchedulingRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self, user_id: UUID) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id=user_id) as session:
            yield session

    def create_collection(
        self,
        user_id: UUID,
        workspace_id: UUID,
        spec: CollectionSpec,
        key: str,
        request_hash: str,
        limits: SchedulingLimits = SchedulingLimits(),
    ) -> CollectionRecord:
        _validate_collection(spec)
        with self._transaction(user_id) as session:
            _builder(session, user_id, workspace_id)
            _lock_workspace(session, workspace_id)
            existing = session.scalar(
                select(InputCollection).where(
                    InputCollection.workspace_id == workspace_id,
                    InputCollection.owner_user_id == user_id,
                    InputCollection.idempotency_key == key,
                )
            )
            if existing is not None:
                _same_command(existing, request_hash)
                return _record(CollectionRecord, existing)
            if (
                session.scalar(
                    select(func.count())
                    .select_from(InputCollection)
                    .where(
                        InputCollection.workspace_id == workspace_id,
                        InputCollection.owner_user_id == user_id,
                    )
                )
                or 0
            ) >= 100:
                raise SchedulingCapacityError
            policy = _policy(spec)
            row = InputCollection(
                id=uuid4(),
                workspace_id=workspace_id,
                owner_user_id=user_id,
                **policy,
                policy_version=1,
                policy_hash=command_hash(policy),
                state="ACTIVE",
                state_version=1,
                idempotency_key=key,
                request_hash=request_hash,
            )
            session.add(row)
            session.flush()
            return _record(CollectionRecord, row)

    def get_collection(self, user_id: UUID, collection_id: UUID) -> CollectionRecord:
        with self._transaction(user_id) as session:
            return _record(
                CollectionRecord, _owned(session, InputCollection, user_id, collection_id)
            )

    def list_collections(
        self, user_id: UUID, workspace_id: UUID, limit: int = 50
    ) -> list[CollectionRecord]:
        _page(limit)
        with self._transaction(user_id) as session:
            _builder(session, user_id, workspace_id, edit=False)
            return [
                _record(CollectionRecord, row)
                for row in session.scalars(
                    select(InputCollection)
                    .where(
                        InputCollection.workspace_id == workspace_id,
                        InputCollection.owner_user_id == user_id,
                    )
                    .order_by(InputCollection.created_at.desc(), InputCollection.id.desc())
                    .limit(limit)
                )
            ]

    def pause_collection(
        self, user_id: UUID, collection_id: UUID, version: int
    ) -> CollectionRecord:
        with self._transaction(user_id) as session:
            row = _owned_locked(session, InputCollection, user_id, collection_id)
            _builder(session, user_id, row.workspace_id)
            _version(row, version)
            if row.state != "PAUSED":
                row.state, row.state_version, row.updated_at = (
                    "PAUSED",
                    row.state_version + 1,
                    _now(session),
                )
                for binding in session.scalars(
                    select(ScheduleBinding)
                    .where(
                        ScheduleBinding.collection_id == row.id,
                        ScheduleBinding.state == "ACTIVE",
                    )
                    .with_for_update(of=ScheduleBinding)
                ):
                    binding.state, binding.error_code = "NEEDS_ATTENTION", "COLLECTION_PAUSED"
                    binding.state_version += 1
                    binding.updated_at = row.updated_at
            session.flush()
            return _record(CollectionRecord, row)

    def resume_collection(
        self, user_id: UUID, collection_id: UUID, version: int
    ) -> CollectionRecord:
        with self._transaction(user_id) as session:
            row = _owned_locked(session, InputCollection, user_id, collection_id)
            _builder(session, user_id, row.workspace_id)
            _version(row, version)
            if row.state != "ACTIVE":
                row.state, row.state_version, row.updated_at = (
                    "ACTIVE",
                    row.state_version + 1,
                    _now(session),
                )
            session.flush()
            return _record(CollectionRecord, row)

    def attach_item(
        self,
        user_id: UUID,
        collection_id: UUID,
        artifact_id: UUID,
        key: str,
        request_hash: str,
        limits: SchedulingLimits = SchedulingLimits(),
    ) -> InputItemRecord:
        _limits(limits)
        with self._transaction(user_id) as session:
            collection = _owned_locked(session, InputCollection, user_id, collection_id)
            _builder(session, user_id, collection.workspace_id)
            existing = session.scalar(
                select(InputItem).where(
                    InputItem.collection_id == collection_id,
                    InputItem.idempotency_key == key,
                )
            )
            if existing is not None:
                _same_command(existing, request_hash)
                return _record(InputItemRecord, existing)
            if collection.state != "ACTIVE":
                raise SchedulingConflictError
            if (
                session.scalar(
                    select(func.count())
                    .select_from(InputItem)
                    .where(
                        InputItem.collection_id == collection_id,
                        InputItem.state != "CONSUMED",
                    )
                )
                or 0
            ) >= limits.max_items_per_collection:
                raise SchedulingCapacityError
            if (
                session.scalar(
                    select(InputItem.id).where(
                        InputItem.collection_id == collection_id,
                        InputItem.artifact_id == artifact_id,
                    )
                )
                is not None
            ):
                raise SchedulingConflictError
            now = _now(session)
            artifact = session.scalar(
                select(Artifact).where(
                    Artifact.id == artifact_id,
                    Artifact.owner_user_id == user_id,
                    Artifact.workspace_id == collection.workspace_id,
                )
            )
            columns, row_count = _artifact_policy(artifact, collection, now)
            assert artifact is not None
            row = InputItem(
                id=uuid4(),
                workspace_id=collection.workspace_id,
                owner_user_id=user_id,
                collection_id=collection_id,
                artifact_ref_id=artifact.id,
                artifact_id=artifact.id,
                artifact_version_id=artifact.object_version_id,
                artifact_sha256=artifact.verified_sha256,
                artifact_size_bytes=artifact.verified_size_bytes,
                media_type=artifact.media_type,
                columns=columns,
                row_count=row_count,
                state="AVAILABLE",
                state_version=1,
                idempotency_key=key,
                request_hash=request_hash,
                finalized_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            # READY artifacts are immutable to the app; a locking SELECT would
            # invoke its upload-only UPDATE policy and hide these readable rows.
            # The inserted FK holds a key-share lock against physical deletion.
            session.refresh(artifact)
            current_columns, current_rows = _artifact_policy(artifact, collection, _now(session))
            if not _receipt_matches(artifact, row) or (current_columns, current_rows) != (
                columns,
                row_count,
            ):
                raise SchedulingInputError("INPUT_RECEIPT_CHANGED")
            return _record(InputItemRecord, row)

    def list_items(
        self,
        user_id: UUID,
        collection_id: UUID,
        limit: int = 50,
        *,
        after: UUID | None = None,
        artifact_sha256: str | None = None,
    ) -> list[InputItemRecord]:
        _page(limit)
        if artifact_sha256 is not None and (
            not isinstance(artifact_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", artifact_sha256) is None
        ):
            raise SchedulingInputError("INPUT_DIGEST_INVALID")
        with self._transaction(user_id) as session:
            _owned(session, InputCollection, user_id, collection_id)
            statement = select(InputItem).where(
                InputItem.collection_id == collection_id,
                InputItem.owner_user_id == user_id,
            )
            if artifact_sha256 is not None:
                statement = statement.where(InputItem.artifact_sha256 == artifact_sha256)
            if after is not None:
                anchor = _owned(session, InputItem, user_id, after)
                if anchor.collection_id != collection_id:
                    raise SchedulingNotFoundError
                statement = statement.where(
                    tuple_(InputItem.finalized_at, InputItem.id)
                    > tuple_(anchor.finalized_at, anchor.id)
                )
            return [
                _record(InputItemRecord, row)
                for row in session.scalars(
                    statement.order_by(InputItem.finalized_at, InputItem.id).limit(limit)
                )
            ]

    def release_item(self, user_id: UUID, item_id: UUID, version: int) -> InputItemRecord:
        with self._transaction(user_id) as session:
            item = _owned(session, InputItem, user_id, item_id)
            _builder(session, user_id, item.workspace_id)
            _lock_workspace(session, item.workspace_id)
            if item.reserved_run_id is None:
                raise SchedulingConflictError
            # Runtime completion locks run before assignment/item; use the same order.
            run = session.scalar(
                select(Run).where(Run.id == item.reserved_run_id).with_for_update(of=Run)
            )
            if run is None or run.state not in TERMINAL:
                raise SchedulingConflictError
            assignment = session.scalar(
                select(RunInputAssignment)
                .where(
                    RunInputAssignment.item_id == item.id,
                    RunInputAssignment.released_at.is_(None),
                )
                .with_for_update(of=RunInputAssignment)
            )
            item = _owned(session, InputItem, user_id, item_id, lock=True)
            _version(item, version)
            if (
                assignment is None
                or assignment.consumed_at is not None
                or item.state != "NEEDS_ATTENTION"
            ):
                raise SchedulingConflictError
            succeeded = session.scalar(
                select(RunStep.id).where(
                    RunStep.run_id == run.id,
                    RunStep.node_id == assignment.source_node_id,
                    RunStep.state == "SUCCEEDED",
                )
            )
            if succeeded is not None:
                raise SchedulingConflictError
            collection = _owned(session, InputCollection, user_id, item.collection_id)
            artifact = session.get(Artifact, item.artifact_ref_id) if item.artifact_ref_id else None
            _artifact_policy(artifact, collection, _now(session))
            if not _receipt_matches(artifact, item):
                raise SchedulingInputError("INPUT_RECEIPT_CHANGED")
            assignment.released_at, assignment.released_by = _now(session), user_id
            session.flush([assignment])
            item.state, item.reserved_run_id, item.error_code = "AVAILABLE", None, None
            item.state_version += 1
            item.updated_at = assignment.released_at
            session.flush()
            return _record(InputItemRecord, item)

    def create_binding(
        self,
        user_id: UUID,
        workspace_id: UUID,
        spec: BindingSpec,
        key: str,
        request_hash: str,
        limits: SchedulingLimits = SchedulingLimits(),
    ) -> BindingRecord:
        _limits(limits)
        rule = _rule(spec.recurrence)
        with self._transaction(user_id) as session:
            _builder(session, user_id, workspace_id)
            _lock_workspace(session, workspace_id)
            existing = session.scalar(
                select(ScheduleBinding).where(
                    ScheduleBinding.workspace_id == workspace_id,
                    ScheduleBinding.owner_user_id == user_id,
                    ScheduleBinding.idempotency_key == key,
                )
            )
            if existing is not None:
                _same_command(existing, request_hash)
                return _record(BindingRecord, existing)
            if (
                session.scalar(
                    text("SELECT scheduling_binding_count(:workspace)"), {"workspace": workspace_id}
                )
                >= limits.max_bindings_per_workspace
            ):
                raise SchedulingCapacityError
            collection = _owned(session, InputCollection, user_id, spec.collection_id, lock=True)
            revision = session.scalar(
                select(WorkflowRevision).where(
                    WorkflowRevision.workspace_id == workspace_id,
                    WorkflowRevision.workflow_id == spec.workflow_id,
                    WorkflowRevision.revision == spec.revision,
                )
            )
            if collection.workspace_id != workspace_id or revision is None:
                raise SchedulingNotFoundError
            require_active_workflow(session, spec.workflow_id, workspace_id)
            if (
                collection.policy_version != spec.collection_policy_version
                or revision.execution_hash != spec.execution_hash
                or collection.state != "ACTIVE"
            ):
                raise SchedulingConflictError
            _admission_bounds(
                spec.run_timeout_seconds, spec.max_active_runs, spec.max_artifact_bytes
            )
            if (
                type(spec.misfire_grace_seconds) is not int
                or not 0 <= spec.misfire_grace_seconds <= 900
            ):
                raise SchedulingInputError("SCHEDULE_POLICY_INVALID")
            source, pointer = _source(revision.definition, collection)
            row = ScheduleBinding(
                id=uuid4(),
                workspace_id=workspace_id,
                owner_user_id=user_id,
                workflow_id=spec.workflow_id,
                revision=spec.revision,
                execution_hash=spec.execution_hash,
                collection_id=collection.id,
                collection_policy_version=collection.policy_version,
                collection_policy_hash=collection.policy_hash,
                source_node_id=source,
                input_pointer=pointer,
                misfire_grace_seconds=spec.misfire_grace_seconds,
                run_timeout_seconds=spec.run_timeout_seconds,
                max_active_runs=spec.max_active_runs,
                max_artifact_bytes=spec.max_artifact_bytes,
                recurrence=rule.model_dump(mode="json"),
                scope_hash="0" * 64,
                state="DRAFT",
                state_version=1,
                idempotency_key=key,
                request_hash=request_hash,
            )
            row.scope_hash = command_hash(_scope(row))
            session.add(row)
            session.flush()
            return _record(BindingRecord, row)

    def get_binding(self, user_id: UUID, binding_id: UUID) -> BindingRecord:
        with self._transaction(user_id) as session:
            return _record(BindingRecord, _owned(session, ScheduleBinding, user_id, binding_id))

    def list_bindings(
        self,
        user_id: UUID,
        workspace_id: UUID,
        limit: int = 50,
        *,
        workflow_id: UUID | None = None,
    ) -> list[BindingRecord]:
        _page(limit)
        with self._transaction(user_id) as session:
            _builder(session, user_id, workspace_id, edit=False)
            statement = select(ScheduleBinding).where(
                ScheduleBinding.workspace_id == workspace_id,
                ScheduleBinding.owner_user_id == user_id,
            )
            if workflow_id is not None:
                statement = statement.where(ScheduleBinding.workflow_id == workflow_id)
            return [
                _record(BindingRecord, row)
                for row in session.scalars(
                    statement.order_by(
                        ScheduleBinding.created_at.desc(), ScheduleBinding.id.desc()
                    ).limit(limit)
                )
            ]

    def activate_binding(
        self, user_id: UUID, binding_id: UUID, version: int, scope_hash: str
    ) -> BindingRecord:
        with self._transaction(user_id) as session:
            row = _owned_locked(session, ScheduleBinding, user_id, binding_id)
            _builder(session, user_id, row.workspace_id)
            _version(row, version)
            if row.state == "ACTIVE":
                raise SchedulingConflictError
            if row.scope_hash != scope_hash or command_hash(_scope(row)) != scope_hash:
                raise SchedulingConflictError
            _binding_authorized(session, row)
            now = _now(session)
            row.state, row.error_code = "ACTIVE", None
            row.authorized_at, row.updated_at = now, now
            row.next_due_at = next_occurrences(_rule(row.recurrence), now, 1)[0]
            row.state_version += 1
            session.flush()
            return _record(BindingRecord, row)

    def pause_binding(self, user_id: UUID, binding_id: UUID, version: int) -> BindingRecord:
        with self._transaction(user_id) as session:
            row = _owned_locked(session, ScheduleBinding, user_id, binding_id)
            _builder(session, user_id, row.workspace_id)
            _version(row, version)
            if row.state != "PAUSED":
                row.state, row.state_version, row.updated_at = (
                    "PAUSED",
                    row.state_version + 1,
                    _now(session),
                )
            session.flush()
            return _record(BindingRecord, row)

    def list_occurrences(
        self,
        user_id: UUID,
        binding_id: UUID,
        limit: int = 50,
        *,
        before: UUID | None = None,
    ) -> list[OccurrenceRecord]:
        _page(limit)
        with self._transaction(user_id) as session:
            _owned(session, ScheduleBinding, user_id, binding_id)
            statement = select(ScheduleOccurrence).where(
                ScheduleOccurrence.binding_id == binding_id
            )
            if before is not None:
                anchor = _owned(session, ScheduleOccurrence, user_id, before)
                if anchor.binding_id != binding_id:
                    raise SchedulingNotFoundError
                statement = statement.where(
                    tuple_(ScheduleOccurrence.scheduled_for, ScheduleOccurrence.id)
                    < tuple_(anchor.scheduled_for, anchor.id)
                )
            return [
                _record(OccurrenceRecord, row)
                for row in session.scalars(
                    statement.order_by(
                        ScheduleOccurrence.scheduled_for.desc(), ScheduleOccurrence.id.desc()
                    ).limit(limit)
                )
            ]


def _now(session: Session) -> datetime:
    value: datetime = session.scalar(select(func.clock_timestamp()))  # type: ignore[assignment]
    return value.astimezone(UTC)


def _lock_workspace(session: Session, workspace_id: UUID) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace,0))"),
        {"workspace": str(workspace_id)},
    )


def _builder(session: Session, user_id: UUID, workspace_id: UUID, *, edit: bool = True) -> None:
    if not workspace_active(session, workspace_id):
        raise SchedulingNotFoundError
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
        raise SchedulingNotFoundError
    if edit and role not in {"owner", "admin", "builder"}:
        raise SchedulingPermissionError


def _owned(
    session: Session, kind: Any, user_id: UUID, identifier: UUID, *, lock: bool = False
) -> Any:
    statement = select(kind).where(kind.id == identifier, kind.owner_user_id == user_id)
    if lock:
        statement = statement.with_for_update(of=kind).execution_options(populate_existing=True)
    row = session.scalar(statement)
    if row is None:
        raise SchedulingNotFoundError
    _builder(session, user_id, row.workspace_id, edit=False)
    return row


def _owned_locked(session: Session, kind: Any, user_id: UUID, identifier: UUID) -> Any:
    row = _owned(session, kind, user_id, identifier)
    _lock_workspace(session, row.workspace_id)
    _builder(session, user_id, row.workspace_id)
    return _owned(session, kind, user_id, identifier, lock=True)


def _page(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Use a bounded scheduling page")


def _limits(limits: SchedulingLimits) -> None:
    if (
        not 1 <= limits.max_bindings_per_workspace <= 100
        or not 1 <= limits.max_items_per_collection <= 1000
        or not 0 <= limits.misfire_grace_seconds <= 900
    ):
        raise ValueError("Use bounded scheduling limits")


def _version(row: Any, version: int) -> None:
    if row.state_version != version:
        raise SchedulingConflictError


def _same_command(row: Any, request_hash: str) -> None:
    if row.request_hash != request_hash:
        raise SchedulingIdempotencyConflict


def _validate_collection(spec: CollectionSpec) -> None:
    if (
        not isinstance(spec.name, str)
        or not 1 <= len(spec.name.strip()) <= 200
        or spec.source_format not in {"csv", "xlsx"}
        or type(spec.max_size_bytes) is not int
        or not 1 <= spec.max_size_bytes <= 26_214_400
        or len(spec.required_columns) > 200
        or any(
            not isinstance(column, str) or not 1 <= len(column.strip()) <= 200
            for column in spec.required_columns
        )
        or len(set(spec.required_columns)) != len(spec.required_columns)
        or type(spec.header_row) is not int
        or (spec.source_format == "csv" and (spec.sheet_name is not None or spec.header_row != 1))
        or (
            spec.source_format == "xlsx"
            and (
                not isinstance(spec.sheet_name, str)
                or not 1 <= len(spec.sheet_name) <= 31
                or not 1 <= spec.header_row <= 20
            )
        )
    ):
        raise SchedulingInputError("COLLECTION_POLICY_INVALID")


def _policy(spec: CollectionSpec | InputCollection) -> dict[str, Any]:
    return {
        "name": spec.name,
        "source_format": spec.source_format,
        "required_columns": list(spec.required_columns),
        "sheet_name": spec.sheet_name,
        "header_row": spec.header_row,
        "max_size_bytes": spec.max_size_bytes,
    }


def _artifact_policy(
    artifact: Artifact | None, collection: InputCollection, now: datetime
) -> tuple[list[str], int]:
    mime = CSV_MEDIA_TYPE if collection.source_format == "csv" else XLSX_MEDIA_TYPE
    if (
        artifact is None
        or artifact.state != "READY"
        or artifact.expires_at <= now
        or artifact.origin != "UPLOAD"
        or artifact.media_type != mime
        or artifact.profile != UPLOAD_PROFILES[mime]
        or not artifact.object_version_id
        or not artifact.verified_sha256
        or artifact.verified_size_bytes is None
        or not 1 <= artifact.verified_size_bytes <= collection.max_size_bytes
    ):
        raise SchedulingInputError("INPUT_ARTIFACT_UNAVAILABLE")
    preview = artifact.preview
    if not isinstance(preview, dict):
        raise SchedulingInputError("INPUT_INSPECTION_UNAVAILABLE")
    try:
        selected = (
            worksheet_preview(preview, collection.sheet_name or "", collection.header_row)
            if collection.source_format == "xlsx"
            else preview
        )
    except ScanRejected as error:
        raise SchedulingInputError(error.code) from None
    columns = selected.get("columns")
    if (
        not isinstance(columns, list)
        or not 1 <= len(columns) <= 200
        or any(
            not isinstance(column, str) or not 1 <= len(column.strip()) <= 200 for column in columns
        )
        or len(set(columns)) != len(columns)
        or not set(collection.required_columns).issubset(columns)
    ):
        raise SchedulingInputError("INPUT_COLUMNS_MISMATCH")
    row_count = selected.get("row_count")
    if type(row_count) is not int or not 0 <= row_count <= 10_000:
        raise SchedulingInputError("INPUT_INSPECTION_UNAVAILABLE")
    return list(columns), row_count


def _receipt_matches(artifact: Artifact | None, item: InputItem) -> bool:
    return bool(
        artifact is not None
        and artifact.id == item.artifact_id
        and artifact.object_version_id == item.artifact_version_id
        and artifact.verified_sha256 == item.artifact_sha256
        and artifact.verified_size_bytes == item.artifact_size_bytes
        and artifact.media_type == item.media_type
    )


def _source(definition: dict[str, Any], collection: InputCollection) -> tuple[str, str]:
    nodes = definition.get("nodes", [])
    readers = [node for node in nodes if node.get("type") in {"file.read_csv", "file.read_xlsx"}]
    if len(readers) != 1 or definition.get("entry_node_id") != readers[0]["id"]:
        raise SchedulingInputError("SCHEDULE_SOURCE_UNSUPPORTED")
    source = readers[0]
    expected = "file.read_" + collection.source_format
    binding = source.get("inputs", {}).get("artifact_id", {})
    pointer = binding.get("pointer", "")
    if (
        source["type"] != expected
        or binding.get("source") != "input"
        or not isinstance(pointer, str)
        or not pointer.startswith("/")
        or pointer.count("/") != 1
    ):
        raise SchedulingInputError("SCHEDULE_SOURCE_MISMATCH")
    name = pointer[1:].replace("~1", "/").replace("~0", "~")
    schema = definition.get("input_schema", {})
    if (
        schema.get("required") != [name]
        or set(schema.get("properties", {})) != {name}
        or schema.get("additionalProperties") is not False
    ):
        raise SchedulingInputError("SCHEDULE_SOURCE_UNSUPPORTED")
    config = source.get("config", {})
    if not set(config.get("required_columns", [])).issubset(collection.required_columns):
        raise SchedulingInputError("COLLECTION_COLUMNS_INCOMPATIBLE")
    if collection.source_format == "xlsx" and (
        config.get("sheet_name") != collection.sheet_name
        or config.get("header_row", 1) != collection.header_row
    ):
        raise SchedulingInputError("SCHEDULE_SELECTION_MISMATCH")
    for node in nodes:
        for input_name, candidate in node.get("inputs", {}).items():
            if (
                input_name in {"artifact_id", "table_artifact"}
                and node["id"] != source["id"]
                and candidate.get("source") != "node"
            ):
                raise SchedulingInputError("SCHEDULE_SOURCE_UNSUPPORTED")
    return source["id"], pointer


def _admission_bounds(timeout: int, active: int, artifact_bytes: int) -> None:
    if (
        type(timeout) is not int
        or not 1 <= timeout <= 1800
        or type(active) is not int
        or not 1 <= active <= 10
        or type(artifact_bytes) is not int
        or not 1 <= artifact_bytes <= 104_857_600
    ):
        raise SchedulingInputError("SCHEDULE_POLICY_INVALID")


def _scope(row: ScheduleBinding) -> dict[str, Any]:
    return {
        "workspace_id": str(row.workspace_id),
        "owner_user_id": str(row.owner_user_id),
        "workflow_id": str(row.workflow_id),
        "revision": row.revision,
        "execution_hash": row.execution_hash,
        "collection_id": str(row.collection_id),
        "collection_policy_version": row.collection_policy_version,
        "collection_policy_hash": row.collection_policy_hash,
        "source_node_id": row.source_node_id,
        "input_pointer": row.input_pointer,
        "recurrence": row.recurrence,
        "misfire_grace_seconds": row.misfire_grace_seconds,
        "run_timeout_seconds": row.run_timeout_seconds,
        "max_active_runs": row.max_active_runs,
        "max_artifact_bytes": row.max_artifact_bytes,
        "selection_policy": "fifo",
        "overlap_policy": "skip",
        "misfire_policy": "latest-within-grace-v1",
    }


def _rule(value: dict[str, Any]) -> Recurrence:
    try:
        return Recurrence.model_validate(value)
    except ValueError:
        raise SchedulingInputError("SCHEDULE_RECURRENCE_INVALID") from None


def _binding_authorized(
    session: Session, binding: ScheduleBinding
) -> tuple[InputCollection, WorkflowRevision]:
    if not workspace_active(session, binding.workspace_id):
        raise SchedulingInputError("WORKSPACE_DELETING")
    _builder(session, binding.owner_user_id, binding.workspace_id)
    require_active_workflow(session, binding.workflow_id, binding.workspace_id)
    collection = session.scalar(
        select(InputCollection).where(InputCollection.id == binding.collection_id)
    )
    revision = session.scalar(
        select(WorkflowRevision).where(
            WorkflowRevision.workspace_id == binding.workspace_id,
            WorkflowRevision.workflow_id == binding.workflow_id,
            WorkflowRevision.revision == binding.revision,
        )
    )
    if collection is None or revision is None:
        raise SchedulingInputError("SCHEDULE_AUTHORITY_UNAVAILABLE")
    if (
        collection.state != "ACTIVE"
        or collection.owner_user_id != binding.owner_user_id
        or collection.workspace_id != binding.workspace_id
        or collection.policy_hash != binding.collection_policy_hash
        or command_hash(_policy(collection)) != binding.collection_policy_hash
        or collection.policy_version != binding.collection_policy_version
        or revision.execution_hash != binding.execution_hash
        or command_hash(_scope(binding)) != binding.scope_hash
        or _source(revision.definition, collection)
        != (binding.source_node_id, binding.input_pointer)
    ):
        raise SchedulingInputError("SCHEDULE_AUTHORITY_CHANGED")
    return collection, revision


def verify_scheduler_worker_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user='conceptflowai_scheduler_worker' AND "
                "session_user=current_user "
                "AND NOT r.rolsuper AND NOT r.rolbypassrls AND NOT r.rolcreatedb AND NOT "
                "r.rolcreaterole "
                "AND NOT EXISTS(SELECT 1 FROM pg_roles privileged WHERE (privileged.rolsuper OR "
                "privileged.rolbypassrls OR privileged.oid IN (SELECT relowner FROM pg_class WHERE "
                "relnamespace='public'::regnamespace AND relkind IN ('r','p'))) AND "
                "pg_has_role(current_user,privileged.oid,'MEMBER')) FROM pg_roles r WHERE "
                "r.rolname=current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError("Scheduling requires its restricted worker database role")


class SchedulerJobs:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_scheduler_worker_role(self.engine)
        with transaction(self.engine) as session:
            yield session

    def due_bindings(self, limit: int = 20) -> list[UUID]:
        _page(limit)
        with self._transaction() as session:
            return list(
                session.scalars(
                    select(ScheduleBinding.id)
                    .where(
                        ScheduleBinding.state == "ACTIVE",
                        ScheduleBinding.next_due_at <= _now(session),
                    )
                    .order_by(ScheduleBinding.next_due_at, ScheduleBinding.id)
                    .limit(limit)
                )
            )

    def advance(
        self,
        binding_id: UUID,
        kernel: ExecutionKernel,
        run_limits: RunAdmissionLimits,
        limits: SchedulingLimits = SchedulingLimits(),
    ) -> OccurrenceRecord | None:
        _limits(limits)
        with self._transaction() as session:
            binding = session.get(ScheduleBinding, binding_id)
            if binding is None:
                return None
            _lock_workspace(session, binding.workspace_id)
            binding = session.scalar(
                select(ScheduleBinding)
                .where(ScheduleBinding.id == binding_id)
                .with_for_update(of=ScheduleBinding)
                .execution_options(populate_existing=True)
            )
            if binding is None or binding.state != "ACTIVE" or binding.next_due_at is None:
                return None
            now = _now(session)
            try:
                due = due_decision(
                    _rule(binding.recurrence),
                    binding.next_due_at,
                    now,
                    grace_seconds=min(limits.misfire_grace_seconds, binding.misfire_grace_seconds),
                )
            except (RecurrenceError, SchedulingInputError) as error:
                code = getattr(error, "code", "SCHEDULE_RECURRENCE_INVALID")
                occurrence = ScheduleOccurrence(
                    id=uuid4(),
                    workspace_id=binding.workspace_id,
                    owner_user_id=binding.owner_user_id,
                    binding_id=binding.id,
                    binding_version=binding.state_version,
                    scheduled_for=binding.next_due_at,
                    state="SKIPPED",
                    skipped_count=0,
                    snapshot=_scope(binding),
                    error_code=code,
                    created_at=now,
                )
                _attention(binding, code, now)
                session.flush()
                return _store_occurrence(session, occurrence)
            if due.latest_due_at is None:
                return None
            occurrence = ScheduleOccurrence(
                id=uuid4(),
                workspace_id=binding.workspace_id,
                owner_user_id=binding.owner_user_id,
                binding_id=binding.id,
                binding_version=binding.state_version,
                scheduled_for=due.latest_due_at,
                state="SKIPPED",
                skipped_count=due.skipped_count,
                snapshot=_scope(binding),
                created_at=now,
            )
            binding.next_due_at, binding.updated_at = due.next_due_at, now
            # The binding version represents reviewed authority, not cursor motion.
            if due.launch_at is None:
                occurrence.error_code = "SCHEDULE_MISFIRE"
                session.flush()
                return _store_occurrence(session, occurrence)
            try:
                collection, revision = _binding_authorized(session, binding)
                kernel.verify_snapshot(
                    revision.definition,
                    revision.definition_hash,
                    revision.execution_hash,
                    revision.pinned_dependencies,
                )
            except (
                SchedulingInputError,
                SchedulingNotFoundError,
                SchedulingPermissionError,
                WorkflowArchivedError,
                KernelError,
            ) as error:
                occurrence.error_code = getattr(error, "code", "SCHEDULE_AUTHORITY_REVOKED")
                _attention(binding, occurrence.error_code, now)
                session.flush()
                return _store_occurrence(session, occurrence)
            if session.scalar(
                text("SELECT scheduling_workflow_busy(:workspace,:workflow)"),
                {"workspace": binding.workspace_id, "workflow": binding.workflow_id},
            ):
                occurrence.error_code = "SCHEDULE_OVERLAP"
                session.flush()
                return _store_occurrence(session, occurrence)
            item = None
            # Bounded collection size: unavailable receipts become visible and do
            # not permanently hide a later eligible FIFO item.
            for candidate in session.scalars(
                select(InputItem)
                .where(
                    InputItem.collection_id == collection.id,
                    InputItem.state == "AVAILABLE",
                )
                .order_by(InputItem.finalized_at, InputItem.id)
                .with_for_update(of=InputItem, skip_locked=True)
                .limit(limits.max_items_per_collection)
            ):
                artifact = _admission_artifact(session, candidate.artifact_ref_id)
                if (
                    artifact is None
                    or artifact.state != "READY"
                    or artifact.expires_at <= now
                    or not _receipt_matches(artifact, candidate)
                    or artifact.origin != "UPLOAD"
                    or artifact.profile != UPLOAD_PROFILES.get(candidate.media_type)
                    or candidate.artifact_size_bytes > collection.max_size_bytes
                    or not set(collection.required_columns).issubset(candidate.columns)
                    or candidate.row_count
                    > next(
                        node["config"]["max_rows"]
                        for node in revision.definition["nodes"]
                        if node["id"] == binding.source_node_id
                    )
                ):
                    candidate.state, candidate.error_code = (
                        "NEEDS_ATTENTION",
                        "INPUT_RECEIPT_UNAVAILABLE",
                    )
                    candidate.state_version += 1
                    candidate.updated_at = now
                    continue
                item = candidate
                break
            if item is None:
                occurrence.error_code = "SCHEDULE_NO_INPUT"
                session.flush()
                return _store_occurrence(session, occurrence)
            input_name = binding.input_pointer[1:].replace("~1", "/").replace("~0", "~")
            try:
                prepared = prepare_run(
                    _revision(revision),
                    {input_name: str(item.artifact_id)},
                    kernel,
                    RunAdmissionLimits(
                        min(run_limits.run_timeout_seconds, binding.run_timeout_seconds),
                        min(run_limits.max_active_runs, binding.max_active_runs),
                        min(run_limits.max_artifact_bytes, binding.max_artifact_bytes),
                    ),
                )
            except KernelError as error:
                occurrence.error_code = error.code
                _attention(binding, error.code, now)
                session.flush()
                return _store_occurrence(session, occurrence)
            run_id = uuid4()
            occurrence.state, occurrence.run_id, occurrence.item_id = "ADMITTING", run_id, item.id
            session.add(occurrence)
            # A deferred run FK lets RLS prove admission authority before the run
            # exists. Both records must commit together or neither exists.
            session.flush()
            try:
                with session.begin_nested():
                    admit_prepared_run(
                        session,
                        binding.owner_user_id,
                        revision,
                        prepared,
                        "schedule:" + occurrence.id.hex,
                        command_hash(
                            {
                                "occurrence": str(occurrence.id),
                                "scope_hash": binding.scope_hash,
                                "artifact_id": str(item.artifact_id),
                            }
                        ),
                        run_id=run_id,
                    )
            except (RuntimeCapacityError, RuntimeInputError) as error:
                occurrence.state, occurrence.run_id, occurrence.item_id = "SKIPPED", None, None
                occurrence.error_code = (
                    "SCHEDULE_QUOTA"
                    if isinstance(error, RuntimeCapacityError)
                    else "INPUT_RECEIPT_UNAVAILABLE"
                )
                session.flush()
                return _store_occurrence(session, occurrence)
            assignment = RunInputAssignment(
                id=uuid4(),
                workspace_id=binding.workspace_id,
                owner_user_id=binding.owner_user_id,
                collection_id=collection.id,
                item_id=item.id,
                occurrence_id=occurrence.id,
                run_id=run_id,
                source_node_id=binding.source_node_id,
                input_pointer=binding.input_pointer,
                source_snapshot={
                    "artifact_id": str(item.artifact_id),
                    "object_version_id": item.artifact_version_id,
                    "sha256": item.artifact_sha256,
                    "size_bytes": item.artifact_size_bytes,
                    "media_type": item.media_type,
                    "source_format": collection.source_format,
                    "sheet_name": collection.sheet_name,
                    "header_row": collection.header_row,
                    "policy_hash": collection.policy_hash,
                },
                consumption_receipt={},
                reserved_at=now,
            )
            session.add(assignment)
            item.state, item.reserved_run_id, item.updated_at = "RESERVED", run_id, now
            item.state_version += 1
            occurrence.state = "ACCEPTED"
            session.flush()
            return _store_occurrence(session, occurrence)


def _attention(binding: ScheduleBinding, code: str, now: datetime) -> None:
    binding.state, binding.error_code, binding.updated_at = "NEEDS_ATTENTION", code, now
    binding.state_version += 1


def _admission_artifact(session: Session, identifier: UUID | None) -> Artifact | None:
    if identifier is None:
        return None
    from sqlalchemy.orm import load_only

    return session.scalar(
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
                Artifact.origin,
                Artifact.profile,
            )
        )
        .where(Artifact.id == identifier)
    )


def _store_occurrence(session: Session, occurrence: ScheduleOccurrence) -> OccurrenceRecord:
    session.add(occurrence)
    session.flush()
    return _record(OccurrenceRecord, occurrence)
