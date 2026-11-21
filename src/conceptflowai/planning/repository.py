"""Actor-private planning acceptance, fenced workers and transactional draft application."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, delete, func, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from conceptflowai.db import RuntimeRoleError, transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.planning.models import (
    PlanningAttempt,
    PlanningBudgetWindow,
    PlanningJob,
    PlanningPayload,
)
from conceptflowai.planning.provider_types import Usage
from conceptflowai.tenancy.models import Membership, User, Workspace
from conceptflowai.workflows.documents import admit_draft, canonical_hash
from conceptflowai.workflows.lifecycle import require_active_workflow
from conceptflowai.workflows.models import Workflow, WorkflowDraft
from conceptflowai.workflows.repository import WorkflowRepository

JsonObject = dict[str, Any]
ApplyCallback = Callable[[UUID, JsonObject | None, JsonObject], JsonObject]
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
KINDS = {"CLARIFICATION", "PROPOSAL", "UNSUPPORTED", "EXPLANATION"}
_HASH = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class PlanningNotFoundError(Exception):
    pass


class PlanningPermissionError(Exception):
    pass


class PlanningConflictError(Exception):
    pass


class PlanningIdempotencyConflict(Exception):
    pass


class PlanningBudgetError(Exception):
    pass


class PlanningInputError(Exception):
    pass


@dataclass(frozen=True)
class PlanningSubmission:
    provider: str
    model: str
    policy_version: str
    prompt_version: str
    prompt_hash: str
    schema_hash: str
    catalog_hash: str
    context_hash: str
    input_metadata: JsonObject = field(repr=False)
    consent_scope: JsonObject = field(repr=False)
    input_payload: JsonObject = field(repr=False)
    target_workflow_id: UUID | None = None
    expected_draft_edit_token: str | None = field(default=None, repr=False)
    parent_job_id: UUID | None = None
    new_workflow_id: UUID | None = None


@dataclass(frozen=True)
class PlanningLimits:
    budget_policy_version: str
    daily_tokens: int = 500_000
    daily_cost_microusd: int | None = 1_000_000
    attempt_tokens: int = 40_000
    attempt_cost_microusd: int | None = 20_000
    max_attempts: int = 3
    timeout_seconds: int = 300
    retention_seconds: int = 86_400


@dataclass(frozen=True)
class PlanningUsage:
    usage: Usage
    cost_microusd: int | None = None
    provider_request_id: str | None = field(default=None, repr=False)
    resolved_model: str | None = None
    usage_final: bool = True


@dataclass(frozen=True)
class PlanningJobRecord:
    id: UUID
    workspace_id: UUID
    actor_user_id: UUID
    workflow_id: UUID
    target_workflow_id: UUID | None
    expected_draft_edit_token: str | None = field(repr=False)
    parent_job_id: UUID | None
    provider: str
    model: str
    policy_version: str
    prompt_version: str
    prompt_hash: str
    schema_hash: str
    catalog_hash: str
    context_hash: str
    input_hash: str
    input_metadata: JsonObject = field(repr=False)
    consent_scope: JsonObject = field(repr=False)
    state: str
    state_version: int
    attempts: int
    max_attempts: int
    timeout_seconds: int
    attempt_tokens: int
    attempt_cost_microusd: int | None
    reserved_tokens: int
    charged_tokens: int
    reserved_cost_microusd: int | None
    charged_cost_microusd: int | None
    usage_anomaly: bool
    result_kind: str | None
    result_hash: str | None
    error_code: str | None
    created_at: datetime
    available_at: datetime
    expires_at: datetime
    retain_until: datetime
    started_at: datetime | None
    finished_at: datetime | None
    applied_at: datetime | None
    applied_workflow_id: UUID | None
    applied_draft_edit_token: str | None = field(repr=False)
    result: JsonObject | None = field(default=None, repr=False)

    preview_source: str | None = field(default=None, repr=False)

    @property
    def cost_mode(self) -> str:
        return "TOKEN_ONLY" if self.attempt_cost_microusd is None else "METERED"


@dataclass(frozen=True)
class PlanningAttemptRecord:
    id: UUID
    job_id: UUID
    number: int
    request_context_hash: str
    state: str
    settlement_state: str
    usage: JsonObject | None = field(repr=False)
    charged_tokens: int
    charged_cost_microusd: int | None
    cost_unknown: bool
    provider_request_id: str | None = field(repr=False)
    error_code: str | None
    started_at: datetime
    dispatched_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class PlanningClaim:
    job: PlanningJobRecord
    attempt_id: UUID
    lease_token: UUID = field(repr=False)
    lease_epoch: int
    input_payload: JsonObject = field(repr=False)
    checkpoint: JsonObject | None = field(default=None, repr=False)


def _record(session: Session, row: PlanningJob, *, result: bool = True) -> PlanningJobRecord:
    stored_result = None
    preview_source = None
    if result:
        # One MVCC statement prevents a new result being paired with an old job state.
        found = session.execute(
            select(
                PlanningJob,
                PlanningPayload.result,
                PlanningPayload.retain_until,
                PlanningPayload.checkpoint["preview_source"].as_string(),
            )
            .outerjoin(PlanningPayload, PlanningPayload.job_id == PlanningJob.id)
            .where(PlanningJob.id == row.id)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if found is None:
            raise PlanningNotFoundError
        row = found[0]
        if found[2] is not None and found[2] > _now(session):
            stored_result = copy.deepcopy(found[1])
            if row.state == "RUNNING":
                preview_source = found[3]
    values = {
        name: copy.deepcopy(getattr(row, name))
        for name in PlanningJobRecord.__dataclass_fields__
        if name not in {"result", "preview_source"}
    }
    return PlanningJobRecord(**values, result=stored_result, preview_source=preview_source)


def _now(session: Session) -> datetime:
    return session.scalar(select(func.clock_timestamp()))  # type: ignore[return-value]


def _bounded(value: JsonObject, maximum: int) -> None:
    try:

        def depth(item: Any, level: int = 0) -> None:
            if level > 32:
                raise ValueError
            if isinstance(item, dict):
                if any(not isinstance(key, str) for key in item):
                    raise ValueError
                for child in item.values():
                    depth(child, level + 1)
            elif isinstance(item, list):
                for child in item:
                    depth(child, level + 1)

        if not isinstance(value, dict):
            raise ValueError
        depth(value)
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        # PostgreSQL JSONB text includes spaces; use that representation for the bound.
        if "\\u0000" in encoded or len(encoded.encode("utf-8")) > maximum:
            raise ValueError
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise PlanningInputError from None


def _role(session: Session, user_id: UUID, workspace_id: UUID, *, edit: bool = False) -> None:
    if not workspace_active(session, workspace_id):
        raise PlanningNotFoundError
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
        raise PlanningNotFoundError
    if edit and role not in {"owner", "admin", "builder"}:
        raise PlanningPermissionError


def verify_planning_worker_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user='conceptflowai_planning_worker' AND session_user=current_user "
                "AND NOT r.rolsuper AND NOT r.rolbypassrls AND NOT r.rolcreatedb "
                "AND NOT r.rolcreaterole AND NOT EXISTS (SELECT 1 FROM pg_roles privileged "
                "WHERE (privileged.rolsuper OR privileged.rolbypassrls OR privileged.oid IN "
                "(SELECT relowner FROM pg_class WHERE relnamespace='public'::regnamespace "
                "AND relkind IN ('r','p'))) AND pg_has_role(current_user,privileged.oid,'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname=current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError("Planning requires the restricted planning worker database role")


def _limits(limits: PlanningLimits) -> None:
    counters = (limits.daily_tokens, limits.attempt_tokens)
    costs = (limits.daily_cost_microusd, limits.attempt_cost_microusd)
    if (
        any(type(value) is not int or not 1 <= value <= 10**12 for value in counters)
        or any(
            value is not None and (type(value) is not int or not 1 <= value <= 10**12)
            for value in costs
        )
        or not 1 <= limits.max_attempts <= 3
        or not 1 <= limits.timeout_seconds <= 900
        or not limits.timeout_seconds <= limits.retention_seconds <= 30 * 86_400
        or not 1 <= len(limits.budget_policy_version) <= 100
        or (limits.attempt_cost_microusd is not None and limits.daily_cost_microusd is None)
    ):
        raise PlanningInputError


def _locked(session: Session, row: PlanningJob) -> tuple[PlanningJob, PlanningBudgetWindow]:
    workspace_active(session, row.workspace_id, lock=True)
    window = session.scalar(
        select(PlanningBudgetWindow)
        .where(
            PlanningBudgetWindow.workspace_id == row.workspace_id,
            PlanningBudgetWindow.day == row.budget_day,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    locked = session.scalar(
        select(PlanningJob)
        .where(PlanningJob.id == row.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if window is None or locked is None:
        raise PlanningNotFoundError
    return locked, window


def _attempt(session: Session, row: PlanningJob, token: UUID) -> PlanningAttempt | None:
    return session.scalar(
        select(PlanningAttempt)
        .where(
            PlanningAttempt.job_id == row.id,
            PlanningAttempt.lease_token == token,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _settle(
    row: PlanningJob,
    window: PlanningBudgetWindow,
    attempt: PlanningAttempt,
    receipt: PlanningUsage | None,
) -> None:
    if receipt is None and attempt.settlement_state != "RESERVED":
        return
    usage: JsonObject | None = None
    cost = receipt.cost_microusd if receipt else None
    if receipt is not None:
        usage = {name: getattr(receipt.usage, name) for name in Usage.__dataclass_fields__}
        values = [*usage.values(), cost]
        if any(
            value is not None and (type(value) is not int or not 0 <= value <= 10**12)
            for value in values
        ):
            raise PlanningInputError
        if (
            receipt.provider_request_id is not None
            and not 1 <= len(receipt.provider_request_id) <= 255
        ):
            raise PlanningInputError
    if receipt is not None and receipt.resolved_model is not None:
        if not 1 <= len(receipt.resolved_model) <= 200:
            raise PlanningInputError
        assert usage is not None
        usage["resolved_model"] = receipt.resolved_model
    if usage is not None and receipt is not None:
        usage["usage_final"] = receipt.usage_final
    sent = attempt.dispatched_at is not None
    complete = bool(receipt and receipt.usage_final and receipt.usage.complete)
    if receipt is not None and not sent:
        raise PlanningConflictError
    known_tokens = int((usage or {}).get("total_tokens") or 0)
    known_tokens = max(
        known_tokens,
        int((usage or {}).get("input_tokens") or 0) + int((usage or {}).get("output_tokens") or 0),
    )
    tokens = known_tokens if complete or not sent else max(row.attempt_tokens, known_tokens)
    cost_unknown = sent and (cost is None or not receipt or not receipt.usage_final)
    charged_cost = cost if cost is not None else row.attempt_cost_microusd if sent else 0
    if (
        sent
        and receipt is not None
        and not receipt.usage_final
        and row.attempt_cost_microusd is not None
    ):
        charged_cost = max(row.attempt_cost_microusd, charged_cost or 0)
    settlement = (
        "KNOWN"
        if not sent or (complete and (row.attempt_cost_microusd is None or cost is not None))
        else "UNKNOWN"
    )
    if attempt.settlement_state == "KNOWN":
        if (attempt.usage, attempt.charged_cost_microusd, attempt.provider_request_id) != (
            usage,
            charged_cost,
            receipt.provider_request_id if receipt else None,
        ):
            raise PlanningConflictError
        return
    if attempt.settlement_state == "RESERVED":
        row.reserved_tokens -= row.attempt_tokens
        window.reserved_tokens -= row.attempt_tokens
        if row.attempt_cost_microusd is not None:
            assert row.reserved_cost_microusd is not None
            row.reserved_cost_microusd -= row.attempt_cost_microusd
            window.reserved_cost_microusd -= row.attempt_cost_microusd
    window.charged_tokens += tokens - attempt.charged_tokens
    row.charged_tokens += tokens - attempt.charged_tokens
    window.charged_cost_microusd += (charged_cost or 0) - (attempt.charged_cost_microusd or 0)
    if row.charged_cost_microusd is not None:
        row.charged_cost_microusd += (charged_cost or 0) - (attempt.charged_cost_microusd or 0)
    window.unknown_cost_attempts += int(cost_unknown) - int(attempt.cost_unknown)
    attempt.usage = copy.deepcopy(usage)
    attempt.charged_tokens = tokens
    attempt.charged_cost_microusd = charged_cost
    attempt.cost_unknown = cost_unknown
    attempt.settlement_state = settlement
    if receipt is not None:
        attempt.provider_request_id = receipt.provider_request_id
    if known_tokens > row.attempt_tokens or (
        cost is not None
        and row.attempt_cost_microusd is not None
        and cost > row.attempt_cost_microusd
    ):
        row.usage_anomaly = True
        window.blocked = True


def _finish(
    session: Session,
    row: PlanningJob,
    window: PlanningBudgetWindow,
    state: str,
    error_code: str | None,
    now: datetime,
) -> None:
    if row.lease_token is not None:
        attempt = _attempt(session, row, row.lease_token)
        if attempt is not None:
            _settle(row, window, attempt, None)
            attempt.state = state
            attempt.error_code = error_code
            attempt.finished_at = now
    window.reserved_tokens -= row.reserved_tokens
    row.reserved_tokens = 0
    window.reserved_cost_microusd -= row.reserved_cost_microusd or 0
    if row.reserved_cost_microusd is not None:
        row.reserved_cost_microusd = 0
    row.state, row.error_code, row.finished_at = state, error_code, now
    row.state_version += 1
    row.lease_token = row.lease_expires_at = row.hard_deadline_at = None


class PlanningRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self, user_id: UUID, workspace_id: UUID | None = None) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            yield session

    @staticmethod
    def _owned(session: Session, user_id: UUID, job_id: UUID) -> PlanningJob:
        row = session.scalar(
            select(PlanningJob).where(
                PlanningJob.id == job_id,
                PlanningJob.actor_user_id == user_id,
            )
        )
        if row is None:
            raise PlanningNotFoundError
        _role(session, user_id, row.workspace_id)
        return row

    def replay(
        self,
        user_id: UUID,
        workspace_id: UUID,
        idempotency_key: str,
        request_hash: str,
    ) -> PlanningJobRecord | None:
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id, edit=True)
            row = session.scalar(
                select(PlanningJob).where(
                    PlanningJob.workspace_id == workspace_id,
                    PlanningJob.actor_user_id == user_id,
                    PlanningJob.idempotency_key == idempotency_key,
                )
            )
            if row is None:
                return None
            if row.request_hash != request_hash:
                raise PlanningIdempotencyConflict
            return _record(session, row)

    def accept(
        self,
        user_id: UUID,
        workspace_id: UUID,
        idempotency_key: str,
        request_hash: str,
        submission: PlanningSubmission,
        limits: PlanningLimits,
    ) -> PlanningJobRecord:
        _limits(limits)
        _bounded(submission.input_payload, 262_144)
        _bounded(submission.input_metadata, 16_384)
        _bounded(submission.consent_scope, 16_384)
        if not 1 <= len(idempotency_key) <= 128 or any(
            not _HASH.fullmatch(value)
            for value in (
                request_hash,
                submission.prompt_hash,
                submission.schema_hash,
                submission.catalog_hash,
                submission.context_hash,
            )
        ):
            raise PlanningInputError
        if any(
            not isinstance(value, str) or not 1 <= len(value) <= maximum
            for value, maximum in (
                (submission.provider, 100),
                (submission.model, 200),
                (submission.policy_version, 100),
                (submission.prompt_version, 100),
            )
        ):
            raise PlanningInputError
        if (submission.target_workflow_id is None) != (
            submission.expected_draft_edit_token is None
        ):
            raise PlanningInputError
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id, edit=True)
            # Archive uses the exclusive workspace key. Acquire its shared side
            # before budget/job/workflow locks, including on an idempotent replay.
            workspace_active(session, workspace_id, lock=True)
            now = _now(session)
            session.execute(
                insert(PlanningBudgetWindow)
                .values(
                    workspace_id=workspace_id,
                    day=now.astimezone(UTC).date(),
                    policy_version=limits.budget_policy_version,
                    token_limit=limits.daily_tokens,
                    cost_limit_microusd=limits.daily_cost_microusd,
                )
                .on_conflict_do_nothing()
            )
            window = session.scalar(
                select(PlanningBudgetWindow)
                .where(
                    PlanningBudgetWindow.workspace_id == workspace_id,
                    PlanningBudgetWindow.day == now.astimezone(UTC).date(),
                )
                .with_for_update()
            )
            assert window is not None
            existing = session.scalar(
                select(PlanningJob).where(
                    PlanningJob.workspace_id == workspace_id,
                    PlanningJob.actor_user_id == user_id,
                    PlanningJob.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise PlanningIdempotencyConflict
                return _record(session, existing)
            if submission.target_workflow_id is not None:
                workflow = WorkflowRepository._find(session, user_id, submission.target_workflow_id)
                if workflow.workspace_id != workspace_id:
                    raise PlanningNotFoundError
                require_active_workflow(session, workflow.id, workspace_id)
            if (window.policy_version, window.token_limit, window.cost_limit_microusd) != (
                limits.budget_policy_version,
                limits.daily_tokens,
                limits.daily_cost_microusd,
            ):
                raise PlanningBudgetError
            tokens = limits.attempt_tokens * limits.max_attempts
            cost = (
                limits.attempt_cost_microusd * limits.max_attempts
                if limits.attempt_cost_microusd is not None
                else None
            )
            if (
                window.blocked
                or session.scalar(
                    select(PlanningBudgetWindow.workspace_id)
                    .where(
                        PlanningBudgetWindow.workspace_id == workspace_id,
                        PlanningBudgetWindow.blocked.is_(True),
                    )
                    .limit(1)
                )
                is not None
                or window.reserved_tokens + window.charged_tokens + tokens > window.token_limit
                or (
                    cost is not None
                    and window.cost_limit_microusd is not None
                    and window.reserved_cost_microusd + window.charged_cost_microusd + cost
                    > window.cost_limit_microusd
                )
            ):
                raise PlanningBudgetError
            workflow_id = submission.target_workflow_id or submission.new_workflow_id or uuid4()
            if submission.target_workflow_id is not None:
                workflow = WorkflowRepository._find(session, user_id, workflow_id, lock=True)
                if workflow.workspace_id != workspace_id:
                    raise PlanningNotFoundError
                draft = WorkflowRepository._find_draft(session, workflow)
                if draft.draft_edit_token != submission.expected_draft_edit_token:
                    raise PlanningConflictError
            if submission.parent_job_id is not None:
                parent = self._owned(session, user_id, submission.parent_job_id)
                if (
                    parent.workspace_id != workspace_id
                    or parent.state != "SUCCEEDED"
                    or parent.result_kind != "CLARIFICATION"
                ):
                    raise PlanningConflictError
            row = PlanningJob(
                id=uuid4(),
                workspace_id=workspace_id,
                actor_user_id=user_id,
                budget_day=now.astimezone(UTC).date(),
                workflow_id=workflow_id,
                target_workflow_id=submission.target_workflow_id,
                expected_draft_edit_token=submission.expected_draft_edit_token,
                parent_job_id=submission.parent_job_id,
                provider=submission.provider,
                model=submission.model,
                policy_version=submission.policy_version,
                prompt_version=submission.prompt_version,
                prompt_hash=submission.prompt_hash,
                schema_hash=submission.schema_hash,
                catalog_hash=submission.catalog_hash,
                context_hash=submission.context_hash,
                input_hash=canonical_hash(submission.input_payload),
                input_metadata=copy.deepcopy(submission.input_metadata),
                consent_scope=copy.deepcopy(submission.consent_scope),
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                max_attempts=limits.max_attempts,
                timeout_seconds=limits.timeout_seconds,
                attempt_tokens=limits.attempt_tokens,
                attempt_cost_microusd=limits.attempt_cost_microusd,
                reserved_tokens=tokens,
                reserved_cost_microusd=cost,
                charged_cost_microusd=0 if cost is not None else None,
                created_at=now,
                available_at=now,
                expires_at=now + timedelta(seconds=limits.timeout_seconds),
                retain_until=now + timedelta(seconds=limits.retention_seconds),
            )
            window.reserved_tokens += tokens
            window.reserved_cost_microusd += cost or 0
            session.add(row)
            session.flush()
            session.add(
                PlanningPayload(
                    job_id=row.id,
                    workspace_id=workspace_id,
                    input_payload=copy.deepcopy(submission.input_payload),
                    retain_until=row.retain_until,
                )
            )
            session.flush()
            return _record(session, row)

    def get(self, user_id: UUID, job_id: UUID) -> PlanningJobRecord:
        with self._transaction(user_id) as session:
            return _record(session, self._owned(session, user_id, job_id))

    def list_jobs(
        self, user_id: UUID, workspace_id: UUID, limit: int = 50, before: UUID | None = None
    ) -> list[PlanningJobRecord]:
        if not 1 <= limit <= 100:
            raise PlanningInputError
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id)
            statement = select(PlanningJob).where(
                PlanningJob.workspace_id == workspace_id, PlanningJob.actor_user_id == user_id
            )
            if before is not None:
                anchor = session.scalar(statement.where(PlanningJob.id == before))
                if anchor is None:
                    raise PlanningNotFoundError
                statement = statement.where(
                    tuple_(PlanningJob.created_at, PlanningJob.id)
                    < tuple_(anchor.created_at, anchor.id)
                )
            return [
                _record(session, row, result=False)
                for row in session.scalars(
                    statement.order_by(PlanningJob.created_at.desc(), PlanningJob.id.desc()).limit(
                        limit
                    )
                )
            ]

    def input_payload(self, user_id: UUID, job_id: UUID) -> JsonObject:
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, job_id)
            payload = session.get(PlanningPayload, row.id)
            if payload is None or payload.retain_until <= _now(session):
                raise PlanningNotFoundError
            return copy.deepcopy(payload.input_payload)

    def attempts(self, user_id: UUID, job_id: UUID) -> list[PlanningAttemptRecord]:
        with self._transaction(user_id) as session:
            self._owned(session, user_id, job_id)
            return [
                PlanningAttemptRecord(
                    **{
                        name: copy.deepcopy(getattr(row, name))
                        for name in PlanningAttemptRecord.__dataclass_fields__
                    }
                )
                for row in session.scalars(
                    select(PlanningAttempt)
                    .where(PlanningAttempt.job_id == job_id)
                    .order_by(PlanningAttempt.number)
                )
            ]

    def cancel(self, user_id: UUID, job_id: UUID, expected_state_version: int) -> PlanningJobRecord:
        with self._transaction(user_id) as session:
            row, window = _locked(session, self._owned(session, user_id, job_id))
            if row.state_version != expected_state_version:
                raise PlanningConflictError
            if row.state not in TERMINAL:
                _finish(session, row, window, "CANCELLED", None, _now(session))
                session.flush()
            return _record(session, row)

    def apply_proposal(
        self,
        user_id: UUID,
        job_id: UUID,
        expected_state_version: int,
        expected_result_hash: str,
        prepare: ApplyCallback,
    ) -> PlanningJobRecord:
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, job_id)
            _role(session, user_id, row.workspace_id, edit=True)
            row, _ = _locked(session, row)
            if (
                row.result_hash != expected_result_hash
                or row.state != "SUCCEEDED"
                or row.result_kind != "PROPOSAL"
                or row.usage_anomaly
            ):
                raise PlanningConflictError
            if row.applied_at is not None:
                return _record(session, row)
            if row.state_version != expected_state_version:
                raise PlanningConflictError
            payload = session.get(PlanningPayload, row.id)
            if payload is None or payload.result is None or payload.retain_until <= _now(session):
                raise PlanningNotFoundError
            if canonical_hash(payload.result) != row.result_hash:
                raise PlanningConflictError
            workflow = None
            draft = None
            if row.target_workflow_id is not None:
                workflow = WorkflowRepository._find(session, user_id, row.workflow_id, lock=True)
                require_active_workflow(session, workflow.id, row.workspace_id)
                draft = WorkflowRepository._find_draft(session, workflow)
                if draft.draft_edit_token != row.expected_draft_edit_token:
                    raise PlanningConflictError
            definition = admit_draft(
                prepare(
                    row.workflow_id,
                    copy.deepcopy(draft.definition) if draft else None,
                    copy.deepcopy(payload.result),
                ),
                row.workflow_id,
            )
            now, token = _now(session), str(uuid4())
            if workflow is None:
                session.add(
                    Workflow(
                        id=row.workflow_id,
                        workspace_id=row.workspace_id,
                        owner_user_id=user_id,
                        name=definition["name"],
                        description=definition["description"],
                        idempotency_key="planning:" + row.id.hex,
                        request_hash=row.result_hash,
                    )
                )
                session.flush()
                session.add(
                    WorkflowDraft(
                        workflow_id=row.workflow_id,
                        workspace_id=row.workspace_id,
                        definition=definition,
                        draft_edit_token=token,
                        last_editor_user_id=user_id,
                        updated_at=now,
                    )
                )
            else:
                assert draft is not None
                workflow.name, workflow.description, workflow.updated_at = (
                    definition["name"],
                    definition["description"],
                    now,
                )
                draft.definition, draft.draft_edit_token = definition, token
                draft.last_editor_user_id, draft.updated_at = user_id, now
            row.applied_at, row.applied_workflow_id, row.applied_draft_edit_token = (
                now,
                row.workflow_id,
                token,
            )
            row.state_version += 1
            session.flush()
            return _record(session, row)


class PlanningJobs:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_planning_worker_role(self.engine)
        with transaction(self.engine) as session:
            yield session

    @staticmethod
    def _authorized(session: Session, row: PlanningJob) -> bool:
        try:
            _role(session, row.actor_user_id, row.workspace_id, edit=True)
        except (PlanningNotFoundError, PlanningPermissionError):
            return False
        return True

    @staticmethod
    def _valid(session: Session, row: PlanningJob, token: UUID, now: datetime) -> bool:
        return bool(
            row.state == "RUNNING"
            and row.lease_token == token
            and row.lease_expires_at
            and row.lease_expires_at > now
            and row.hard_deadline_at
            and row.hard_deadline_at > now
            and row.expires_at > now
            and PlanningJobs._authorized(session, row)
        )

    def claim(self, worker_id: str, lease_seconds: int = 30) -> PlanningClaim | None:
        if not 1 <= len(worker_id) <= 100 or not 1 <= lease_seconds <= 120:
            raise PlanningInputError
        with self._transaction() as session:
            now = _now(session)
            candidates = session.scalars(
                select(PlanningJob)
                .where(
                    PlanningJob.state == "QUEUED",
                    PlanningJob.available_at <= now,
                )
                .order_by(PlanningJob.available_at, PlanningJob.created_at, PlanningJob.id)
                .limit(100)
            ).all()
            # Shared ordering prevents lock cycles across workspaces and budget days.
            for candidate in sorted(
                candidates, key=lambda item: (item.workspace_id, item.budget_day, item.id)
            ):
                row, window = _locked(session, candidate)
                if row.state != "QUEUED" or row.available_at > now:
                    continue
                if not self._authorized(session, row):
                    _finish(session, row, window, "FAILED", "PLANNING_AUTHORIZATION_REVOKED", now)
                    continue
                payload = session.get(PlanningPayload, row.id)
                if row.expires_at <= now or payload is None or payload.retain_until <= now:
                    _finish(session, row, window, "FAILED", "PLANNING_EXPIRED", now)
                    continue
                if row.attempts >= row.max_attempts or row.usage_anomaly:
                    _finish(session, row, window, "FAILED", "PLANNING_ATTEMPTS_EXHAUSTED", now)
                    continue
                if payload.checkpoint and "preview_source" in payload.checkpoint:
                    payload.checkpoint = {
                        k: v for k, v in payload.checkpoint.items() if k != "preview_source"
                    }
                token = uuid4()
                row.state, row.lease_token = "RUNNING", token
                row.state_version += 1
                row.attempts += 1
                row.lease_epoch += 1
                row.hard_deadline_at = min(
                    row.expires_at, now + timedelta(seconds=row.timeout_seconds)
                )
                row.lease_expires_at = min(
                    row.hard_deadline_at, now + timedelta(seconds=lease_seconds)
                )
                row.started_at = row.started_at or now
                attempt = PlanningAttempt(
                    id=uuid4(),
                    workspace_id=row.workspace_id,
                    job_id=row.id,
                    number=row.attempts,
                    lease_epoch=row.lease_epoch,
                    lease_token=token,
                    worker_id=worker_id,
                    started_at=now,
                    request_context_hash=canonical_hash(
                        {"input": payload.input_payload, "checkpoint": payload.checkpoint}
                    ),
                )
                session.add(attempt)
                session.flush()
                return PlanningClaim(
                    _record(session, row, result=False),
                    attempt.id,
                    token,
                    row.lease_epoch,
                    copy.deepcopy(payload.input_payload),
                    copy.deepcopy(payload.checkpoint),
                )
            return None

    def heartbeat(self, job_id: UUID, lease_token: UUID, lease_seconds: int = 30) -> bool:
        if not 1 <= lease_seconds <= 120:
            raise PlanningInputError
        with self._transaction() as session:
            row = session.get(PlanningJob, job_id)
            if row is None:
                return False
            row, _ = _locked(session, row)
            now = _now(session)
            if not self._valid(session, row, lease_token, now):
                return False
            assert row.hard_deadline_at is not None
            row.lease_expires_at = min(row.hard_deadline_at, now + timedelta(seconds=lease_seconds))
            return True

    def preview(self, job_id: UUID, lease_token: UUID, source: str) -> bool:
        with self._transaction() as session:
            row = session.get(PlanningJob, job_id)
            if row is None:
                return False
            row, _ = _locked(session, row)
            now = _now(session)
            if not self._valid(session, row, lease_token, now):
                return False
            payload = session.get(PlanningPayload, row.id)
            if payload is None or payload.retain_until <= now:
                return False
            payload.checkpoint = {**(payload.checkpoint or {}), "preview_source": source}
            return True

    def mark_dispatched(self, job_id: UUID, lease_token: UUID) -> bool:
        with self._transaction() as session:
            row = session.get(PlanningJob, job_id)
            if row is None:
                return False
            row, _ = _locked(session, row)
            now = _now(session)
            if not self._valid(session, row, lease_token, now):
                return False
            attempt = _attempt(session, row, lease_token)
            if attempt is None:
                return False
            attempt.dispatched_at = attempt.dispatched_at or now
            return True

    def complete(
        self,
        job_id: UUID,
        lease_token: UUID,
        result_kind: str,
        result: JsonObject,
        usage: PlanningUsage | None = None,
    ) -> bool:
        _bounded(result, 1_048_576)
        kind = result_kind.upper()
        if kind not in KINDS:
            raise PlanningInputError
        with self._transaction() as session:
            row = session.get(PlanningJob, job_id)
            if row is None:
                return False
            row, window = _locked(session, row)
            attempt = _attempt(session, row, lease_token)
            if attempt is None:
                return False
            _settle(row, window, attempt, usage)
            now = _now(session)
            if row.usage_anomaly and (
                row.state not in TERMINAL or (row.state == "SUCCEEDED" and row.applied_at is None)
            ):
                _finish(session, row, window, "FAILED", "PLANNING_USAGE_EXCEEDED", now)
                return False
            if not self._valid(session, row, lease_token, now):
                return False
            payload = session.get(PlanningPayload, row.id)
            if payload is None or payload.retain_until <= now:
                _finish(session, row, window, "FAILED", "PLANNING_EXPIRED", now)
                return False
            payload.result = copy.deepcopy(result)
            row.result_kind, row.result_hash = kind, canonical_hash(result)
            _finish(session, row, window, "SUCCEEDED", None, now)
            return True

    def fail(
        self,
        job_id: UUID,
        lease_token: UUID,
        error_code: str,
        *,
        retryable: bool = False,
        retry_after_seconds: int = 0,
        usage: PlanningUsage | None = None,
        checkpoint: JsonObject | None = None,
    ) -> bool:
        if checkpoint is not None:
            _bounded(checkpoint, 262_144)
        if not _CODE.fullmatch(error_code) or not 0 <= retry_after_seconds <= 300:
            raise PlanningInputError
        with self._transaction() as session:
            row = session.get(PlanningJob, job_id)
            if row is None:
                return False
            row, window = _locked(session, row)
            attempt = _attempt(session, row, lease_token)
            if attempt is None:
                return False
            _settle(row, window, attempt, usage)
            now = _now(session)
            if row.usage_anomaly and (
                row.state not in TERMINAL or (row.state == "SUCCEEDED" and row.applied_at is None)
            ):
                _finish(session, row, window, "FAILED", "PLANNING_USAGE_EXCEEDED", now)
                return False
            if not self._valid(session, row, lease_token, now):
                return False
            attempt.state, attempt.error_code, attempt.finished_at = "FAILED", error_code, now
            delay = max(1, retry_after_seconds or 2 ** (row.attempts - 1))
            if (
                retryable
                and row.attempts < row.max_attempts
                and now + timedelta(seconds=delay) < row.expires_at
            ):
                if checkpoint is not None:
                    payload = session.get(PlanningPayload, row.id)
                    if payload is None:
                        raise PlanningNotFoundError
                    payload.checkpoint = copy.deepcopy(checkpoint)
                row.state, row.available_at = "QUEUED", now + timedelta(seconds=delay)
                row.state_version += 1
                row.lease_token = row.lease_expires_at = row.hard_deadline_at = None
            else:
                _finish(session, row, window, "FAILED", error_code, now)
            return True

    def settle_usage(self, attempt_id: UUID, lease_token: UUID, usage: PlanningUsage) -> bool:
        with self._transaction() as session:
            attempt = session.get(PlanningAttempt, attempt_id)
            if attempt is None or attempt.lease_token != lease_token:
                return False
            row = session.get(PlanningJob, attempt.job_id)
            assert row is not None
            row, window = _locked(session, row)
            attempt = _attempt(session, row, lease_token)
            assert attempt is not None
            _settle(row, window, attempt, usage)
            if row.usage_anomaly and (
                row.state not in TERMINAL or (row.state == "SUCCEEDED" and row.applied_at is None)
            ):
                _finish(session, row, window, "FAILED", "PLANNING_USAGE_EXCEEDED", _now(session))
            return True

    def reap(self, limit: int = 100) -> int:
        if not 1 <= limit <= 1000:
            raise PlanningInputError
        count = 0
        with self._transaction() as session:
            now = _now(session)
            candidates = session.scalars(
                select(PlanningJob)
                .where(
                    PlanningJob.state.in_({"QUEUED", "RUNNING"}),
                    or_(
                        ~select(Workspace.id)
                        .where(
                            Workspace.id == PlanningJob.workspace_id,
                            Workspace.lifecycle_state == "ACTIVE",
                        )
                        .exists(),
                        PlanningJob.expires_at <= now,
                        PlanningJob.lease_expires_at <= now,
                        ~select(Membership.user_id)
                        .join(User, User.id == Membership.user_id)
                        .where(
                            Membership.workspace_id == PlanningJob.workspace_id,
                            Membership.user_id == PlanningJob.actor_user_id,
                            User.active.is_(True),
                            Membership.role.in_({"owner", "admin", "builder"}),
                        )
                        .exists(),
                    ),
                )
                .order_by(PlanningJob.created_at, PlanningJob.id)
                .limit(limit)
            ).all()
            # Shared ordering prevents lock cycles across workspaces and budget days.
            for candidate in sorted(
                candidates, key=lambda item: (item.workspace_id, item.budget_day, item.id)
            ):
                row, window = _locked(session, candidate)
                if row.state in TERMINAL:
                    continue
                if not self._authorized(session, row):
                    _finish(session, row, window, "FAILED", "PLANNING_AUTHORIZATION_REVOKED", now)
                elif row.expires_at <= now:
                    _finish(session, row, window, "FAILED", "PLANNING_EXPIRED", now)
                elif (
                    row.state == "RUNNING" and row.lease_expires_at and row.lease_expires_at <= now
                ):
                    assert row.lease_token is not None
                    attempt = _attempt(session, row, row.lease_token)
                    assert attempt is not None
                    _settle(row, window, attempt, None)
                    attempt.state, attempt.error_code, attempt.finished_at = (
                        "EXPIRED",
                        "PLANNING_LEASE_EXPIRED",
                        now,
                    )
                    if row.attempts >= row.max_attempts or row.usage_anomaly:
                        _finish(session, row, window, "FAILED", "PLANNING_ATTEMPTS_EXHAUSTED", now)
                    else:
                        row.state, row.available_at = "QUEUED", now
                        row.state_version += 1
                        row.lease_token = row.lease_expires_at = row.hard_deadline_at = None
                else:
                    continue
                count += 1
        return count

    def purge_payloads(self, limit: int = 100) -> int:
        if not 1 <= limit <= 1000:
            raise PlanningInputError
        with self._transaction() as session:
            ids = session.scalars(
                select(PlanningPayload.job_id)
                .where(
                    PlanningPayload.retain_until <= _now(session),
                )
                .order_by(PlanningPayload.retain_until)
                .limit(limit)
                .with_for_update(skip_locked=True)
            ).all()
            if ids:
                session.execute(delete(PlanningPayload).where(PlanningPayload.job_id.in_(ids)))
            return len(ids)
