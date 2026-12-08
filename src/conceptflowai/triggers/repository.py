"""Transactional JSON admission authority, private receipts and timer claims."""

import copy
import hashlib
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.models import Run
from conceptflowai.runtime.repository import (
    RuntimeCapacityError,
    admit_prepared_run,
)
from conceptflowai.runtime.service import RunAdmissionLimits, prepare_run
from conceptflowai.scheduling.recurrence import Recurrence, due_decision, next_occurrences
from conceptflowai.scheduling.repository import verify_scheduler_worker_role
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.triggers.models import JsonTrigger, JsonTriggerCommand
from conceptflowai.workflows.control import CONTROL_TYPES, dag_execution
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded, canonical_hash
from conceptflowai.workflows.lifecycle import WorkflowArchivedError, require_active_workflow
from conceptflowai.workflows.models import Workflow, WorkflowRevision
from conceptflowai.workflows.repository import RevisionRecord
from conceptflowai.workflows.validation import JSON_NODE_TYPES

JsonObject = dict[str, Any]
TriggerKind = Literal["webhook", "timer"]


class JsonTriggerError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class TriggerSpec:
    name: str
    kind: TriggerKind
    revision: int
    execution_hash: str
    inputs: JsonObject = field(default_factory=dict, repr=False)
    recurrence: JsonObject | None = None
    limits: RunAdmissionLimits = RunAdmissionLimits()
    misfire_grace_seconds: int = 900


@dataclass(frozen=True)
class JsonTriggerRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    workflow_id: UUID
    revision: int
    name: str = field(repr=False)
    kind: str
    definition_hash: str
    execution_hash: str
    input_schema_hash: str
    scope_hash: str
    inputs: JsonObject = field(repr=False)
    recurrence: JsonObject | None
    state: str
    state_version: int
    next_due_at: datetime | None
    authorized_at: datetime | None
    error_code: str | None
    run_timeout_seconds: int
    max_active_runs: int
    max_artifact_bytes: int
    misfire_grace_seconds: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class CreatedTrigger:
    trigger: JsonTriggerRecord
    webhook_token: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class TriggerAdmission:
    run_id: UUID
    state: str
    revision: int
    execution_hash: str
    replayed: bool


def _record(row: JsonTrigger) -> JsonTriggerRecord:
    return JsonTriggerRecord(
        **{
            name: copy.deepcopy(getattr(row, name))
            for name in JsonTriggerRecord.__dataclass_fields__
        }
    )


def _now(session: Session) -> datetime:
    value = session.scalar(select(func.clock_timestamp()))
    assert isinstance(value, datetime)
    return value


def _lock_workspace(session: Session, workspace_id: UUID) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:workspace,0))"),
        {"workspace": str(workspace_id)},
    )


def _builder(session: Session, user_id: UUID, workspace_id: UUID, *, edit: bool = True) -> None:
    if not workspace_active(session, workspace_id):
        raise JsonTriggerError("JSON_TRIGGER_NOT_FOUND", "Trigger was not found.", 404)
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
        raise JsonTriggerError("JSON_TRIGGER_NOT_FOUND", "Trigger was not found.", 404)
    if edit and role not in {"owner", "admin", "builder"}:
        raise JsonTriggerError("JSON_TRIGGER_FORBIDDEN", "A builder role is required.", 403)


def _key(key: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
        raise JsonTriggerError("JSON_TRIGGER_KEY_INVALID", "Provide a valid Idempotency-Key.")


def _same_request(prior: str, requested: str) -> None:
    if prior != requested:
        raise JsonTriggerError(
            "JSON_TRIGGER_IDEMPOTENCY_CONFLICT", "This command key has different inputs.", 409
        )


def trigger_request_hash(value: JsonObject) -> str:
    """Validate storage-safe JSON before hashing any caller-controlled values."""
    try:
        _bounded(value)
        return canonical_hash(value)
    except (WorkflowDocumentError, ValueError, TypeError, UnicodeError, RecursionError):
        raise JsonTriggerError(
            "JSON_TRIGGER_INPUT_INVALID", "Use bounded storage-safe JSON."
        ) from None


def _workflow(session: Session, user_id: UUID, workflow_id: UUID, *, edit: bool = True) -> Workflow:
    row = session.scalar(
        select(Workflow).where(Workflow.id == workflow_id).execution_options(populate_existing=True)
    )
    if row is None:
        raise JsonTriggerError("JSON_TRIGGER_NOT_FOUND", "Workflow was not found.", 404)
    _builder(session, user_id, row.workspace_id, edit=edit)
    return row


def _published(session: Session, workflow_id: UUID, revision: int) -> WorkflowRevision:
    row = session.scalar(
        select(WorkflowRevision).where(
            WorkflowRevision.workflow_id == workflow_id,
            WorkflowRevision.revision == revision,
        )
    )
    if row is None:
        raise JsonTriggerError("JSON_TRIGGER_NOT_FOUND", "Published revision was not found.", 404)
    return row


def _revision_record(row: WorkflowRevision) -> RevisionRecord:
    return RevisionRecord(
        **{name: copy.deepcopy(getattr(row, name)) for name in RevisionRecord.__dataclass_fields__}
    )


def _check_revision(row: WorkflowRevision, kernel: ExecutionKernel) -> None:
    nodes = row.definition.get("nodes", [])
    supported = (
        JSON_NODE_TYPES | CONTROL_TYPES if dag_execution(row.definition) else JSON_NODE_TYPES
    )
    if not nodes or any(
        node.get("type") not in supported or node.get("type_version") != "1.0.0" for node in nodes
    ):
        raise JsonTriggerError(
            "JSON_TRIGGER_PROFILE_UNSUPPORTED", "Use a published JSON function workflow."
        )
    try:
        kernel.verify_snapshot(
            row.definition, row.definition_hash, row.execution_hash, row.pinned_dependencies
        )
    except KernelError:
        raise JsonTriggerError(
            "JSON_TRIGGER_PINS_UNAVAILABLE", "Review and republish the current workflow.", 409
        ) from None


def _scope(row: JsonTrigger) -> JsonObject:
    names = (
        "id",
        "workspace_id",
        "owner_user_id",
        "workflow_id",
        "revision",
        "kind",
        "definition_hash",
        "execution_hash",
        "input_schema_hash",
        "inputs",
        "recurrence",
        "token_hash",
        "run_timeout_seconds",
        "max_active_runs",
        "max_artifact_bytes",
        "misfire_grace_seconds",
    )
    return {
        name: str(getattr(row, name))
        if isinstance(getattr(row, name), UUID)
        else getattr(row, name)
        for name in names
    }


def _pins(row: JsonTrigger, revision: WorkflowRevision, kernel: ExecutionKernel) -> None:
    _check_revision(revision, kernel)
    if (
        revision.workspace_id != row.workspace_id
        or revision.definition_hash != row.definition_hash
        or revision.execution_hash != row.execution_hash
        or canonical_hash(revision.definition["input_schema"]) != row.input_schema_hash
        or canonical_hash(_scope(row)) != row.scope_hash
    ):
        raise JsonTriggerError(
            "JSON_TRIGGER_PINS_CHANGED", "Review and recreate this trigger.", 409
        )


def _limits(row: JsonTrigger, current: RunAdmissionLimits) -> RunAdmissionLimits:
    return RunAdmissionLimits(
        min(row.run_timeout_seconds, current.run_timeout_seconds),
        min(row.max_active_runs, current.max_active_runs),
        min(row.max_artifact_bytes, current.max_artifact_bytes),
    )


def _metadata(row: JsonTrigger) -> JsonObject:
    return {
        "state": row.state,
        "state_version": row.state_version,
        "next_due_at": row.next_due_at.isoformat() if row.next_due_at else None,
        "authorized_at": row.authorized_at.isoformat() if row.authorized_at else None,
        "error_code": row.error_code,
        "updated_at": row.updated_at.isoformat(),
    }


def _replayed_record(row: JsonTrigger, command: JsonTriggerCommand) -> JsonTriggerRecord:
    value = command.result
    return replace(
        _record(row),
        state=value["state"],
        state_version=value["state_version"],
        next_due_at=datetime.fromisoformat(value["next_due_at"]) if value["next_due_at"] else None,
        authorized_at=datetime.fromisoformat(value["authorized_at"])
        if value["authorized_at"]
        else None,
        error_code=value["error_code"],
        updated_at=datetime.fromisoformat(value["updated_at"]),
    )


class JsonTriggerRepository:
    def __init__(
        self,
        engine: Engine,
        kernel: ExecutionKernel,
        limits: RunAdmissionLimits | None = None,
    ) -> None:
        self.engine, self.kernel, self.limits = engine, kernel, limits or RunAdmissionLimits()

    @contextmanager
    def _transaction(self, user_id: UUID | None = None) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id=user_id) as session:
            yield session

    def list_triggers(
        self, user_id: UUID, workflow_id: UUID, limit: int = 50
    ) -> list[JsonTriggerRecord]:
        if not 1 <= limit <= 100:
            raise JsonTriggerError("JSON_TRIGGER_PAGE_INVALID", "Use a page size from 1 to 100.")
        with self._transaction(user_id) as session:
            _workflow(session, user_id, workflow_id, edit=False)
            return [
                _record(row)
                for row in session.scalars(
                    select(JsonTrigger)
                    .where(
                        JsonTrigger.workflow_id == workflow_id, JsonTrigger.owner_user_id == user_id
                    )
                    .order_by(JsonTrigger.created_at.desc(), JsonTrigger.id.desc())
                    .limit(limit)
                )
            ]

    def get(self, user_id: UUID, trigger_id: UUID) -> JsonTriggerRecord:
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, trigger_id)
            _builder(session, user_id, row.workspace_id, edit=False)
            return _record(row)

    @staticmethod
    def _owned(
        session: Session, user_id: UUID, trigger_id: UUID, *, lock: bool = False
    ) -> JsonTrigger:
        statement = select(JsonTrigger).where(
            JsonTrigger.id == trigger_id, JsonTrigger.owner_user_id == user_id
        )
        if lock:
            statement = statement.with_for_update(of=JsonTrigger).execution_options(
                populate_existing=True
            )
        row = session.scalar(statement)
        if row is None:
            raise JsonTriggerError("JSON_TRIGGER_NOT_FOUND", "Trigger was not found.", 404)
        return row

    def create(
        self, user_id: UUID, workflow_id: UUID, spec: TriggerSpec, key: str, request_hash: str
    ) -> CreatedTrigger:
        _key(key)
        with self._transaction(user_id) as session:
            workflow = _workflow(session, user_id, workflow_id)
            _lock_workspace(session, workflow.workspace_id)
            workflow = _workflow(session, user_id, workflow_id)
            require_active_workflow(session, workflow_id, workflow.workspace_id)
            existing = session.scalar(
                select(JsonTrigger).where(
                    JsonTrigger.workflow_id == workflow_id,
                    JsonTrigger.owner_user_id == user_id,
                    JsonTrigger.idempotency_key == key,
                )
            )
            if existing is not None:
                _same_request(existing.request_hash, request_hash)
                return CreatedTrigger(_record(existing))
            if (
                session.scalar(
                    select(func.count())
                    .select_from(JsonTrigger)
                    .where(
                        JsonTrigger.workflow_id == workflow_id, JsonTrigger.owner_user_id == user_id
                    )
                )
                or 0
            ) >= 100:
                raise JsonTriggerError(
                    "JSON_TRIGGER_LIMIT", "This workflow has too many triggers.", 409
                )
            published = _published(session, workflow_id, spec.revision)
            _check_revision(published, self.kernel)
            if published.execution_hash != spec.execution_hash:
                raise JsonTriggerError(
                    "JSON_TRIGGER_PINS_CHANGED", "Use the reviewed execution hash.", 409
                )
            if spec.kind == "timer":
                self.kernel.validate_inputs(published.definition, spec.inputs)
            token = secrets.token_urlsafe(32) if spec.kind == "webhook" else None
            now = _now(session)
            row = JsonTrigger(
                id=uuid4(),
                workspace_id=workflow.workspace_id,
                owner_user_id=user_id,
                workflow_id=workflow_id,
                revision=spec.revision,
                name=spec.name,
                kind=spec.kind,
                definition_hash=published.definition_hash,
                execution_hash=published.execution_hash,
                input_schema_hash=canonical_hash(published.definition["input_schema"]),
                inputs=copy.deepcopy(spec.inputs),
                recurrence=copy.deepcopy(spec.recurrence),
                token_hash=hashlib.sha256(token.encode()).hexdigest() if token else None,
                state="DRAFT",
                state_version=1,
                run_timeout_seconds=spec.limits.run_timeout_seconds,
                max_active_runs=spec.limits.max_active_runs,
                max_artifact_bytes=spec.limits.max_artifact_bytes,
                misfire_grace_seconds=spec.misfire_grace_seconds,
                idempotency_key=key,
                request_hash=request_hash,
                created_at=now,
                updated_at=now,
            )
            row.scope_hash = canonical_hash(_scope(row))
            session.add(row)
            session.flush()
            return CreatedTrigger(_record(row), token)

    def transition(
        self,
        user_id: UUID,
        trigger_id: UUID,
        action: Literal["activate", "pause", "revoke"],
        version: int,
        key: str,
        scope_hash: str | None = None,
    ) -> JsonTriggerRecord:
        _key(key)
        request_hash = canonical_hash(
            {"action": action, "version": version, "scope_hash": scope_hash}
        )
        with self._transaction(user_id) as session:
            current = self._owned(session, user_id, trigger_id)
            _lock_workspace(session, current.workspace_id)
            row = self._owned(session, user_id, trigger_id, lock=True)
            _builder(session, user_id, row.workspace_id)
            prior = session.scalar(
                select(JsonTriggerCommand).where(
                    JsonTriggerCommand.trigger_id == trigger_id,
                    JsonTriggerCommand.idempotency_key == key,
                )
            )
            if prior is not None:
                _same_request(prior.request_hash, request_hash)
                return _replayed_record(row, prior)
            if (
                row.state_version != version
                or row.state_version >= 2_147_483_647
                or row.state == "REVOKED"
            ):
                raise JsonTriggerError("JSON_TRIGGER_CONFLICT", "Refresh the current trigger.", 409)
            now = _now(session)
            if action == "activate":
                if scope_hash != row.scope_hash:
                    raise JsonTriggerError(
                        "JSON_TRIGGER_SCOPE_CHANGED", "Review the exact trigger scope.", 409
                    )
                require_active_workflow(session, row.workflow_id, row.workspace_id)
                published = _published(session, row.workflow_id, row.revision)
                _pins(row, published, self.kernel)
                if row.kind == "timer":
                    self.kernel.validate_inputs(published.definition, row.inputs)
                    row.next_due_at = next_occurrences(
                        Recurrence.model_validate(row.recurrence), now, 1
                    )[0]
                row.state, row.authorized_at, row.error_code = "ACTIVE", now, None
            else:
                row.state = "PAUSED" if action == "pause" else "REVOKED"
                row.next_due_at, row.authorized_at, row.error_code = None, None, None
            row.state_version += 1
            row.updated_at = now
            session.flush()
            session.add(
                JsonTriggerCommand(
                    id=uuid4(),
                    workspace_id=row.workspace_id,
                    owner_user_id=user_id,
                    trigger_id=row.id,
                    kind=action,
                    idempotency_key=key,
                    request_hash=request_hash,
                    trigger_version=row.state_version,
                    scope_hash=row.scope_hash,
                    state="APPLIED",
                    result=_metadata(row),
                    created_at=now,
                )
            )
            session.flush()
            return _record(row)

    @staticmethod
    def _webhook_identity(session: Session, trigger_id: UUID, token_hash: str) -> tuple[UUID, UUID]:
        row = session.execute(
            text("SELECT workspace_id,owner_user_id FROM json_trigger_webhook_identity(:id,:hash)"),
            {"id": trigger_id, "hash": token_hash},
        ).one_or_none()
        if row is None:
            raise JsonTriggerError(
                "JSON_TRIGGER_UNAUTHORIZED", "Webhook authority is unavailable.", 401
            )
        return row.workspace_id, row.owner_user_id

    def webhook(
        self, trigger_id: UUID, token: str, inputs: JsonObject, key: str
    ) -> TriggerAdmission:
        _key(key)
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise JsonTriggerError(
                "JSON_TRIGGER_UNAUTHORIZED", "Webhook authority is unavailable.", 401
            )
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        request_hash = trigger_request_hash({"trigger_id": str(trigger_id), "inputs": inputs})
        with self._transaction() as session:
            workspace_id, owner_id = self._webhook_identity(session, trigger_id, token_hash)
            session.execute(
                text(
                    "SELECT set_config('app.user_id',:owner,true), "
                    "set_config('app.workspace_id',:workspace,true)"
                ),
                {"owner": str(owner_id), "workspace": str(workspace_id)},
            )
            _lock_workspace(session, workspace_id)
            row = self._owned(session, owner_id, trigger_id, lock=True)
            if self._webhook_identity(session, trigger_id, token_hash) != (workspace_id, owner_id):
                raise JsonTriggerError(
                    "JSON_TRIGGER_UNAUTHORIZED", "Webhook authority is unavailable.", 401
                )
            _builder(session, owner_id, workspace_id)
            require_active_workflow(session, row.workflow_id, workspace_id)
            prior = session.scalar(
                select(JsonTriggerCommand).where(
                    JsonTriggerCommand.trigger_id == trigger_id,
                    JsonTriggerCommand.idempotency_key == key,
                )
            )
            if prior is not None:
                _same_request(prior.request_hash, request_hash)
                return self._admission_reply(session, prior, replayed=True)
            published = _published(session, row.workflow_id, row.revision)
            _pins(row, published, self.kernel)
            try:
                prepared = prepare_run(
                    _revision_record(published), inputs, self.kernel, _limits(row, self.limits)
                )
            except KernelError:
                raise JsonTriggerError(
                    "JSON_TRIGGER_INPUT_INVALID", "Inputs do not satisfy this revision."
                ) from None
            if prepared.max_attempts != 1 or prepared.artifact_ids:
                raise JsonTriggerError(
                    "JSON_TRIGGER_PROFILE_UNSUPPORTED", "Use bounded JSON-only function execution."
                )
            command = self._command(row, "webhook", key, request_hash, _now(session))
            session.add(command)
            session.flush()
            assert command.run_id is not None
            admitted = admit_prepared_run(
                session,
                owner_id,
                published,
                prepared,
                "json-trigger:" + command.id.hex,
                request_hash,
                run_id=command.run_id,
            )
            command.state = "ADMITTED"
            session.flush()
            return TriggerAdmission(
                admitted.id, admitted.state, admitted.revision, admitted.execution_hash, False
            )

    @staticmethod
    def _command(
        row: JsonTrigger,
        kind: str,
        key: str,
        request_hash: str,
        now: datetime,
        scheduled_for: datetime | None = None,
    ) -> JsonTriggerCommand:
        return JsonTriggerCommand(
            id=uuid4(),
            workspace_id=row.workspace_id,
            owner_user_id=row.owner_user_id,
            trigger_id=row.id,
            kind=kind,
            idempotency_key=key,
            request_hash=request_hash,
            trigger_version=row.state_version,
            scope_hash=row.scope_hash,
            scheduled_for=scheduled_for,
            run_id=uuid4(),
            state="ADMITTING",
            result={},
            created_at=now,
        )

    @staticmethod
    def _admission_reply(
        session: Session, command: JsonTriggerCommand, *, replayed: bool
    ) -> TriggerAdmission:
        run = session.get(Run, command.run_id) if command.run_id else None
        if command.state != "ADMITTED" or run is None:
            raise JsonTriggerError(
                "JSON_TRIGGER_CONFLICT", "This request has no admitted run.", 409
            )
        return TriggerAdmission(run.id, run.state, run.revision, run.execution_hash, replayed)

    def due(self, limit: int) -> list[UUID]:
        verify_scheduler_worker_role(self.engine)
        with transaction(self.engine) as session:
            return list(
                session.scalars(
                    select(JsonTrigger.id)
                    .where(
                        JsonTrigger.kind == "timer",
                        JsonTrigger.state == "ACTIVE",
                        JsonTrigger.next_due_at <= func.clock_timestamp(),
                    )
                    .order_by(JsonTrigger.next_due_at, JsonTrigger.id)
                    .limit(limit)
                )
            )

    @staticmethod
    def _retire(session: Session, row: JsonTrigger, command: JsonTriggerCommand) -> None:
        # Keep inactive configurations invisible to the worker. Its narrow SQL
        # helper performs only the receipt-bound metadata transition.
        retired = session.scalar(
            text("SELECT json_trigger_retire(:id,:version,:receipt)"),
            {"id": row.id, "version": row.state_version, "receipt": command.id},
        )
        if retired is not True:
            raise JsonTriggerError("JSON_TRIGGER_CONFLICT", "Refresh the current trigger.", 409)

    def advance(self, trigger_id: UUID) -> bool:
        verify_scheduler_worker_role(self.engine)
        with transaction(self.engine) as session:
            scope = session.scalar(select(JsonTrigger).where(JsonTrigger.id == trigger_id))
            if scope is None:
                return False
            _lock_workspace(session, scope.workspace_id)
            row = session.scalar(
                select(JsonTrigger)
                .where(
                    JsonTrigger.id == trigger_id,
                    JsonTrigger.kind == "timer",
                    JsonTrigger.state == "ACTIVE",
                )
                .with_for_update(of=JsonTrigger)
                .execution_options(populate_existing=True)
            )
            now = _now(session)
            if row is None or row.next_due_at is None or row.next_due_at > now:
                return False
            original_due = row.next_due_at
            due = due_decision(
                Recurrence.model_validate(row.recurrence),
                original_due,
                now,
                row.misfire_grace_seconds,
            )
            scheduled_for = due.launch_at or original_due
            key = "timer:" + scheduled_for.strftime("%Y%m%dT%H%M%S%fZ")
            request_hash = canonical_hash(
                {"scope_hash": row.scope_hash, "scheduled_for": scheduled_for.isoformat()}
            )
            command = self._command(row, "timer", key, request_hash, now, scheduled_for)
            try:
                _builder(session, row.owner_user_id, row.workspace_id)
                require_active_workflow(session, row.workflow_id, row.workspace_id)
                published = _published(session, row.workflow_id, row.revision)
                _pins(row, published, self.kernel)
            except (JsonTriggerError, KernelError, WorkflowArchivedError) as error:
                command.state, command.run_id = "SKIPPED", None
                command.error_code = getattr(error, "code", "JSON_TRIGGER_AUTHORITY_CHANGED")
                session.add(command)
                session.flush()
                self._retire(session, row, command)
                return True
            session.add(command)
            row.next_due_at, row.updated_at = due.next_due_at, now
            row.error_code = None
            session.flush()
            retirement_error: str | None = None
            try:
                if due.launch_at is None:
                    command.error_code = "JSON_TRIGGER_MISFIRE"
                elif session.scalar(
                    text("SELECT scheduling_workflow_busy(:workspace,:workflow)"),
                    {"workspace": row.workspace_id, "workflow": row.workflow_id},
                ):
                    command.error_code = "JSON_TRIGGER_OVERLAP"
                else:
                    prepared = prepare_run(
                        _revision_record(published),
                        row.inputs,
                        self.kernel,
                        _limits(row, self.limits),
                    )
                    if prepared.max_attempts != 1 or prepared.artifact_ids:
                        raise JsonTriggerError(
                            "JSON_TRIGGER_PROFILE_UNSUPPORTED", "Use JSON-only execution."
                        )
                    try:
                        with session.begin_nested():
                            admit_prepared_run(
                                session,
                                row.owner_user_id,
                                published,
                                prepared,
                                "json-trigger:" + command.id.hex,
                                request_hash,
                                run_id=command.run_id,
                            )
                    except RuntimeCapacityError:
                        command.error_code = "JSON_TRIGGER_CAPACITY"
                    else:
                        command.state = "ADMITTED"
                        session.flush()
                        return True
            except (JsonTriggerError, KernelError, WorkflowArchivedError) as error:
                command.error_code = getattr(error, "code", "JSON_TRIGGER_AUTHORITY_CHANGED")
                retirement_error = command.error_code
            command.state, command.run_id = "SKIPPED", None
            session.flush()
            if retirement_error:
                self._retire(session, row, command)
            else:
                row.error_code = command.error_code
                session.flush()
            return True
