"""Owner-only deletion review and monotonic workspace fence; no physical purge."""

import copy
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.operations.models import WorkspaceDeletionJob
from conceptflowai.tenancy.models import Membership, User, Workspace
from conceptflowai.workflows.service import command_hash

POLICY_VERSION = "workspace-deletion-fence-v1"
DOWNLOAD_CAPABILITY_MAX_SECONDS = 300


class OperationsNotFoundError(Exception):
    pass


class OperationsPermissionError(Exception):
    pass


class OperationsConflictError(Exception):
    pass


class OperationsIdempotencyConflict(Exception):
    pass


class OperationsInputError(Exception):
    pass


@dataclass(frozen=True)
class WorkspaceDeletionPlan:
    workspace_id: UUID
    lifecycle_state: str
    lifecycle_version: int
    policy_version: str
    record_counts: dict[str, int] = field(repr=False)
    active_work: dict[str, int] = field(repr=False)
    artifact_pin_count: int
    uncertain_effects: int
    max_upload_capability_expires_at: datetime | None
    max_worker_deadline_at: datetime | None
    download_capability_max_seconds: int
    observed_at: datetime
    outstanding_max_capability_expiry: datetime
    plan_hash: str
    workspace_name: str = field(default="", repr=False)


@dataclass(frozen=True)
class WorkspaceDeletionRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    generation: UUID
    policy_version: str
    state: str
    phase: str
    state_version: int
    plan_hash: str
    reviewed_plan: dict[str, Any] = field(repr=False)
    requested_at: datetime
    not_before: datetime


class OperationsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def plan(self, user_id: UUID, workspace_id: UUID) -> WorkspaceDeletionPlan:
        with self._transaction(user_id, workspace_id) as session:
            workspace = _owner(session, user_id, workspace_id)
            return _plan(session, workspace)

    def request(
        self,
        user_id: UUID,
        workspace_id: UUID,
        expected_lifecycle_version: int,
        plan_hash: str,
        key: str,
        request_hash: str,
    ) -> WorkspaceDeletionRecord:
        if (
            type(expected_lifecycle_version) is not int
            or expected_lifecycle_version < 1
            or not isinstance(plan_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", plan_hash)
            or not isinstance(request_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", request_hash)
            or not isinstance(key, str)
            or not 1 <= len(key) <= 128
        ):
            raise OperationsInputError
        with self._transaction(user_id, workspace_id) as session:
            if session.scalar(select(User.active).where(User.id == user_id)) is not True:
                raise OperationsNotFoundError
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace,0))"),
                {"workspace": str(workspace_id)},
            )
            existing = session.scalar(
                select(WorkspaceDeletionJob).where(
                    WorkspaceDeletionJob.workspace_id == workspace_id,
                )
            )
            if existing is not None:
                if existing.idempotency_key != key:
                    raise OperationsConflictError
                if existing.request_hash != request_hash or existing.plan_hash != plan_hash:
                    raise OperationsIdempotencyConflict
                return _record(existing)
            workspace = _owner(session, user_id, workspace_id, lock=True)
            if (
                workspace.lifecycle_state != "ACTIVE"
                or workspace.lifecycle_version != expected_lifecycle_version
            ):
                raise OperationsConflictError
            current = _plan(session, workspace)
            if current.plan_hash != plan_hash:
                raise OperationsConflictError
            now = _now(session)
            job = WorkspaceDeletionJob(
                id=uuid4(),
                workspace_id=workspace_id,
                owner_user_id=user_id,
                generation=uuid4(),
                policy_version=POLICY_VERSION,
                state="FENCED",
                phase="AWAITING_OPERATOR",
                state_version=1,
                plan_hash=plan_hash,
                reviewed_plan=_reviewed_scope(current),
                idempotency_key=key,
                request_hash=request_hash,
                requested_at=now,
                not_before=max(
                    now + timedelta(seconds=DOWNLOAD_CAPABILITY_MAX_SECONDS),
                    current.max_upload_capability_expires_at or now,
                    current.max_worker_deadline_at or now,
                ),
            )
            session.add(job)
            session.flush()
            workspace.lifecycle_state, workspace.lifecycle_version = (
                "DELETING",
                workspace.lifecycle_version + 1,
            )
            session.flush()
            return _record(job)

    def status(self, user_id: UUID, workspace_id: UUID) -> WorkspaceDeletionRecord | None:
        with self._transaction(user_id, workspace_id) as session:
            if session.scalar(select(User.active).where(User.id == user_id)) is not True:
                raise OperationsNotFoundError
            row = session.scalar(
                select(WorkspaceDeletionJob).where(
                    WorkspaceDeletionJob.workspace_id == workspace_id,
                    WorkspaceDeletionJob.owner_user_id == user_id,
                )
            )
            if row is None:
                _owner(session, user_id, workspace_id)
            return _record(row) if row is not None else None

    @contextmanager
    def _transaction(self, user_id: UUID, workspace_id: UUID) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            yield session


def _now(session: Session) -> datetime:
    value = session.scalar(select(func.clock_timestamp()))
    assert isinstance(value, datetime)
    return value.astimezone(UTC)


def _owner(session: Session, user_id: UUID, workspace_id: UUID, *, lock: bool = False) -> Workspace:
    statement = (
        select(Workspace)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .join(User, User.id == Membership.user_id)
        .where(Workspace.id == workspace_id, Membership.user_id == user_id, User.active.is_(True))
    )
    if lock:
        statement = statement.with_for_update(of=Workspace).execution_options(
            populate_existing=True
        )
    workspace = session.scalar(statement)
    if workspace is None:
        raise OperationsNotFoundError
    if workspace.owner_user_id != user_id:
        raise OperationsPermissionError
    return workspace


def _record(row: WorkspaceDeletionJob) -> WorkspaceDeletionRecord:
    return WorkspaceDeletionRecord(
        **{
            name: copy.deepcopy(getattr(row, name))
            for name in WorkspaceDeletionRecord.__dataclass_fields__
        }
    )


def _timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            raise ValueError
        return result.astimezone(UTC)
    except (TypeError, ValueError):
        raise OperationsInputError from None


def _reviewed_scope(plan: WorkspaceDeletionPlan) -> dict[str, Any]:
    # Observation time and the moving five-minute download drain are not policy
    # changes. The request pins its own deadline from the actual fence instant.
    return {
        "workspace_id": str(plan.workspace_id),
        "lifecycle_state": plan.lifecycle_state,
        "lifecycle_version": plan.lifecycle_version,
        "policy_version": plan.policy_version,
        "record_counts": dict(plan.record_counts),
        "active_work": dict(plan.active_work),
        "artifact_pin_count": plan.artifact_pin_count,
        "uncertain_effects": plan.uncertain_effects,
        "max_upload_capability_expires_at": plan.max_upload_capability_expires_at.isoformat()
        if plan.max_upload_capability_expires_at
        else None,
        "max_worker_deadline_at": plan.max_worker_deadline_at.isoformat()
        if plan.max_worker_deadline_at
        else None,
        "download_capability_max_seconds": plan.download_capability_max_seconds,
    }


def _plan(session: Session, workspace: Workspace) -> WorkspaceDeletionPlan:
    projection = session.scalar(
        text("SELECT operations_workspace_plan(:workspace)"), {"workspace": workspace.id}
    )
    if not isinstance(projection, dict):
        raise OperationsNotFoundError
    counts, active = projection.get("record_counts"), projection.get("active_work")
    if (
        not isinstance(counts, dict)
        or not isinstance(active, dict)
        or any(
            not isinstance(key, str) or type(value) is not int or value < 0
            for key, value in [*counts.items(), *active.items()]
        )
    ):
        raise OperationsInputError
    now = _now(session)
    upload = _timestamp(projection.get("max_upload_capability_expires_at"))
    deadline = _timestamp(projection.get("max_worker_deadline_at"))
    plan = WorkspaceDeletionPlan(
        workspace.id,
        workspace.lifecycle_state,
        workspace.lifecycle_version,
        POLICY_VERSION,
        counts,
        active,
        int(projection["artifact_pin_count"]),
        int(projection["uncertain_effects"]),
        upload,
        deadline,
        DOWNLOAD_CAPABILITY_MAX_SECONDS,
        now,
        max(
            now + timedelta(seconds=DOWNLOAD_CAPABILITY_MAX_SECONDS), upload or now, deadline or now
        ),
        "",
    )
    return replace(
        plan, plan_hash=command_hash(_reviewed_scope(plan)), workspace_name=workspace.name
    )
