"""Private post-run delivery approval and fenced effect persistence."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from conceptflowai.artifacts.models import Artifact
from conceptflowai.db import RuntimeRoleError, transaction, verify_runtime_role
from conceptflowai.delivery.mail_types import DeliveryReceipt
from conceptflowai.delivery.models import (
    DeliveryApproval,
    DeliveryAttempt,
    DeliveryEffect,
    DeliveryEvent,
    DeliveryQuotaWindow,
    DeliveryRecipientBinding,
    DeliveryStandingAuthorization,
    DeliveryWorkspaceQuotaWindow,
)
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.models import Run
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.lifecycle import require_active_workflow
from conceptflowai.workflows.models import WorkflowRevision

JsonObject = dict[str, Any]
SEND_ROLES = {"owner", "admin", "builder", "operator"}
BUILD_ROLES = {"owner", "admin", "builder"}
LOGICAL_ACTION = "report-link-v1"
_HASH = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class DeliveryNotFoundError(Exception):
    pass


class DeliveryPermissionError(Exception):
    pass


class DeliveryConflictError(Exception):
    pass


class DeliveryIdempotencyConflict(Exception):
    pass


class DeliveryQuotaError(Exception):
    pass


class DeliveryInputError(Exception):
    pass


@dataclass(frozen=True)
class DeliverySender:
    provider: str
    identity_hash: str
    sender: str = field(repr=False)
    template_version: str = "report-link-v1"


@dataclass(frozen=True)
class DeliveryLimits:
    quota_policy_version: str = "report-delivery-v1"
    daily_sends: int = 10
    workspace_daily_sends: int = 20
    max_pending: int = 10
    max_attempts: int = 3
    approval_seconds: int = 86_400
    effect_seconds: int = 86_400
    attempt_timeout_seconds: int = 60


@dataclass(frozen=True)
class DeliveryContext:
    effect_id: UUID
    workspace_id: UUID
    actor_user_id: UUID
    run_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    artifact_id: UUID
    artifact_sha256: str
    artifact_version_id: str = field(repr=False)
    artifact_expires_at: datetime
    recipient: str = field(repr=False)
    recipient_binding_id: UUID
    sender: DeliverySender
    message_id: str
    created_at: datetime


RenderDelivery = Callable[[DeliveryContext], JsonObject]


@dataclass(frozen=True)
class RecipientBindingRecord:
    id: UUID
    workspace_id: UUID
    actor_user_id: UUID
    address: str = field(repr=False)
    address_hash: str
    verified_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True)
class StandingAuthorizationRecord:
    id: UUID
    workspace_id: UUID
    actor_user_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    recipient_binding_id: UUID
    sender_identity_hash: str
    sender: str = field(repr=False)
    provider: str
    recipient: str = field(repr=False)
    template_version: str
    scope_hash: str
    daily_limit: int
    max_uses: int
    used_count: int
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    state_version: int


@dataclass(frozen=True)
class DeliveryEffectRecord:
    id: UUID
    workspace_id: UUID
    actor_user_id: UUID
    run_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    artifact_id: UUID
    artifact_sha256: str
    artifact_expires_at: datetime
    recipient_binding_id: UUID
    provider: str
    sender_identity_hash: str
    template_version: str
    standing_authorization_id: UUID | None
    effect_key: str
    payload_hash: str
    payload: JsonObject = field(repr=False)
    state: str
    state_version: int
    attempts: int
    max_attempts: int
    attempt_timeout_seconds: int
    cancel_requested: bool
    reconcile_requested: bool
    reconciliation_attempts: int
    error_code: str | None
    approval_expires_at: datetime
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class DeliveryAttemptRecord:
    id: UUID
    effect_id: UUID
    number: int
    kind: str
    state: str
    provider_message_id: str | None = field(repr=False)
    provider_request_id: str | None = field(repr=False)
    receipt: JsonObject | None = field(repr=False)
    started_at: datetime
    dispatch_started_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True)
class DeliveryEventRecord:
    sequence: int
    event_type: str
    state: str
    error_code: str | None
    created_at: datetime


@dataclass(frozen=True)
class DeliveryClaim:
    effect: DeliveryEffectRecord
    attempt_id: UUID
    lease_token: UUID = field(repr=False)
    lease_epoch: int


def _now(session: Session) -> datetime:
    return session.scalar(select(func.clock_timestamp()))  # type: ignore[return-value]


def _bounded(value: JsonObject, limit: int = 65_536) -> None:
    try:
        if not isinstance(value, dict):
            raise ValueError
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode()) > limit or "\\u0000" in encoded:
            raise ValueError
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise DeliveryInputError from None


def _address(value: str) -> str:
    # Initial sender profiles use ASCII addr-spec only, without display/header syntax.
    if not isinstance(value, str) or not 3 <= len(value) <= 320 or value.count("@") != 1:
        raise DeliveryInputError
    if any(ord(char) <= 32 or ord(char) >= 127 or char in '<>,;:"()[]\\' for char in value):
        raise DeliveryInputError
    local, domain = value.rsplit("@", 1)
    if not local or not domain or any(not part for part in domain.split(".")):
        raise DeliveryInputError
    return local + "@" + domain.lower()


def _role(
    session: Session, user_id: UUID, workspace_id: UUID, *, send: bool = False, build: bool = False
) -> str:
    if not workspace_active(session, workspace_id):
        raise DeliveryNotFoundError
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
        raise DeliveryNotFoundError
    if (send and role not in SEND_ROLES) or (build and role not in BUILD_ROLES):
        raise DeliveryPermissionError
    return role


def _workspace_lock(session: Session, workspace_id: UUID) -> None:
    # All quota, policy and effect mutations acquire the same workspace lock first.
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),
        {"scope": "delivery:" + str(workspace_id)},
    )


def _effect(row: DeliveryEffect) -> DeliveryEffectRecord:
    return DeliveryEffectRecord(
        **{
            name: copy.deepcopy(getattr(row, name))
            for name in DeliveryEffectRecord.__dataclass_fields__
        }
    )


def _standing(session: Session, row: DeliveryStandingAuthorization) -> StandingAuthorizationRecord:
    binding = session.get(DeliveryRecipientBinding, row.recipient_binding_id)
    assert binding is not None
    values = {
        name: copy.deepcopy(getattr(row, name))
        for name in StandingAuthorizationRecord.__dataclass_fields__
        if name != "recipient"
    }
    return StandingAuthorizationRecord(**values, recipient=binding.address)


def _event(session: Session, row: DeliveryEffect, kind: str) -> None:
    number = (
        session.scalar(
            select(func.max(DeliveryEvent.sequence)).where(DeliveryEvent.effect_id == row.id)
        )
        or 0
    ) + 1
    session.add(
        DeliveryEvent(
            workspace_id=row.workspace_id,
            effect_id=row.id,
            sequence=number,
            event_type=kind,
            state=row.state,
            error_code=row.error_code,
        )
    )


def _binding(
    session: Session, user_id: UUID, workspace_id: UUID, now: datetime
) -> DeliveryRecipientBinding:
    user = session.get(User, user_id)
    if user is None or not user.active or not user.email_verified or not user.email:
        raise DeliveryPermissionError
    address = _address(user.email)
    bindings = session.scalars(
        select(DeliveryRecipientBinding).where(
            DeliveryRecipientBinding.workspace_id == workspace_id,
            DeliveryRecipientBinding.actor_user_id == user_id,
            DeliveryRecipientBinding.revoked_at.is_(None),
        )
    ).all()
    selected = None
    for binding in bindings:
        if binding.address == address:
            selected = binding
        else:
            binding.revoked_at = now
    if selected is None:
        selected = DeliveryRecipientBinding(
            id=uuid4(),
            workspace_id=workspace_id,
            actor_user_id=user_id,
            address=address,
            address_hash=canonical_hash({"address": address}),
            verification_source="oidc_verified_claim",
            verified_at=now,
        )
        session.add(selected)
        session.flush()
    return selected


def _validate(sender: DeliverySender, limits: DeliveryLimits, key: str, request_hash: str) -> None:
    if (
        not 1 <= len(key) <= 128
        or not _HASH.fullmatch(request_hash)
        or not _HASH.fullmatch(sender.identity_hash)
    ):
        raise DeliveryInputError
    _address(sender.sender)
    if not 1 <= len(sender.provider) <= 100 or not 1 <= len(sender.template_version) <= 100:
        raise DeliveryInputError
    if not (
        1 <= limits.daily_sends <= 100
        and 1 <= limits.workspace_daily_sends <= 1000
        and 1 <= limits.max_pending <= 100
        and 1 <= limits.max_attempts <= 3
        and 1 <= limits.attempt_timeout_seconds <= 120
        and 1 <= limits.approval_seconds <= limits.effect_seconds <= 86_400
    ):
        raise DeliveryInputError


def _windows(
    session: Session, row: DeliveryEffect, day: date, *, create: bool = True
) -> tuple[DeliveryQuotaWindow, DeliveryWorkspaceQuotaWindow]:
    if create:
        session.execute(
            insert(DeliveryWorkspaceQuotaWindow)
            .values(
                workspace_id=row.workspace_id,
                day=day,
                policy_version=row.quota_policy_version,
                daily_limit=row.workspace_daily_limit,
            )
            .on_conflict_do_nothing()
        )
        session.execute(
            insert(DeliveryQuotaWindow)
            .values(
                workspace_id=row.workspace_id,
                actor_user_id=row.actor_user_id,
                day=day,
                policy_version=row.quota_policy_version,
                daily_limit=row.daily_limit,
            )
            .on_conflict_do_nothing()
        )
    workspace = session.get(DeliveryWorkspaceQuotaWindow, (row.workspace_id, day))
    actor = session.get(DeliveryQuotaWindow, (row.workspace_id, row.actor_user_id, day))
    if actor is None or workspace is None:
        raise DeliveryConflictError
    if create and (
        actor.policy_version != row.quota_policy_version
        or workspace.policy_version != row.quota_policy_version
        or actor.daily_limit != row.daily_limit
        or workspace.daily_limit != row.workspace_daily_limit
    ):
        raise DeliveryQuotaError
    return actor, workspace


def _standing_valid(
    session: Session, row: DeliveryEffect, now: datetime, *, check_role: bool = True
) -> bool:
    if row.standing_authorization_id is None:
        return False
    standing = session.get(DeliveryStandingAuthorization, row.standing_authorization_id)
    if standing is None or standing.revoked_at is not None or standing.expires_at <= now:
        return False
    if check_role:
        try:
            _role(session, row.actor_user_id, row.workspace_id, build=True)
        except (DeliveryNotFoundError, DeliveryPermissionError):
            return False
    return (
        standing.actor_user_id == row.actor_user_id
        and standing.workspace_id == row.workspace_id
        and standing.workflow_id == row.workflow_id
        and standing.revision == row.revision
        and standing.execution_hash == row.execution_hash
        and standing.recipient_binding_id == row.recipient_binding_id
        and standing.sender_identity_hash == row.sender_identity_hash
        and standing.template_version == row.template_version
    )


def _reserve(session: Session, row: DeliveryEffect, now: datetime) -> None:
    day = now.astimezone(UTC).date()
    if row.quota_reserved and row.quota_day == day:
        return
    actor, workspace = _windows(session, row, day)
    if (
        actor.reserved + actor.accepted + actor.indeterminate >= actor.daily_limit
        or workspace.reserved + workspace.accepted + workspace.indeterminate
        >= workspace.daily_limit
    ):
        raise DeliveryQuotaError
    if row.standing_authorization_id is not None:
        standing = session.get(DeliveryStandingAuthorization, row.standing_authorization_id)
        assert standing is not None
        count = (
            session.scalar(
                select(func.count())
                .select_from(DeliveryEffect)
                .where(
                    DeliveryEffect.standing_authorization_id == standing.id,
                    DeliveryEffect.id != row.id,
                    DeliveryEffect.quota_day == day,
                    DeliveryEffect.state.in_({"READY", "DISPATCHING", "ACCEPTED", "INDETERMINATE"}),
                )
            )
            or 0
        )
        if count >= standing.daily_limit:
            raise DeliveryQuotaError
    if row.quota_reserved:
        old_actor, old_workspace = _windows(session, row, row.quota_day, create=False)  # type: ignore[arg-type]
        old_actor.reserved -= 1
        old_workspace.reserved -= 1
    actor.reserved += 1
    workspace.reserved += 1
    row.quota_day, row.quota_reserved = day, True


def _account(session: Session, row: DeliveryEffect, state: str) -> None:
    if row.quota_day is None:
        return
    actor, workspace = _windows(session, row, row.quota_day, create=False)
    for window in (actor, workspace):
        if row.quota_reserved:
            window.reserved -= 1
        elif row.state == "INDETERMINATE" and state != "INDETERMINATE":
            window.indeterminate -= 1
        if state == "ACCEPTED" and row.state != "ACCEPTED":
            window.accepted += 1
        elif state == "INDETERMINATE" and row.state != "INDETERMINATE":
            window.indeterminate += 1
    row.quota_reserved = False


def _clear_lease(row: DeliveryEffect) -> None:
    row.lease_token = row.lease_expires_at = row.hard_deadline_at = None


def _terminal(
    session: Session, row: DeliveryEffect, state: str, code: str | None, now: datetime
) -> None:
    if row.lease_token is not None:
        active = session.scalar(
            select(DeliveryAttempt).where(
                DeliveryAttempt.effect_id == row.id, DeliveryAttempt.lease_token == row.lease_token
            )
        )
        if active is not None and active.state == "RUNNING":
            active.state = (
                "INDETERMINATE"
                if active.kind == "SEND" and active.dispatch_started_at
                else "CANCELLED"
            )
            active.finished_at = now
    _account(session, row, state)
    row.state, row.error_code, row.finished_at = state, code, now
    row.state_version += 1
    _clear_lease(row)
    row.reconcile_requested = False
    _event(session, row, "delivery." + state.lower())


class DeliveryRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self, user_id: UUID, workspace_id: UUID | None = None) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            yield session

    @staticmethod
    def _owned(
        session: Session, user_id: UUID, effect_id: UUID, *, lock: bool = False
    ) -> DeliveryEffect:
        row = session.scalar(
            select(DeliveryEffect).where(
                DeliveryEffect.id == effect_id, DeliveryEffect.actor_user_id == user_id
            )
        )
        if row is None:
            raise DeliveryNotFoundError
        _role(session, user_id, row.workspace_id)
        if lock:
            _workspace_lock(session, row.workspace_id)
            row = session.scalar(
                select(DeliveryEffect)
                .where(DeliveryEffect.id == effect_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if row is None:
                raise DeliveryNotFoundError
        return row

    def replay(
        self, user_id: UUID, workspace_id: UUID, idempotency_key: str, request_hash: str
    ) -> DeliveryEffectRecord | None:
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id, send=True)
            row = session.scalar(
                select(DeliveryEffect).where(
                    DeliveryEffect.workspace_id == workspace_id,
                    DeliveryEffect.actor_user_id == user_id,
                    DeliveryEffect.idempotency_key == idempotency_key,
                )
            )
            if row is None:
                return None
            if row.request_hash != request_hash:
                raise DeliveryIdempotencyConflict
            return _effect(row)

    def prepare(
        self,
        user_id: UUID,
        run_id: UUID,
        idempotency_key: str,
        request_hash: str,
        sender: DeliverySender,
        render: RenderDelivery,
        limits: DeliveryLimits,
        *,
        artifact_id: UUID | None = None,
        standing_id: UUID | None = None,
    ) -> DeliveryEffectRecord:
        _validate(sender, limits, idempotency_key, request_hash)
        with self._transaction(user_id) as session:
            run = session.scalar(
                select(Run).where(Run.id == run_id, Run.initiator_user_id == user_id)
            )
            if run is None or run.workflow_id is None:
                raise DeliveryNotFoundError
            _role(session, user_id, run.workspace_id, send=True)
            _workspace_lock(session, run.workspace_id)
            existing = session.scalar(
                select(DeliveryEffect).where(
                    DeliveryEffect.workspace_id == run.workspace_id,
                    DeliveryEffect.actor_user_id == user_id,
                    or_(
                        DeliveryEffect.idempotency_key == idempotency_key,
                        (DeliveryEffect.run_id == run.id)
                        & (DeliveryEffect.logical_action == LOGICAL_ACTION),
                    ),
                )
            )
            if existing is not None:
                if (
                    existing.request_hash != request_hash
                    or existing.sender_identity_hash != sender.identity_hash
                ):
                    raise DeliveryIdempotencyConflict
                return _effect(existing)
            if run.state != "SUCCEEDED":
                raise DeliveryConflictError
            pending = (
                session.scalar(
                    select(func.count())
                    .select_from(DeliveryEffect)
                    .where(
                        DeliveryEffect.workspace_id == run.workspace_id,
                        DeliveryEffect.actor_user_id == user_id,
                        DeliveryEffect.state.in_(
                            {"PREPARED", "AWAITING_APPROVAL", "READY", "DISPATCHING"}
                        ),
                    )
                )
                or 0
            )
            if pending >= limits.max_pending:
                raise DeliveryQuotaError
            try:
                output_id = UUID(run.outputs["report"]) if isinstance(run.outputs, dict) else None
            except (KeyError, ValueError, TypeError, AttributeError):
                raise DeliveryNotFoundError from None
            if output_id is None or (artifact_id is not None and artifact_id != output_id):
                raise DeliveryNotFoundError
            statement = select(Artifact).where(
                Artifact.id == output_id,
                Artifact.workspace_id == run.workspace_id,
                Artifact.owner_user_id == user_id,
                Artifact.generated_run_id == run.id,
                Artifact.origin == "GENERATED",
                Artifact.profile == "pdf-report-v1",
                Artifact.state == "READY",
            )
            artifacts = session.scalars(statement).all()
            if len(artifacts) != 1:
                raise DeliveryNotFoundError
            artifact = artifacts[0]
            if not isinstance(run.outputs, dict) or run.outputs.get("report") != str(artifact.id):
                raise DeliveryNotFoundError
            now = _now(session)
            if (
                artifact.expires_at <= now
                or artifact.verified_sha256 is None
                or artifact.object_version_id is None
            ):
                raise DeliveryConflictError
            binding = _binding(session, user_id, run.workspace_id, now)
            effect_id = uuid4()
            context = DeliveryContext(
                effect_id,
                run.workspace_id,
                user_id,
                run.id,
                run.workflow_id,
                run.revision,
                run.execution_hash,
                artifact.id,
                artifact.verified_sha256,
                artifact.object_version_id,
                artifact.expires_at,
                binding.address,
                binding.id,
                sender,
                "<cfa." + effect_id.hex + "@" + _address(sender.sender).rsplit("@", 1)[1] + ">",
                now,
            )
            payload = render(context)
            _bounded(payload)
            expected_payload_fields = {
                "sender",
                "recipient",
                "subject",
                "text_body",
                "app_link",
                "message_id",
                "created_at",
                "template_version",
                "html_body",
                "attachments",
            }
            if set(payload) != expected_payload_fields:
                raise DeliveryInputError
            if (
                payload.get("sender") != sender.sender
                or payload.get("recipient") != binding.address
                or payload.get("message_id") != context.message_id
                or payload.get("template_version") != sender.template_version
                or payload.get("attachments") != []
                or payload.get("html_body") is not None
            ):
                raise DeliveryInputError
            expiry = min(artifact.expires_at, now + timedelta(seconds=limits.effect_seconds))
            row = DeliveryEffect(
                id=effect_id,
                workspace_id=run.workspace_id,
                actor_user_id=user_id,
                run_id=run.id,
                workflow_id=run.workflow_id,
                revision=run.revision,
                execution_hash=run.execution_hash,
                artifact_id=artifact.id,
                artifact_sha256=artifact.verified_sha256,
                artifact_version_id=artifact.object_version_id,
                artifact_expires_at=artifact.expires_at,
                recipient_binding_id=binding.id,
                provider=sender.provider,
                sender=sender.sender,
                sender_identity_hash=sender.identity_hash,
                template_version=sender.template_version,
                standing_authorization_id=standing_id,
                logical_action=LOGICAL_ACTION,
                effect_key=canonical_hash(
                    {"run_id": str(run.id), "actor_user_id": str(user_id), "action": LOGICAL_ACTION}
                ),
                payload_hash=canonical_hash(payload),
                payload=copy.deepcopy(payload),
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                state="AWAITING_APPROVAL",
                max_attempts=limits.max_attempts,
                max_pending=limits.max_pending,
                attempt_timeout_seconds=limits.attempt_timeout_seconds,
                quota_policy_version=limits.quota_policy_version,
                daily_limit=limits.daily_sends,
                workspace_daily_limit=limits.workspace_daily_sends,
                approval_expires_at=min(expiry, now + timedelta(seconds=limits.approval_seconds)),
                created_at=now,
                expires_at=expiry,
            )
            session.add(row)
            if standing_id is not None:
                with session.no_autoflush:
                    if not _standing_valid(session, row, now):
                        raise DeliveryConflictError
                    standing = session.get(DeliveryStandingAuthorization, standing_id)
                    assert standing is not None
                    if standing.used_count >= standing.max_uses:
                        raise DeliveryQuotaError
                    standing.used_count += 1
                    standing.state_version += 1
                    row.approval_expires_at = min(expiry, standing.expires_at)
                    _reserve(session, row, now)
                    row.state = "READY"
            session.flush()
            if standing_id is None:
                session.add(
                    DeliveryApproval(
                        workspace_id=row.workspace_id,
                        effect_id=row.id,
                        payload_hash=row.payload_hash,
                        expires_at=row.approval_expires_at,
                    )
                )
            _event(session, row, "delivery.prepared")
            session.flush()
            return _effect(row)

    def get(self, user_id: UUID, effect_id: UUID) -> DeliveryEffectRecord:
        with self._transaction(user_id) as session:
            return _effect(self._owned(session, user_id, effect_id))

    def list_effects(
        self,
        user_id: UUID,
        workspace_id: UUID,
        limit: int = 50,
        before: UUID | None = None,
        *,
        run_id: UUID | None = None,
    ) -> list[DeliveryEffectRecord]:
        if not 1 <= limit <= 100:
            raise DeliveryInputError
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id)
            statement = select(DeliveryEffect).where(
                DeliveryEffect.workspace_id == workspace_id, DeliveryEffect.actor_user_id == user_id
            )
            if run_id is not None:
                statement = statement.where(DeliveryEffect.run_id == run_id)
            if before is not None:
                anchor = session.scalar(statement.where(DeliveryEffect.id == before))
                if anchor is None:
                    raise DeliveryNotFoundError
                statement = statement.where(
                    tuple_(DeliveryEffect.created_at, DeliveryEffect.id)
                    < tuple_(anchor.created_at, anchor.id)
                )
            return [
                _effect(row)
                for row in session.scalars(
                    statement.order_by(
                        DeliveryEffect.created_at.desc(), DeliveryEffect.id.desc()
                    ).limit(limit)
                )
            ]

    def attempts(self, user_id: UUID, effect_id: UUID) -> list[DeliveryAttemptRecord]:
        with self._transaction(user_id) as session:
            self._owned(session, user_id, effect_id)
            return [
                DeliveryAttemptRecord(
                    **{
                        name: copy.deepcopy(getattr(row, name))
                        for name in DeliveryAttemptRecord.__dataclass_fields__
                    }
                )
                for row in session.scalars(
                    select(DeliveryAttempt)
                    .where(DeliveryAttempt.effect_id == effect_id)
                    .order_by(DeliveryAttempt.number)
                )
            ]

    def events(
        self, user_id: UUID, effect_id: UUID, after: int = 0, limit: int = 100
    ) -> list[DeliveryEventRecord]:
        if after < 0 or not 1 <= limit <= 200:
            raise DeliveryInputError
        with self._transaction(user_id) as session:
            self._owned(session, user_id, effect_id)
            return [
                DeliveryEventRecord(
                    **{
                        name: getattr(row, name)
                        for name in DeliveryEventRecord.__dataclass_fields__
                    }
                )
                for row in session.scalars(
                    select(DeliveryEvent)
                    .where(DeliveryEvent.effect_id == effect_id, DeliveryEvent.sequence > after)
                    .order_by(DeliveryEvent.sequence)
                    .limit(limit)
                )
            ]

    def decide(
        self,
        user_id: UUID,
        effect_id: UUID,
        expected_state_version: int,
        payload_hash: str,
        decision: str,
        idempotency_key: str,
        request_hash: str,
    ) -> DeliveryEffectRecord:
        if (
            decision.upper() not in {"APPROVE", "DENY"}
            or not 1 <= len(idempotency_key) <= 128
            or not _HASH.fullmatch(request_hash)
        ):
            raise DeliveryInputError
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, effect_id, lock=True)
            _role(session, user_id, row.workspace_id, send=True)
            approval = session.scalar(
                select(DeliveryApproval).where(DeliveryApproval.effect_id == row.id)
            )
            if (
                approval is None
                or row.payload_hash != payload_hash
                or approval.payload_hash != payload_hash
            ):
                raise DeliveryConflictError
            if approval.decision_key == idempotency_key:
                if approval.decision_hash != request_hash:
                    raise DeliveryIdempotencyConflict
                return _effect(row)
            if (
                row.state_version != expected_state_version
                or row.state != "AWAITING_APPROVAL"
                or approval.state != "PENDING"
            ):
                raise DeliveryConflictError
            now = _now(session)
            approval.decision_key, approval.decision_hash = idempotency_key, request_hash
            approval.deciding_user_id, approval.decided_at = user_id, now
            if now >= row.approval_expires_at or now >= row.expires_at:
                approval.state = "EXPIRED"
                _terminal(session, row, "CANCELLED", "APPROVAL_EXPIRED", now)
            elif decision.upper() == "DENY":
                approval.state = "DENIED"
                _terminal(session, row, "CANCELLED", "APPROVAL_DENIED", now)
            else:
                if not session.scalar(
                    text("SELECT delivery_source_authorized(:id)"), {"id": row.id}
                ):
                    raise DeliveryPermissionError
                _reserve(session, row, now)
                approval.state = "APPROVED"
                row.state, row.state_version = "READY", row.state_version + 1
                _event(session, row, "delivery.approved")
            session.flush()
            return _effect(row)

    @staticmethod
    def _cancel(session: Session, row: DeliveryEffect, now: datetime) -> None:
        if row.state in {"ACCEPTED", "CANCELLED", "NOT_ACCEPTED"}:
            return
        attempt = (
            session.scalar(
                select(DeliveryAttempt).where(
                    DeliveryAttempt.effect_id == row.id,
                    DeliveryAttempt.lease_token == row.lease_token,
                )
            )
            if row.lease_token
            else None
        )
        if row.state == "INDETERMINATE" or (
            attempt is not None
            and attempt.dispatch_started_at is not None
            and attempt.kind == "SEND"
        ):
            row.cancel_requested = True
            row.state_version += 1
            _event(session, row, "delivery.cancellation_requested")
            return
        if attempt is not None:
            attempt.state, attempt.finished_at = "CANCELLED", now
        approval = session.scalar(
            select(DeliveryApproval).where(DeliveryApproval.effect_id == row.id)
        )
        if approval is not None and approval.state == "PENDING":
            approval.state, approval.decided_at = "CANCELLED", now
        _terminal(session, row, "CANCELLED", None, now)

    def cancel(
        self, user_id: UUID, effect_id: UUID, expected_state_version: int
    ) -> DeliveryEffectRecord:
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, effect_id, lock=True)
            if row.state_version != expected_state_version:
                raise DeliveryConflictError
            self._cancel(session, row, _now(session))
            session.flush()
            return _effect(row)

    def retry(
        self,
        user_id: UUID,
        effect_id: UUID,
        expected_state_version: int,
        idempotency_key: str,
        request_hash: str,
    ) -> DeliveryEffectRecord:
        if not 1 <= len(idempotency_key) <= 128 or not _HASH.fullmatch(request_hash):
            raise DeliveryInputError
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, effect_id, lock=True)
            _role(session, user_id, row.workspace_id, send=True)
            previous = session.scalar(
                select(DeliveryAttempt).where(
                    DeliveryAttempt.effect_id == row.id,
                    DeliveryAttempt.retry_key == idempotency_key,
                )
            )
            if previous is not None:
                if previous.retry_hash != request_hash:
                    raise DeliveryIdempotencyConflict
                return _effect(row)
            if (
                row.state_version != expected_state_version
                or row.state != "NOT_ACCEPTED"
                or row.attempts >= row.max_attempts
            ):
                raise DeliveryConflictError
            pending = (
                session.scalar(
                    select(func.count())
                    .select_from(DeliveryEffect)
                    .where(
                        DeliveryEffect.workspace_id == row.workspace_id,
                        DeliveryEffect.actor_user_id == user_id,
                        DeliveryEffect.state.in_(
                            {"PREPARED", "AWAITING_APPROVAL", "READY", "DISPATCHING"}
                        ),
                    )
                )
                or 0
            )
            if pending >= row.max_pending:
                raise DeliveryQuotaError
            now = _now(session)
            if row.expires_at <= now or row.approval_expires_at <= now or row.cancel_requested:
                raise DeliveryConflictError
            if not session.scalar(text("SELECT delivery_source_authorized(:id)"), {"id": row.id}):
                raise DeliveryPermissionError
            approval = session.scalar(
                select(DeliveryApproval).where(DeliveryApproval.effect_id == row.id)
            )
            if row.standing_authorization_id is not None:
                if not _standing_valid(session, row, now):
                    raise DeliveryPermissionError
            elif (
                approval is None
                or approval.state != "APPROVED"
                or approval.payload_hash != row.payload_hash
            ):
                raise DeliveryPermissionError
            previous = session.scalar(
                select(DeliveryAttempt)
                .where(DeliveryAttempt.effect_id == row.id, DeliveryAttempt.kind == "SEND")
                .order_by(DeliveryAttempt.number.desc())
                .limit(1)
            )
            if previous is None or previous.state != "NOT_ACCEPTED":
                raise DeliveryConflictError
            previous.retry_key, previous.retry_hash = idempotency_key, request_hash
            _reserve(session, row, now)
            row.state, row.state_version, row.finished_at, row.error_code = (
                "READY",
                row.state_version + 1,
                None,
                None,
            )
            _event(session, row, "delivery.retry_requested")
            session.flush()
            return _effect(row)

    def request_reconciliation(
        self, user_id: UUID, effect_id: UUID, expected_state_version: int
    ) -> DeliveryEffectRecord:
        with self._transaction(user_id) as session:
            row = self._owned(session, user_id, effect_id, lock=True)
            _role(session, user_id, row.workspace_id, send=True)
            if row.state_version != expected_state_version or row.state != "INDETERMINATE":
                raise DeliveryConflictError
            if row.reconciliation_attempts >= 10:
                raise DeliveryQuotaError
            if not row.reconcile_requested:
                row.reconcile_requested = True
                row.state_version += 1
                _event(session, row, "delivery.reconciliation_requested")
            session.flush()
            return _effect(row)

    def create_standing(
        self,
        user_id: UUID,
        workspace_id: UUID,
        workflow_id: UUID,
        revision: int,
        sender: DeliverySender,
        idempotency_key: str,
        request_hash: str,
        *,
        daily_limit: int,
        expires_at: datetime,
        expected_execution_hash: str,
        max_uses: int = 5,
    ) -> StandingAuthorizationRecord:
        _validate(sender, DeliveryLimits(), idempotency_key, request_hash)
        if (
            not 1 <= daily_limit <= 100
            or not 1 <= max_uses <= 100
            or not _HASH.fullmatch(expected_execution_hash)
        ):
            raise DeliveryInputError
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id, build=True)
            _workspace_lock(session, workspace_id)
            existing = session.scalar(
                select(DeliveryStandingAuthorization).where(
                    DeliveryStandingAuthorization.workspace_id == workspace_id,
                    DeliveryStandingAuthorization.actor_user_id == user_id,
                    DeliveryStandingAuthorization.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise DeliveryIdempotencyConflict
                return _standing(session, existing)
            published = session.scalar(
                select(WorkflowRevision).where(
                    WorkflowRevision.workspace_id == workspace_id,
                    WorkflowRevision.workflow_id == workflow_id,
                    WorkflowRevision.revision == revision,
                )
            )
            if published is None:
                raise DeliveryNotFoundError
            require_active_workflow(session, workflow_id, workspace_id)
            if published.execution_hash != expected_execution_hash:
                raise DeliveryConflictError
            now = _now(session)
            if expires_at.tzinfo is None or not now < expires_at <= now + timedelta(days=30):
                raise DeliveryInputError
            binding = _binding(session, user_id, workspace_id, now)
            scope = {
                "workflow_id": str(workflow_id),
                "revision": revision,
                "execution_hash": published.execution_hash,
                "recipient_binding_id": str(binding.id),
                "sender_identity_hash": sender.identity_hash,
                "template_version": sender.template_version,
                "data_transfer": "authenticated_report_link",
                "daily_limit": daily_limit,
                "max_uses": max_uses,
                "expires_at": expires_at.isoformat(),
            }
            row = DeliveryStandingAuthorization(
                id=uuid4(),
                workspace_id=workspace_id,
                actor_user_id=user_id,
                workflow_id=workflow_id,
                revision=revision,
                execution_hash=published.execution_hash,
                recipient_binding_id=binding.id,
                sender_identity_hash=sender.identity_hash,
                sender=sender.sender,
                provider=sender.provider,
                template_version=sender.template_version,
                scope_hash=canonical_hash(scope),
                daily_limit=daily_limit,
                max_uses=max_uses,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                created_at=now,
                expires_at=expires_at,
            )
            session.add(row)
            session.flush()
            return _standing(session, row)

    def list_standing(
        self, user_id: UUID, workspace_id: UUID, limit: int = 50, *, workflow_id: UUID | None = None
    ) -> list[StandingAuthorizationRecord]:
        if not 1 <= limit <= 100:
            raise DeliveryInputError
        with self._transaction(user_id, workspace_id) as session:
            _role(session, user_id, workspace_id)
            statement = select(DeliveryStandingAuthorization).where(
                DeliveryStandingAuthorization.workspace_id == workspace_id,
                DeliveryStandingAuthorization.actor_user_id == user_id,
            )
            if workflow_id is not None:
                statement = statement.where(
                    DeliveryStandingAuthorization.workflow_id == workflow_id
                )
            return [
                _standing(session, row)
                for row in session.scalars(
                    statement.order_by(
                        DeliveryStandingAuthorization.created_at.desc(),
                        DeliveryStandingAuthorization.id.desc(),
                    ).limit(limit)
                )
            ]

    def revoke_standing(
        self, user_id: UUID, authorization_id: UUID, expected_state_version: int
    ) -> StandingAuthorizationRecord:
        with self._transaction(user_id) as session:
            row = session.get(DeliveryStandingAuthorization, authorization_id)
            if row is None or row.actor_user_id != user_id:
                raise DeliveryNotFoundError
            _role(session, user_id, row.workspace_id)
            _workspace_lock(session, row.workspace_id)
            session.refresh(row)
            if row.revoked_at is not None:
                return _standing(session, row)
            if row.state_version != expected_state_version:
                raise DeliveryConflictError
            now = _now(session)
            row.revoked_at, row.state_version = now, row.state_version + 1
            for effect in session.scalars(
                select(DeliveryEffect)
                .where(
                    DeliveryEffect.standing_authorization_id == row.id,
                    DeliveryEffect.state.in_({"READY", "DISPATCHING"}),
                )
                .order_by(DeliveryEffect.id)
            ):
                self._cancel(session, effect, now)
            session.flush()
            return _standing(session, row)


def verify_delivery_worker_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user='conceptflowai_delivery_worker' "
                "AND session_user=current_user AND NOT r.rolsuper AND NOT r.rolbypassrls "
                "AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT EXISTS "
                "(SELECT 1 FROM pg_roles privileged WHERE (privileged.rolsuper "
                "OR privileged.rolbypassrls "
                "OR privileged.oid IN (SELECT relowner FROM pg_class "
                "WHERE relnamespace='public'::regnamespace "
                "AND relkind IN ('r','p'))) AND pg_has_role(current_user,privileged.oid,'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname=current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError("Delivery requires the restricted delivery worker database role")


def _source_authorized(session: Session, row: DeliveryEffect) -> bool:
    if not workspace_active(session, row.workspace_id):
        return False
    return bool(session.scalar(text("SELECT delivery_source_authorized(:id)"), {"id": row.id}))


def _approved(session: Session, row: DeliveryEffect, now: datetime) -> bool:
    if row.expires_at <= now or row.approval_expires_at <= now:
        return False
    if row.standing_authorization_id is not None:
        return _standing_valid(session, row, now, check_role=False)
    approval = session.scalar(select(DeliveryApproval).where(DeliveryApproval.effect_id == row.id))
    return bool(
        approval is not None
        and approval.state == "APPROVED"
        and approval.payload_hash == row.payload_hash
        and approval.expires_at > now
    )


def _worker_locked(session: Session, effect_id: UUID) -> DeliveryEffect | None:
    row = session.get(DeliveryEffect, effect_id)
    if row is None:
        return None
    _workspace_lock(session, row.workspace_id)
    return session.scalar(
        select(DeliveryEffect)
        .where(DeliveryEffect.id == effect_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _attempt_for(session: Session, row: DeliveryEffect, token: UUID) -> DeliveryAttempt | None:
    return session.scalar(
        select(DeliveryAttempt).where(
            DeliveryAttempt.effect_id == row.id, DeliveryAttempt.lease_token == token
        )
    )


def _receipt(receipt: DeliveryReceipt) -> JsonObject:
    if receipt.code is not None and not _CODE.fullmatch(receipt.code):
        raise DeliveryInputError
    if any(
        value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 255)
        for value in (receipt.provider_message_id, receipt.request_id)
    ):
        raise DeliveryInputError
    if receipt.status_code is not None and not 100 <= receipt.status_code <= 599:
        raise DeliveryInputError
    return {
        "outcome": receipt.outcome.value,
        "code": receipt.code,
        "provider_message_id": receipt.provider_message_id,
        "request_id": receipt.request_id,
        "status_code": receipt.status_code,
        "retryable": receipt.retryable,
    }


class DeliveryJobs:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_delivery_worker_role(self.engine)
        with transaction(self.engine) as session:
            yield session

    @staticmethod
    def _leased(row: DeliveryEffect, token: UUID, now: datetime, *, kind: str = "SEND") -> bool:
        state = "DISPATCHING" if kind == "SEND" else "INDETERMINATE"
        return bool(
            row.state == state
            and row.lease_token == token
            and row.lease_expires_at
            and row.lease_expires_at > now
            and row.hard_deadline_at
            and row.hard_deadline_at > now
        )

    def _claim(
        self, sender_identity_hash: str, worker_id: str, lease_seconds: int, kind: str
    ) -> DeliveryClaim | None:
        if (
            not _HASH.fullmatch(sender_identity_hash)
            or not 1 <= len(worker_id) <= 100
            or not 1 <= lease_seconds <= 120
        ):
            raise DeliveryInputError
        with self._transaction() as session:
            now = _now(session)
            statement = select(DeliveryEffect).where(
                DeliveryEffect.sender_identity_hash == sender_identity_hash
            )
            if kind == "SEND":
                statement = statement.where(DeliveryEffect.state == "READY")
            else:
                statement = statement.where(
                    DeliveryEffect.state == "INDETERMINATE",
                    DeliveryEffect.reconcile_requested.is_(True),
                    DeliveryEffect.lease_token.is_(None),
                )
            candidates = session.scalars(
                statement.order_by(DeliveryEffect.created_at, DeliveryEffect.id).limit(100)
            ).all()
            for candidate in sorted(candidates, key=lambda item: (item.workspace_id, item.id)):
                row = _worker_locked(session, candidate.id)
                if (
                    row is None
                    or row.sender_identity_hash != sender_identity_hash
                    or row.lease_token is not None
                    or not workspace_active(session, row.workspace_id)
                ):
                    continue
                if kind == "SEND":
                    if row.state != "READY":
                        continue
                    if (
                        row.cancel_requested
                        or not _source_authorized(session, row)
                        or not _approved(session, row, now)
                    ):
                        _terminal(session, row, "CANCELLED", "DELIVERY_AUTHORIZATION_EXPIRED", now)
                        continue
                    if row.attempts >= row.max_attempts:
                        _terminal(session, row, "NOT_ACCEPTED", "DELIVERY_ATTEMPTS_EXHAUSTED", now)
                        continue
                    try:
                        _reserve(session, row, now)
                    except DeliveryQuotaError:
                        if row.error_code != "DELIVERY_QUOTA_EXCEEDED":
                            row.error_code, row.state_version = (
                                "DELIVERY_QUOTA_EXCEEDED",
                                row.state_version + 1,
                            )
                            _event(session, row, "delivery.quota_blocked")
                        continue
                    row.attempts += 1
                    row.state = "DISPATCHING"
                else:
                    if (
                        row.state != "INDETERMINATE"
                        or not row.reconcile_requested
                        or row.reconciliation_attempts >= 10
                    ):
                        continue
                    row.reconciliation_attempts += 1
                row.state_version += 1
                row.lease_epoch += 1
                row.lease_token = uuid4()
                row.hard_deadline_at = now + timedelta(seconds=row.attempt_timeout_seconds)
                if kind == "SEND":
                    row.hard_deadline_at = min(row.hard_deadline_at, row.expires_at)
                row.lease_expires_at = min(
                    row.hard_deadline_at, now + timedelta(seconds=lease_seconds)
                )
                number = (
                    session.scalar(
                        select(func.max(DeliveryAttempt.number)).where(
                            DeliveryAttempt.effect_id == row.id
                        )
                    )
                    or 0
                ) + 1
                attempt = DeliveryAttempt(
                    id=uuid4(),
                    workspace_id=row.workspace_id,
                    effect_id=row.id,
                    number=number,
                    kind=kind,
                    lease_epoch=row.lease_epoch,
                    lease_token=row.lease_token,
                    worker_id=worker_id,
                    started_at=now,
                )
                session.add(attempt)
                _event(
                    session,
                    row,
                    "delivery.claimed" if kind == "SEND" else "delivery.reconciliation_claimed",
                )
                session.flush()
                return DeliveryClaim(_effect(row), attempt.id, row.lease_token, row.lease_epoch)
            return None

    def claim(
        self, sender_identity_hash: str, worker_id: str, lease_seconds: int = 30
    ) -> DeliveryClaim | None:
        return self._claim(sender_identity_hash, worker_id, lease_seconds, "SEND")

    def claim_reconciliation(
        self, sender_identity_hash: str, worker_id: str, lease_seconds: int = 30
    ) -> DeliveryClaim | None:
        return self._claim(sender_identity_hash, worker_id, lease_seconds, "RECONCILE")

    def heartbeat(self, effect_id: UUID, lease_token: UUID, lease_seconds: int = 30) -> bool:
        if not 1 <= lease_seconds <= 120:
            raise DeliveryInputError
        with self._transaction() as session:
            row = _worker_locked(session, effect_id)
            now = _now(session)
            if (
                row is None
                or row.cancel_requested
                or not workspace_active(session, row.workspace_id)
            ):
                return False
            attempt = _attempt_for(session, row, lease_token)
            if attempt is None or not self._leased(row, lease_token, now, kind=attempt.kind):
                return False
            if attempt.kind == "SEND" and (
                not _source_authorized(session, row) or not _approved(session, row, now)
            ):
                return False
            assert row.hard_deadline_at is not None
            row.lease_expires_at = min(row.hard_deadline_at, now + timedelta(seconds=lease_seconds))
            return True

    def mark_dispatch_started(self, effect_id: UUID, lease_token: UUID) -> bool:
        with self._transaction() as session:
            row = _worker_locked(session, effect_id)
            now = _now(session)
            if row is None or row.cancel_requested or not self._leased(row, lease_token, now):
                return False
            if not _source_authorized(session, row) or not _approved(session, row, now):
                return False
            attempt = _attempt_for(session, row, lease_token)
            if attempt is None or attempt.kind != "SEND" or attempt.dispatch_started_at is not None:
                return False
            if canonical_hash(row.payload) != row.payload_hash:
                return False
            # A valid claim can cross UTC midnight before network submission.
            # Quota and marker must therefore commit for the same dispatch day.
            try:
                _reserve(session, row, now)
            except DeliveryQuotaError:
                attempt.state, attempt.finished_at = "CANCELLED", now
                row.state, row.error_code = "READY", "DELIVERY_QUOTA_EXCEEDED"
                row.state_version += 1
                _clear_lease(row)
                _event(session, row, "delivery.quota_blocked")
                return False
            attempt.dispatch_started_at = now
            _event(session, row, "delivery.dispatch_started")
            return True

    def complete(self, effect_id: UUID, lease_token: UUID, receipt: DeliveryReceipt) -> bool:
        return self._complete(effect_id, lease_token, receipt, "SEND")

    def reconcile_complete(
        self, effect_id: UUID, lease_token: UUID, receipt: DeliveryReceipt
    ) -> bool:
        return self._complete(effect_id, lease_token, receipt, "RECONCILE")

    def _complete(
        self, effect_id: UUID, lease_token: UUID, receipt: DeliveryReceipt, kind: str
    ) -> bool:
        evidence = _receipt(receipt)
        with self._transaction() as session:
            row = _worker_locked(session, effect_id)
            if row is None:
                return False
            attempt = _attempt_for(session, row, lease_token)
            if attempt is None or attempt.kind != kind:
                return False
            outcome = receipt.outcome.value.upper()
            if kind == "SEND" and attempt.dispatch_started_at is None and outcome != "NOT_ACCEPTED":
                raise DeliveryConflictError
            if attempt.state == "CANCELLED" and attempt.receipt is None:
                return False
            if attempt.state in {"ACCEPTED", "NOT_ACCEPTED", "CANCELLED"}:
                if attempt.receipt == evidence:
                    return True
                raise DeliveryConflictError
            if kind == "RECONCILE" and (
                row.state != "INDETERMINATE" or row.lease_token != lease_token
            ):
                return False
            now = _now(session)
            attempt.state, attempt.receipt = outcome, evidence
            attempt.provider_message_id, attempt.provider_request_id = (
                receipt.provider_message_id,
                receipt.request_id,
            )
            attempt.finished_at = now
            if row.state == "ACCEPTED":
                _event(session, row, "delivery.additional_receipt")
                return True
            if row.state not in {"DISPATCHING", "INDETERMINATE"}:
                return False
            code = receipt.code
            if outcome == "INDETERMINATE":
                code = "EFFECT_OUTCOME_UNKNOWN"
            if outcome == "NOT_ACCEPTED" and row.cancel_requested:
                outcome, code = "CANCELLED", None
            _terminal(session, row, outcome, code, now)
            return True

    def reap(self, limit: int = 100) -> int:
        if not 1 <= limit <= 1000:
            raise DeliveryInputError
        count = 0
        with self._transaction() as session:
            now = _now(session)
            source_ok = func.delivery_source_authorized(DeliveryEffect.id)
            candidates = session.scalars(
                select(DeliveryEffect)
                .where(
                    or_(
                        DeliveryEffect.state.in_({"AWAITING_APPROVAL", "READY"})
                        & or_(
                            DeliveryEffect.expires_at <= now,
                            DeliveryEffect.approval_expires_at <= now,
                            ~source_ok,
                        ),
                        (DeliveryEffect.state == "DISPATCHING")
                        & or_(
                            DeliveryEffect.lease_expires_at <= now,
                            DeliveryEffect.cancel_requested.is_(True),
                        ),
                        (DeliveryEffect.state == "INDETERMINATE")
                        & DeliveryEffect.lease_token.is_not(None)
                        & (DeliveryEffect.lease_expires_at <= now),
                    )
                )
                .order_by(DeliveryEffect.created_at, DeliveryEffect.id)
                .limit(limit)
            ).all()
            for candidate in sorted(candidates, key=lambda item: (item.workspace_id, item.id)):
                row = _worker_locked(session, candidate.id)
                if row is None:
                    continue
                attempt = _attempt_for(session, row, row.lease_token) if row.lease_token else None
                if row.state == "INDETERMINATE" and attempt is not None:
                    if row.lease_expires_at and row.lease_expires_at <= now:
                        attempt.state, attempt.finished_at = "INDETERMINATE", now
                        _terminal(session, row, "INDETERMINATE", "EFFECT_OUTCOME_UNKNOWN", now)
                    else:
                        continue
                elif row.state == "DISPATCHING" and attempt is not None:
                    if (
                        row.lease_expires_at
                        and row.lease_expires_at > now
                        and not row.cancel_requested
                    ):
                        continue
                    if attempt.dispatch_started_at is not None:
                        attempt.state, attempt.finished_at = "INDETERMINATE", now
                        _terminal(session, row, "INDETERMINATE", "EFFECT_OUTCOME_UNKNOWN", now)
                    elif (
                        row.expires_at <= now
                        or not _source_authorized(session, row)
                        or not _approved(session, row, now)
                    ):
                        attempt.state, attempt.finished_at = "CANCELLED", now
                        _terminal(session, row, "CANCELLED", "DELIVERY_AUTHORIZATION_EXPIRED", now)
                    elif row.attempts >= row.max_attempts:
                        attempt.state, attempt.finished_at = "NOT_ACCEPTED", now
                        _terminal(session, row, "NOT_ACCEPTED", "DELIVERY_ATTEMPTS_EXHAUSTED", now)
                    else:
                        attempt.state, attempt.finished_at = "CANCELLED", now
                        row.state, row.state_version = "READY", row.state_version + 1
                        _clear_lease(row)
                        _event(session, row, "delivery.safe_claim_recovered")
                elif row.state in {"AWAITING_APPROVAL", "READY"}:
                    if (
                        row.expires_at > now
                        and row.approval_expires_at > now
                        and _source_authorized(session, row)
                    ):
                        continue
                    approval = session.scalar(
                        select(DeliveryApproval).where(DeliveryApproval.effect_id == row.id)
                    )
                    if approval is not None and approval.state == "PENDING":
                        approval.state, approval.decided_at = "EXPIRED", now
                    _terminal(session, row, "CANCELLED", "APPROVAL_EXPIRED", now)
                else:
                    continue
                count += 1
        return count
