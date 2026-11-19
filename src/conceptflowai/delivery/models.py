"""Post-run delivery effects, reviewed destinations and conservative send accounting."""

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from conceptflowai.tenancy.models import Base


class DeliveryRecipientBinding(Base):
    __tablename__ = "delivery_recipient_bindings"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "actor_user_id", "id", name="uq_delivery_recipients_actor"
        ),
        CheckConstraint("address_hash ~ '^[0-9a-f]{64}$'", name="ck_delivery_recipients_hash"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    address: Mapped[str] = mapped_column(String(320))
    address_hash: Mapped[str] = mapped_column(String(64))
    verification_source: Mapped[str] = mapped_column(String(100))
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryStandingAuthorization(Base):
    __tablename__ = "delivery_standing_authorizations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "actor_user_id", "id", name="uq_delivery_standing_actor"),
        UniqueConstraint(
            "workspace_id", "actor_user_id", "idempotency_key", name="uq_delivery_standing_command"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_delivery_standing_revision",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_user_id", "recipient_binding_id"],
            [
                "delivery_recipient_bindings.workspace_id",
                "delivery_recipient_bindings.actor_user_id",
                "delivery_recipient_bindings.id",
            ],
            name="fk_delivery_standing_recipient",
        ),
        CheckConstraint(
            "daily_limit BETWEEN 1 AND 100 AND max_uses BETWEEN 1 AND 100 "
            "AND used_count BETWEEN 0 AND max_uses AND state_version>0",
            name="ck_delivery_standing_bounds",
        ),
        CheckConstraint(
            "execution_hash ~ '^[0-9a-f]{64}$' AND sender_identity_hash ~ '^[0-9a-f]{64}$' "
            "AND scope_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_delivery_standing_hashes",
        ),
        CheckConstraint(
            "expires_at>created_at AND expires_at<=created_at+interval '30 days'",
            name="ck_delivery_standing_expiry",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    execution_hash: Mapped[str] = mapped_column(String(64))
    recipient_binding_id: Mapped[UUID] = mapped_column(Uuid)
    sender_identity_hash: Mapped[str] = mapped_column(String(64))
    sender: Mapped[str] = mapped_column(String(320))
    provider: Mapped[str] = mapped_column(String(100))
    template_version: Mapped[str] = mapped_column(String(100))
    scope_hash: Mapped[str] = mapped_column(String(64))
    daily_limit: Mapped[int] = mapped_column(Integer)
    max_uses: Mapped[int] = mapped_column(Integer)
    used_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class DeliveryQuotaWindow(Base):
    __tablename__ = "delivery_quota_windows"
    __table_args__ = (
        CheckConstraint(
            "daily_limit BETWEEN 1 AND 100 AND reserved>=0 AND accepted>=0 AND "
            "indeterminate>=0 AND reserved+accepted+indeterminate<=daily_limit",
            name="ck_delivery_quota_bounds",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    actor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    policy_version: Mapped[str] = mapped_column(String(100))
    daily_limit: Mapped[int] = mapped_column(Integer)
    reserved: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    accepted: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    indeterminate: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class DeliveryEffect(Base):
    __tablename__ = "delivery_effects"
    __table_args__ = (
        UniqueConstraint("workspace_id", "actor_user_id", "id", name="uq_delivery_effects_actor"),
        UniqueConstraint("workspace_id", "id", name="uq_delivery_effects_workspace"),
        UniqueConstraint(
            "workspace_id", "actor_user_id", "idempotency_key", name="uq_delivery_effects_command"
        ),
        UniqueConstraint("effect_key", name="uq_delivery_effects_logical_key"),
        UniqueConstraint(
            "workspace_id",
            "run_id",
            "actor_user_id",
            "logical_action",
            name="uq_delivery_effects_run_action",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_delivery_effects_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_user_id", "recipient_binding_id"],
            [
                "delivery_recipient_bindings.workspace_id",
                "delivery_recipient_bindings.actor_user_id",
                "delivery_recipient_bindings.id",
            ],
            name="fk_delivery_effects_recipient",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_user_id", "standing_authorization_id"],
            [
                "delivery_standing_authorizations.workspace_id",
                "delivery_standing_authorizations.actor_user_id",
                "delivery_standing_authorizations.id",
            ],
            name="fk_delivery_effects_standing",
        ),
        CheckConstraint(
            "state IN ('PREPARED','AWAITING_APPROVAL','READY','DISPATCHING','ACCEPTED',"
            "'NOT_ACCEPTED','INDETERMINATE','CANCELLED')",
            name="ck_delivery_effects_state",
        ),
        CheckConstraint(
            "state_version>0 AND lease_epoch>=0 AND attempts BETWEEN 0 AND max_attempts "
            "AND max_attempts BETWEEN 1 AND 3 AND max_pending BETWEEN 1 AND 100 "
            "AND reconciliation_attempts BETWEEN 0 AND 10 "
            "AND attempt_timeout_seconds BETWEEN 1 AND 120",
            name="ck_delivery_effects_counts",
        ),
        CheckConstraint(
            "execution_hash ~ '^[0-9a-f]{64}$' AND artifact_sha256 ~ '^[0-9a-f]{64}$' "
            "AND sender_identity_hash ~ '^[0-9a-f]{64}$' AND payload_hash ~ '^[0-9a-f]{64}$' "
            "AND effect_key ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_delivery_effects_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(payload)='object' AND octet_length(payload::text)<=65536",
            name="ck_delivery_effects_payload",
        ),
        CheckConstraint(
            "expires_at>created_at AND expires_at<=artifact_expires_at AND "
            "approval_expires_at>created_at AND approval_expires_at<=expires_at",
            name="ck_delivery_effects_expiry",
        ),
        CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL AND hard_deadline_at IS NULL) OR "
            "(lease_token IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND hard_deadline_at IS NOT NULL "
            "AND state IN ('DISPATCHING','INDETERMINATE'))",
            name="ck_delivery_effects_lease",
        ),
        CheckConstraint(
            "NOT quota_reserved OR quota_day IS NOT NULL", name="ck_delivery_effects_quota"
        ),
        Index("ix_delivery_effects_owner", "workspace_id", "actor_user_id", "created_at", "id"),
        Index("ix_delivery_effects_claim", "state", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    run_id: Mapped[UUID] = mapped_column(Uuid)
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    execution_hash: Mapped[str] = mapped_column(String(64))
    # Immutable receipt, intentionally surviving source artifact deletion/revocation.
    # Preparation and the fenced dispatch broker independently prove current ownership.
    artifact_id: Mapped[UUID] = mapped_column(Uuid)
    artifact_sha256: Mapped[str] = mapped_column(String(64))
    artifact_version_id: Mapped[str] = mapped_column(String(1024))
    artifact_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recipient_binding_id: Mapped[UUID] = mapped_column(Uuid)
    provider: Mapped[str] = mapped_column(String(100))
    sender: Mapped[str] = mapped_column(String(320))
    sender_identity_hash: Mapped[str] = mapped_column(String(64))
    template_version: Mapped[str] = mapped_column(String(100))
    standing_authorization_id: Mapped[UUID | None] = mapped_column(Uuid)
    logical_action: Mapped[str] = mapped_column(String(100))
    effect_key: Mapped[str] = mapped_column(String(64))
    payload_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20))
    state_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer)
    max_pending: Mapped[int] = mapped_column(Integer)
    reconciliation_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attempt_timeout_seconds: Mapped[int] = mapped_column(Integer)
    quota_policy_version: Mapped[str] = mapped_column(String(100))
    workspace_daily_limit: Mapped[int] = mapped_column(Integer)
    daily_limit: Mapped[int] = mapped_column(Integer)
    quota_day: Mapped[date | None] = mapped_column(Date)
    quota_reserved: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    reconcile_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hard_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryApproval(Base):
    __tablename__ = "delivery_approvals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "effect_id"],
            ["delivery_effects.workspace_id", "delivery_effects.id"],
            name="fk_delivery_approvals_effect",
            ondelete="CASCADE",
        ),
        UniqueConstraint("effect_id", name="uq_delivery_approvals_effect"),
        CheckConstraint(
            "state IN ('PENDING','APPROVED','DENIED','EXPIRED','CANCELLED')",
            name="ck_delivery_approvals_state",
        ),
        CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name="ck_delivery_approvals_hash"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    effect_id: Mapped[UUID] = mapped_column(Uuid)
    payload_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="PENDING", server_default="PENDING")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deciding_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    decision_key: Mapped[str | None] = mapped_column(String(128))
    decision_hash: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryAttempt(Base):
    __tablename__ = "delivery_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "effect_id"],
            ["delivery_effects.workspace_id", "delivery_effects.id"],
            name="fk_delivery_attempts_effect",
            ondelete="CASCADE",
        ),
        UniqueConstraint("effect_id", "number", name="uq_delivery_attempts_number"),
        CheckConstraint(
            "kind IN ('SEND','RECONCILE') AND number BETWEEN 1 AND 13 AND lease_epoch>0",
            name="ck_delivery_attempts_kind",
        ),
        CheckConstraint(
            "state IN ('RUNNING','ACCEPTED','NOT_ACCEPTED','INDETERMINATE','CANCELLED')",
            name="ck_delivery_attempts_state",
        ),
        CheckConstraint(
            "receipt IS NULL OR (jsonb_typeof(receipt)='object' "
            "AND octet_length(receipt::text)<=4096)",
            name="ck_delivery_attempts_receipt",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    effect_id: Mapped[UUID] = mapped_column(Uuid)
    number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    lease_epoch: Mapped[int] = mapped_column(Integer)
    lease_token: Mapped[UUID] = mapped_column(Uuid)
    worker_id: Mapped[str] = mapped_column(String(100))
    state: Mapped[str] = mapped_column(String(20), default="RUNNING", server_default="RUNNING")
    provider_message_id: Mapped[str | None] = mapped_column(String(255))
    provider_request_id: Mapped[str | None] = mapped_column(String(255))
    receipt: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    retry_key: Mapped[str | None] = mapped_column(String(128))
    retry_hash: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    dispatch_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryEvent(Base):
    __tablename__ = "delivery_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "effect_id"],
            ["delivery_effects.workspace_id", "delivery_effects.id"],
            name="fk_delivery_events_effect",
            ondelete="CASCADE",
        ),
        UniqueConstraint("effect_id", "sequence", name="uq_delivery_events_sequence"),
        CheckConstraint("sequence>0", name="ck_delivery_events_sequence"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    effect_id: Mapped[UUID] = mapped_column(Uuid)
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DeliveryWorkspaceQuotaWindow(Base):
    __tablename__ = "delivery_workspace_quota_windows"
    __table_args__ = (
        CheckConstraint(
            "daily_limit BETWEEN 1 AND 1000 AND reserved>=0 AND accepted>=0 AND "
            "indeterminate>=0 AND reserved+accepted+indeterminate<=daily_limit",
            name="ck_delivery_workspace_quota_bounds",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    policy_version: Mapped[str] = mapped_column(String(100))
    daily_limit: Mapped[int] = mapped_column(Integer)
    reserved: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    accepted: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    indeterminate: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
