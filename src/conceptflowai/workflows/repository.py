"""Authorized draft editing and atomic, immutable workflow publication."""

import copy
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, Select, and_, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.models import Run
from conceptflowai.scheduling.models import ScheduleBinding
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.lifecycle import (
    LibraryState,
    WorkflowArchivedError,
    WorkflowLifecycleConflictError,
)
from conceptflowai.workflows.models import Workflow, WorkflowDraft, WorkflowRevision

JsonObject = dict[str, Any]
PreparedRevision = tuple[JsonObject, str, str, list[JsonObject]]


class WorkflowNotFoundError(Exception):
    pass


class WorkflowPermissionError(Exception):
    pass


class WorkflowConflictError(Exception):
    pass


class WorkflowIdempotencyConflict(Exception):
    pass


class WorkflowDeleteConflictError(Exception):
    pass


class WorkflowDeletePermissionError(Exception):
    pass


@dataclass(frozen=True)
class WorkflowRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str = field(repr=False)
    description: str = field(repr=False)
    published_revision: int | None
    created_at: datetime
    updated_at: datetime
    lifecycle_state: str = "ACTIVE"
    lifecycle_version: int = 1
    archived_at: datetime | None = None


@dataclass(frozen=True)
class LibraryRunRecord:
    id: UUID
    state: str
    revision: int
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class WorkflowLibraryRecord:
    workflow: WorkflowRecord
    your_last_run: LibraryRunRecord | None
    your_active_schedule_count: int


@dataclass(frozen=True)
class WorkflowLifecycleRecord:
    workflow_id: UUID
    workspace_id: UUID
    lifecycle_state: str
    lifecycle_version: int
    archived_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class DraftRecord:
    workflow_id: UUID
    workspace_id: UUID
    definition: JsonObject = field(repr=False)
    draft_edit_token: str = field(repr=False)
    last_editor_user_id: UUID
    updated_at: datetime


@dataclass(frozen=True)
class RevisionRecord:
    id: UUID
    workflow_id: UUID
    workspace_id: UUID
    revision: int
    definition: JsonObject = field(repr=False)
    definition_hash: str
    execution_hash: str
    pinned_dependencies: list[JsonObject] = field(repr=False)
    publisher_user_id: UUID
    source_draft_edit_token: str = field(repr=False)
    created_at: datetime


def _workflow(row: Workflow) -> WorkflowRecord:
    return WorkflowRecord(
        row.id,
        row.workspace_id,
        row.owner_user_id,
        row.name,
        row.description,
        row.published_revision,
        row.created_at,
        row.updated_at,
        row.lifecycle_state,
        row.lifecycle_version,
        row.archived_at,
    )


def _draft(row: WorkflowDraft) -> DraftRecord:
    return DraftRecord(
        row.workflow_id,
        row.workspace_id,
        copy.deepcopy(row.definition),
        row.draft_edit_token,
        row.last_editor_user_id,
        row.updated_at,
    )


def _revision(row: WorkflowRevision) -> RevisionRecord:
    return RevisionRecord(
        row.id,
        row.workflow_id,
        row.workspace_id,
        row.revision,
        copy.deepcopy(row.definition),
        row.definition_hash,
        row.execution_hash,
        copy.deepcopy(row.pinned_dependencies),
        row.publisher_user_id,
        row.source_draft_edit_token,
        row.created_at,
    )


class WorkflowRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self, user_id: UUID, workspace_id: UUID | None = None) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            yield session

    @staticmethod
    def _role(session: Session, user_id: UUID, workspace_id: UUID, *, edit: bool = False) -> str:
        if not workspace_active(session, workspace_id):
            raise WorkflowNotFoundError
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
            raise WorkflowNotFoundError
        if edit and role not in {"owner", "admin", "builder"}:
            raise WorkflowPermissionError
        return role

    @staticmethod
    def _find(
        session: Session, user_id: UUID, workflow_id: UUID, *, lock: bool = False
    ) -> Workflow:
        statement = (
            select(Workflow)
            .join(
                Membership,
                and_(
                    Membership.workspace_id == Workflow.workspace_id,
                    Membership.user_id == user_id,
                ),
            )
            .join(User, User.id == Membership.user_id)
            .where(Workflow.id == workflow_id, User.active.is_(True))
        )
        if lock:
            # Archive and admissions take workspace authority before row locks.
            # Looking up the tenant without a row lock preserves that order for
            # ordinary edits and publication as well as planning callers.
            workspace_id = session.scalar(
                select(Workflow.workspace_id).where(Workflow.id == workflow_id)
            )
            if workspace_id is None or not workspace_active(session, workspace_id, lock=True):
                raise WorkflowNotFoundError
            statement = statement.with_for_update(of=Workflow).execution_options(
                populate_existing=True
            )
        workflow = session.scalar(statement)
        if workflow is None or not workspace_active(session, workflow.workspace_id):
            raise WorkflowNotFoundError
        return workflow

    @staticmethod
    def _find_draft(session: Session, workflow: Workflow) -> WorkflowDraft:
        draft = session.scalar(
            select(WorkflowDraft).where(
                WorkflowDraft.workflow_id == workflow.id,
                WorkflowDraft.workspace_id == workflow.workspace_id,
            )
        )
        if draft is None:
            raise WorkflowNotFoundError
        return draft

    def create(
        self,
        user_id: UUID,
        workspace_id: UUID,
        name: str | None,
        description: str,
        definition_factory: Callable[[UUID], JsonObject],
        idempotency_key: str,
        request_hash: str,
    ) -> tuple[WorkflowRecord, DraftRecord]:
        with self._transaction(user_id, workspace_id) as session:
            self._role(session, user_id, workspace_id, edit=True)
            if not workspace_active(session, workspace_id, lock=True):
                raise WorkflowNotFoundError
            unnamed = name is None
            if unnamed:
                session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    {"key": f"draft-name:{workspace_id}"},
                )
                names = select(Workflow.name).where(Workflow.workspace_id == workspace_id)
                count = (
                    session.scalar(select(func.count()).select_from(names.subquery())) or 0
                ) + 1
                while session.scalar(names.where(Workflow.name == f"No Name - {count}").limit(1)):
                    count += 1
                name = f"No Name - {count}"
            workflow_id = uuid4()
            session.execute(
                insert(Workflow)
                .values(
                    id=workflow_id,
                    workspace_id=workspace_id,
                    owner_user_id=user_id,
                    name=name,
                    description=description,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        Workflow.workspace_id,
                        Workflow.owner_user_id,
                        Workflow.idempotency_key,
                    ]
                )
            )
            workflow = session.scalar(
                select(Workflow).where(
                    Workflow.workspace_id == workspace_id,
                    Workflow.owner_user_id == user_id,
                    Workflow.idempotency_key == idempotency_key,
                )
            )
            if workflow is None or workflow.request_hash != request_hash:
                raise WorkflowIdempotencyConflict
            if workflow.id == workflow_id:
                definition = copy.deepcopy(definition_factory(workflow_id))
                if unnamed:
                    definition["name"] = name
                session.add(
                    WorkflowDraft(
                        workflow_id=workflow_id,
                        workspace_id=workspace_id,
                        definition=definition,
                        draft_edit_token=str(uuid4()),
                        last_editor_user_id=user_id,
                    )
                )
                session.flush()
            return _workflow(workflow), _draft(self._find_draft(session, workflow))

    def get(self, user_id: UUID, workflow_id: UUID) -> tuple[WorkflowRecord, DraftRecord]:
        with self._transaction(user_id) as session:
            # One MVCC statement keeps metadata and draft token consistent even
            # when another editor commits between two ordinary SELECTs.
            row = session.execute(
                select(Workflow, WorkflowDraft)
                .join(
                    WorkflowDraft,
                    and_(
                        WorkflowDraft.workflow_id == Workflow.id,
                        WorkflowDraft.workspace_id == Workflow.workspace_id,
                    ),
                )
                .join(
                    Membership,
                    and_(
                        Membership.workspace_id == Workflow.workspace_id,
                        Membership.user_id == user_id,
                    ),
                )
                .join(User, User.id == Membership.user_id)
                .where(Workflow.id == workflow_id, User.active.is_(True))
            ).one_or_none()
            if row is None:
                raise WorkflowNotFoundError
            return _workflow(row[0]), _draft(row[1])

    def require_editable_workspace(self, user_id: UUID, workspace_id: UUID) -> None:
        with self._transaction(user_id, workspace_id) as session:
            self._role(session, user_id, workspace_id, edit=True)

    def inspect_draft[T](
        self,
        user_id: UUID,
        workflow_id: UUID,
        inspect: Callable[[Session, JsonObject], T],
        *,
        expected_token: str | None = None,
    ) -> T:
        with self._transaction(user_id) as session:
            workflow = self._find(session, user_id, workflow_id)
            draft = self._find_draft(session, workflow)
            if expected_token is not None and draft.draft_edit_token != expected_token:
                raise WorkflowConflictError
            session.info["workflow_workspace_id"] = str(workflow.workspace_id)
            return inspect(session, copy.deepcopy(draft.definition))

    def list_workflows(
        self,
        user_id: UUID,
        workspace_id: UUID,
        limit: int = 50,
        before: UUID | None = None,
        state: LibraryState = "active",
    ) -> list[WorkflowRecord]:
        if not 1 <= limit <= 100:
            raise ValueError("Workflow page size must be between 1 and 100")
        with self._transaction(user_id, workspace_id) as session:
            self._role(session, user_id, workspace_id)
            statement = select(Workflow).where(Workflow.workspace_id == workspace_id)
            statement = self._filter_library(statement, state)
            if before is not None:
                statement = statement.where(Workflow.id < before)
            return [
                _workflow(row)
                for row in session.scalars(statement.order_by(Workflow.id.desc()).limit(limit))
            ]

    @staticmethod
    def _filter_library(statement: Select[Workflow], state: LibraryState) -> Select[Workflow]:
        if state not in {"active", "draft", "unpublished", "published", "archived", "all"}:
            raise ValueError("Invalid workflow library state")
        if state in {"active", "draft", "unpublished", "published"}:
            statement = statement.where(Workflow.lifecycle_state == "ACTIVE")
        elif state == "archived":
            statement = statement.where(Workflow.lifecycle_state == "ARCHIVED")
        if state == "draft":
            statement = statement.where(Workflow.published_revision.is_(None))
        elif state == "unpublished":
            changed = (
                select(WorkflowDraft.workflow_id)
                .join(
                    WorkflowRevision,
                    and_(
                        WorkflowRevision.workflow_id == WorkflowDraft.workflow_id,
                        WorkflowRevision.workspace_id == WorkflowDraft.workspace_id,
                    ),
                )
                .where(
                    WorkflowDraft.workflow_id == Workflow.id,
                    WorkflowRevision.revision == Workflow.published_revision,
                    WorkflowDraft.definition.delete_path(["revision"])
                    != WorkflowRevision.definition.delete_path(["revision"]),
                )
                .exists()
            )
            statement = statement.where(Workflow.published_revision.is_(None) | changed)
        elif state == "published":
            statement = statement.where(Workflow.published_revision.is_not(None))
        return statement

    def list_library(
        self,
        user_id: UUID,
        workspace_id: UUID,
        limit: int = 50,
        before: UUID | None = None,
        state: LibraryState = "active",
    ) -> list[WorkflowLibraryRecord]:
        if not 1 <= limit <= 100:
            raise ValueError("Workflow page size must be between 1 and 100")
        with self._transaction(user_id, workspace_id) as session:
            self._role(session, user_id, workspace_id)
            statement = self._filter_library(
                select(Workflow).where(Workflow.workspace_id == workspace_id), state
            )
            if before is not None:
                statement = statement.where(Workflow.id < before)
            workflows = list(session.scalars(statement.order_by(Workflow.id.desc()).limit(limit)))
            if not workflows:
                return []
            workflow_ids = [workflow.id for workflow in workflows]
            # Explicit actor predicates supplement RLS. A workspace administrator
            # sees no other actor's private runs or schedule counts.
            ranked = (
                select(
                    Run.workflow_id,
                    Run.id,
                    Run.state,
                    Run.revision,
                    Run.created_at,
                    Run.finished_at,
                    func.row_number()
                    .over(
                        partition_by=Run.workflow_id,
                        order_by=(Run.created_at.desc(), Run.id.desc()),
                    )
                    .label("rank"),
                )
                .where(
                    Run.workspace_id == workspace_id,
                    Run.initiator_user_id == user_id,
                    Run.revision > 0,
                    Run.workflow_id.in_(workflow_ids),
                )
                .subquery()
            )
            latest = {
                row["workflow_id"]: LibraryRunRecord(
                    row["id"], row["state"], row["revision"], row["created_at"], row["finished_at"]
                )
                for row in session.execute(select(ranked).where(ranked.c.rank == 1)).mappings()
            }
            counts = {
                workflow_id: int(count)
                for workflow_id, count in session.execute(
                    select(ScheduleBinding.workflow_id, func.count())
                    .where(
                        ScheduleBinding.workspace_id == workspace_id,
                        ScheduleBinding.owner_user_id == user_id,
                        ScheduleBinding.workflow_id.in_(workflow_ids),
                        ScheduleBinding.state == "ACTIVE",
                    )
                    .group_by(ScheduleBinding.workflow_id)
                ).all()
            }
            return [
                WorkflowLibraryRecord(
                    _workflow(workflow), latest.get(workflow.id), int(counts.get(workflow.id, 0))
                )
                for workflow in workflows
            ]

    def transition_lifecycle(
        self,
        user_id: UUID,
        workflow_id: UUID,
        expected_version: int,
        archived: bool,
        key: str,
        request_hash: str,
    ) -> WorkflowLifecycleRecord:
        with self._transaction(user_id) as session:
            workflow = self._find(session, user_id, workflow_id)
            self._role(session, user_id, workflow.workspace_id, edit=True)
            result = session.scalar(
                text(
                    "SELECT public.workflow_set_lifecycle(:workflow,:version,:archived,:key,:hash)"
                ),
                {
                    "workflow": workflow_id,
                    "version": expected_version,
                    "archived": archived,
                    "key": key,
                    "hash": request_hash,
                },
            )
            if not isinstance(result, dict):
                raise WorkflowLifecycleConflictError
            status = result.get("status")
            if status == "not_found":
                raise WorkflowNotFoundError
            if status == "permission_denied":
                raise WorkflowPermissionError
            if status == "idempotency_conflict":
                raise WorkflowIdempotencyConflict
            if status != "ok":
                raise WorkflowLifecycleConflictError
            return WorkflowLifecycleRecord(
                UUID(result["workflow_id"]),
                UUID(result["workspace_id"]),
                result["lifecycle_state"],
                result["lifecycle_version"],
                datetime.fromisoformat(result["archived_at"]) if result["archived_at"] else None,
                datetime.fromisoformat(result["updated_at"]),
            )

    def delete(
        self, user_id: UUID, workflow_id: UUID, expected_version: int, expected_updated_at: datetime
    ) -> None:
        try:
            with self._transaction(user_id) as session:
                result = session.scalar(
                    text("SELECT public.workflow_delete(:workflow,:version,:updated_at)"),
                    {
                        "workflow": workflow_id,
                        "version": expected_version,
                        "updated_at": expected_updated_at,
                    },
                )
        except OperationalError as error:
            if getattr(error.orig, "sqlstate", None) == "40001":
                raise WorkflowDeleteConflictError from error
            raise
        if result == "not_found":
            raise WorkflowNotFoundError
        if result == "permission_denied":
            raise WorkflowDeletePermissionError
        if result != "ok":
            raise WorkflowDeleteConflictError

    def update_draft(
        self,
        user_id: UUID,
        workflow_id: UUID,
        expected_token: str,
        transform: Callable[[JsonObject], JsonObject],
    ) -> DraftRecord:
        with self._transaction(user_id) as session:
            workflow = self._find(session, user_id, workflow_id)
            self._role(session, user_id, workflow.workspace_id, edit=True)
            workflow = self._find(session, user_id, workflow_id, lock=True)
            if workflow.lifecycle_state != "ACTIVE":
                raise WorkflowArchivedError
            draft = self._find_draft(session, workflow)
            if draft.draft_edit_token != expected_token:
                raise WorkflowConflictError
            # The callback performs only bounded, local document work. A failure
            # rolls back the whole command without consuming the edit token.
            definition = copy.deepcopy(transform(copy.deepcopy(draft.definition)))
            now = datetime.now(UTC)
            draft.definition = definition
            draft.draft_edit_token = str(uuid4())
            draft.last_editor_user_id = user_id
            draft.updated_at = now
            workflow.name = definition["name"]
            workflow.description = definition["description"]
            workflow.updated_at = now
            session.flush()
            return _draft(draft)

    def publish(
        self,
        user_id: UUID,
        workflow_id: UUID,
        expected_token: str,
        prepare: Callable[[JsonObject, int], PreparedRevision],
        idempotency_key: str,
        request_hash: str,
        *,
        resource_guard: Callable[[Session, JsonObject], None] | None = None,
    ) -> RevisionRecord:
        with self._transaction(user_id) as session:
            workflow = self._find(session, user_id, workflow_id)
            self._role(session, user_id, workflow.workspace_id, edit=True)
            workflow = self._find(session, user_id, workflow_id, lock=True)
            existing = session.scalar(
                select(WorkflowRevision).where(
                    WorkflowRevision.workflow_id == workflow_id,
                    WorkflowRevision.publisher_user_id == user_id,
                    WorkflowRevision.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if (
                    existing.request_hash != request_hash
                    or existing.source_draft_edit_token != expected_token
                ):
                    raise WorkflowIdempotencyConflict
                return _revision(existing)
            if workflow.lifecycle_state != "ACTIVE":
                raise WorkflowArchivedError
            draft = self._find_draft(session, workflow)
            if draft.draft_edit_token != expected_token:
                raise WorkflowConflictError
            number = (workflow.published_revision or 0) + 1
            if number > 2_147_483_647:
                raise WorkflowConflictError
            session.info["workflow_workspace_id"] = str(workflow.workspace_id)
            if resource_guard is not None:
                resource_guard(session, copy.deepcopy(draft.definition))
            definition, definition_hash, execution_hash, dependencies = prepare(
                copy.deepcopy(draft.definition), number
            )
            revision = WorkflowRevision(
                id=uuid4(),
                workflow_id=workflow_id,
                workspace_id=workflow.workspace_id,
                revision=number,
                definition=copy.deepcopy(definition),
                definition_hash=definition_hash,
                execution_hash=execution_hash,
                pinned_dependencies=copy.deepcopy(dependencies),
                publisher_user_id=user_id,
                source_draft_edit_token=expected_token,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            session.add(revision)
            session.flush()
            now = datetime.now(UTC)
            workflow.published_revision = number
            workflow.updated_at = now
            draft.draft_edit_token = str(uuid4())
            draft.last_editor_user_id = user_id
            draft.updated_at = now
            session.flush()
            return _revision(revision)

    def list_revisions(
        self, user_id: UUID, workflow_id: UUID, limit: int = 50, before: int | None = None
    ) -> list[RevisionRecord]:
        if not 1 <= limit <= 100 or (before is not None and before < 1):
            raise ValueError("Invalid revision page")
        with self._transaction(user_id) as session:
            workflow = self._find(session, user_id, workflow_id)
            statement = select(WorkflowRevision).where(
                WorkflowRevision.workspace_id == workflow.workspace_id,
                WorkflowRevision.workflow_id == workflow_id,
            )
            if before is not None:
                statement = statement.where(WorkflowRevision.revision < before)
            return [
                _revision(row)
                for row in session.scalars(
                    statement.order_by(WorkflowRevision.revision.desc()).limit(limit)
                )
            ]

    def get_revision(self, user_id: UUID, workflow_id: UUID, revision: int) -> RevisionRecord:
        with self._transaction(user_id) as session:
            workflow = self._find(session, user_id, workflow_id)
            row = session.scalar(
                select(WorkflowRevision).where(
                    WorkflowRevision.workspace_id == workflow.workspace_id,
                    WorkflowRevision.workflow_id == workflow_id,
                    WorkflowRevision.revision == revision,
                )
            )
            if row is None:
                raise WorkflowNotFoundError
            return _revision(row)
