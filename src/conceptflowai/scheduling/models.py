"""Immutable recurring authority, fresh-input receipts and occurrence history."""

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


class InputCollection(Base):
    __tablename__ = "input_collections"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_input_collections_owner"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_input_collections_command"
        ),
        CheckConstraint(
            "state IN ('ACTIVE','PAUSED') AND state_version>0 AND policy_version=1",
            name="ck_input_collections_state",
        ),
        CheckConstraint(
            "source_format IN ('csv','xlsx') AND max_size_bytes BETWEEN 1 AND 26214400",
            name="ck_input_collections_format",
        ),
        CheckConstraint(
            "(source_format='csv' AND sheet_name IS NULL AND header_row=1) OR "
            "(source_format='xlsx' AND sheet_name IS NOT NULL AND char_length(sheet_name)"
            " BETWEEN 1 AND 31 AND header_row BETWEEN 1 AND 20)",
            name="ck_input_collections_selection",
        ),
        CheckConstraint(
            "policy_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_input_collections_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(required_columns)='array' AND jsonb_array_length(required_columns)<=200",
            name="ck_input_collections_columns",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(200))
    source_format: Mapped[str] = mapped_column(String(10))
    required_columns: Mapped[list[str]] = mapped_column(JSONB)
    sheet_name: Mapped[str | None] = mapped_column(String(200))
    header_row: Mapped[int] = mapped_column(Integer)
    max_size_bytes: Mapped[int] = mapped_column(Integer)
    policy_version: Mapped[int] = mapped_column(Integer, default=1)
    policy_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="ACTIVE")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InputItem(Base):
    __tablename__ = "input_items"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_input_items_workspace"),
        UniqueConstraint("collection_id", "artifact_id", name="uq_input_items_artifact"),
        UniqueConstraint("collection_id", "idempotency_key", name="uq_input_items_command"),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "collection_id"],
            [
                "input_collections.workspace_id",
                "input_collections.owner_user_id",
                "input_collections.id",
            ],
            name="fk_input_items_collection",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "state IN ('AVAILABLE','RESERVED','CONSUMED','QUARANTINED','NEEDS_ATTENTION')"
            " AND state_version>0",
            name="ck_input_items_state",
        ),
        CheckConstraint(
            "artifact_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND "
            "artifact_size_bytes BETWEEN 1 AND 26214400",
            name="ck_input_items_receipt",
        ),
        CheckConstraint("row_count BETWEEN 0 AND 10000", name="ck_input_items_rows"),
        Index("ix_input_items_fifo", "collection_id", "state", "finalized_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    collection_id: Mapped[UUID] = mapped_column(Uuid)
    # A revoked membership can delete the artifact without destroying this audit receipt.
    artifact_ref_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("artifacts.id", ondelete="SET NULL")
    )
    artifact_id: Mapped[UUID] = mapped_column(Uuid)
    artifact_version_id: Mapped[str] = mapped_column(String(1024))
    artifact_sha256: Mapped[str] = mapped_column(String(64))
    artifact_size_bytes: Mapped[int] = mapped_column(Integer)
    media_type: Mapped[str] = mapped_column(String(128))
    columns: Mapped[list[str]] = mapped_column(JSONB)
    row_count: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(20), default="AVAILABLE")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    reserved_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    error_code: Mapped[str | None] = mapped_column(String(64))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    finalized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScheduleBinding(Base):
    __tablename__ = "schedule_bindings"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_schedule_bindings_owner"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_schedule_bindings_command"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "collection_id"],
            [
                "input_collections.workspace_id",
                "input_collections.owner_user_id",
                "input_collections.id",
            ],
            name="fk_schedule_bindings_collection",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_schedule_bindings_revision",
        ),
        CheckConstraint(
            "state IN ('DRAFT','ACTIVE','PAUSED','NEEDS_ATTENTION') AND state_version>0 "
            "AND collection_policy_version=1",
            name="ck_schedule_bindings_state",
        ),
        CheckConstraint(
            "execution_hash ~ '^[0-9a-f]{64}$' AND collection_policy_hash ~ "
            "'^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ "
            "'^[0-9a-f]{64}$'",
            name="ck_schedule_bindings_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(recurrence)='object' AND octet_length(recurrence::text)<=4096",
            name="ck_schedule_bindings_recurrence",
        ),
        CheckConstraint(
            "state<>'ACTIVE' OR (next_due_at IS NOT NULL AND authorized_at IS NOT NULL)",
            name="ck_schedule_bindings_active",
        ),
        CheckConstraint(
            "misfire_grace_seconds BETWEEN 0 AND 900 AND run_timeout_seconds BETWEEN 1 AND 1800 "
            "AND max_active_runs BETWEEN 1 AND 10 "
            "AND max_artifact_bytes BETWEEN 1 AND 104857600",
            name="ck_schedule_bindings_limits",
        ),
        Index("ix_schedule_bindings_due", "state", "next_due_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    execution_hash: Mapped[str] = mapped_column(String(64))
    collection_id: Mapped[UUID] = mapped_column(Uuid)
    collection_policy_version: Mapped[int] = mapped_column(Integer)
    collection_policy_hash: Mapped[str] = mapped_column(String(64))
    misfire_grace_seconds: Mapped[int] = mapped_column(Integer)
    run_timeout_seconds: Mapped[int] = mapped_column(Integer)
    max_active_runs: Mapped[int] = mapped_column(Integer)
    max_artifact_bytes: Mapped[int] = mapped_column(Integer)
    source_node_id: Mapped[str] = mapped_column(String(100))
    input_pointer: Mapped[str] = mapped_column(String(300))
    recurrence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    scope_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="DRAFT")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScheduleOccurrence(Base):
    __tablename__ = "schedule_occurrences"
    __table_args__ = (
        UniqueConstraint("binding_id", "scheduled_for", name="uq_schedule_occurrence_slot"),
        UniqueConstraint("run_id", name="uq_schedule_occurrence_run"),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "binding_id"],
            [
                "schedule_bindings.workspace_id",
                "schedule_bindings.owner_user_id",
                "schedule_bindings.id",
            ],
            name="fk_schedule_occurrence_binding",
        ),
        CheckConstraint(
            "state IN ('ADMITTING','ACCEPTED','SKIPPED') AND binding_version>0 AND "
            "skipped_count>=0",
            name="ck_schedule_occurrence_state",
        ),
        CheckConstraint(
            "jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=16384",
            name="ck_schedule_occurrence_snapshot",
        ),
        Index("ix_schedule_occurrences_history", "binding_id", "scheduled_for", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    binding_id: Mapped[UUID] = mapped_column(Uuid)
    binding_version: Mapped[int] = mapped_column(Integer)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(20))
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64))
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runs.id", deferrable=True, initially="DEFERRED")
    )
    item_id: Mapped[UUID | None] = mapped_column(ForeignKey("input_items.id"))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RunInputAssignment(Base):
    __tablename__ = "run_input_assignments"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_run_input_assignment_run"),
        Index(
            "uq_run_input_assignment_item",
            "item_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        CheckConstraint(
            "consumed_at IS NULL OR released_at IS NULL", name="ck_run_input_assignment_disposition"
        ),
        CheckConstraint(
            "jsonb_typeof(source_snapshot)='object' AND jsonb_typeof(consumption_receipt)='object'",
            name="ck_run_input_assignment_receipts",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    collection_id: Mapped[UUID] = mapped_column(ForeignKey("input_collections.id"))
    item_id: Mapped[UUID] = mapped_column(ForeignKey("input_items.id"))
    occurrence_id: Mapped[UUID] = mapped_column(ForeignKey("schedule_occurrences.id"))
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey("runs.id", deferrable=True, initially="DEFERRED")
    )
    source_node_id: Mapped[str] = mapped_column(String(100))
    input_pointer: Mapped[str] = mapped_column(String(300))
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    consumption_receipt: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
