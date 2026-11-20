"""Owned, revision-pinned JSON admission authority and durable command receipts."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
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


class JsonTrigger(Base):
    __tablename__ = "json_triggers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_json_triggers_owner"),
        UniqueConstraint(
            "workflow_id", "owner_user_id", "idempotency_key", name="uq_json_triggers_create"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_json_triggers_revision",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('webhook','timer') AND state IN "
            "('DRAFT','ACTIVE','PAUSED','REVOKED','NEEDS_ATTENTION') AND state_version>0",
            name="ck_json_triggers_state",
        ),
        CheckConstraint(
            "definition_hash ~ '^[0-9a-f]{64}$' AND execution_hash ~ '^[0-9a-f]{64}$' AND "
            "input_schema_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND "
            "request_hash ~ '^[0-9a-f]{64}$' AND length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_json_triggers_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(inputs)='object' AND octet_length(inputs::text)<=262144 AND "
            "((kind='webhook' AND token_hash IS NOT NULL AND token_hash ~ '^[0-9a-f]{64}$' "
            "AND recurrence IS NULL "
            "AND inputs='{}'::jsonb) OR (kind='timer' AND token_hash IS NULL "
            "AND recurrence IS NOT NULL AND "
            "jsonb_typeof(recurrence)='object' AND octet_length(recurrence::text)<=4096))",
            name="ck_json_triggers_kind",
        ),
        CheckConstraint(
            "(state='ACTIVE' AND authorized_at IS NOT NULL AND "
            "((kind='timer' AND next_due_at IS NOT NULL) OR "
            "(kind='webhook' AND next_due_at IS NULL))) OR "
            "(state<>'ACTIVE' AND next_due_at IS NULL AND authorized_at IS NULL)",
            name="ck_json_triggers_authority",
        ),
        CheckConstraint(
            "run_timeout_seconds BETWEEN 1 AND 1800 AND max_active_runs BETWEEN 1 AND 10 "
            "AND max_artifact_bytes BETWEEN 1 AND 104857600 "
            "AND misfire_grace_seconds BETWEEN 0 AND 900",
            name="ck_json_triggers_limits",
        ),
        Index("ix_json_triggers_due", "state", "kind", "next_due_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))
    definition_hash: Mapped[str] = mapped_column(String(64))
    execution_hash: Mapped[str] = mapped_column(String(64))
    input_schema_hash: Mapped[str] = mapped_column(String(64))
    scope_hash: Mapped[str] = mapped_column(String(64))
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    recurrence: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    token_hash: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="DRAFT")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    run_timeout_seconds: Mapped[int] = mapped_column(Integer)
    max_active_runs: Mapped[int] = mapped_column(Integer)
    max_artifact_bytes: Mapped[int] = mapped_column(Integer)
    misfire_grace_seconds: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JsonTriggerCommand(Base):
    __tablename__ = "json_trigger_commands"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "trigger_id"],
            ["json_triggers.workspace_id", "json_triggers.owner_user_id", "json_triggers.id"],
            name="fk_json_trigger_commands_owner",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_json_trigger_commands_run",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("trigger_id", "idempotency_key", name="uq_json_trigger_commands_key"),
        UniqueConstraint("trigger_id", "scheduled_for", name="uq_json_trigger_commands_slot"),
        CheckConstraint(
            "kind IN ('activate','pause','revoke','webhook','timer') AND "
            "state IN ('APPLIED','ADMITTING','ADMITTED','SKIPPED') AND trigger_version>0 "
            "AND request_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' "
            "AND length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_json_trigger_commands_scope",
        ),
        CheckConstraint(
            "jsonb_typeof(result)='object' AND octet_length(result::text)<=16384",
            name="ck_json_trigger_commands_result",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    trigger_id: Mapped[UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(16))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    trigger_version: Mapped[int] = mapped_column(Integer)
    scope_hash: Mapped[str] = mapped_column(String(64))
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    state: Mapped[str] = mapped_column(String(16))
    result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
