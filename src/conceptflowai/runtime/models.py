"""Authoritative run state, attempts, wakeups, history and retention pins."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Computed,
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


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_runs_workspace_id"),
        UniqueConstraint(
            "workflow_id", "initiator_user_id", "idempotency_key", name="uq_runs_acceptance"
        ),
        UniqueConstraint("resumed_from_run_id", name="uq_runs_resume_source"),
        ForeignKeyConstraint(
            ["workspace_id", "resumed_from_run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_runs_resume_source",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "(resumed_from_run_id IS NULL) = (binding_run_id IS NULL) "
            "AND (resumed_from_run_id IS NULL OR "
            "(resumed_from_run_id <> id AND binding_run_id <> id))",
            name="ck_runs_resume_lineage",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "published_revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_runs_revision",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_runs_workflow",
        ),
        CheckConstraint("revision >= 0", name="ck_runs_revision_nonnegative"),
        CheckConstraint("workflow_id IS NOT NULL OR revision = 0", name="ck_runs_unsaved_preview"),
        Index(
            "uq_runs_unsaved_preview_acceptance",
            "workspace_id",
            "initiator_user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("workflow_id IS NULL"),
        ),
        CheckConstraint(
            "state IN ('QUEUED','RUNNING','CANCEL_REQUESTED','SUCCEEDED','FAILED','"
            "CANCELLED','EXPIRED')",
            name="ck_runs_state",
        ),
        CheckConstraint("state_version > 0", name="ck_runs_state_version"),
        CheckConstraint("max_attempts BETWEEN 1 AND 3", name="ck_runs_attempts"),
        CheckConstraint(
            "definition_hash ~ '^[0-9a-f]{64}$' AND execution_hash ~ "
            "'^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_runs_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(definition) = 'object' AND octet_length(definition::text) <= 1048576",
            name="ck_runs_definition",
        ),
        CheckConstraint(
            "jsonb_typeof(inputs) = 'object' AND octet_length(inputs::text) <= 262144",
            name="ck_runs_inputs",
        ),
        CheckConstraint(
            "outputs IS NULL OR (jsonb_typeof(outputs) = 'object' AND "
            "octet_length(outputs::text) <= 262144)",
            name="ck_runs_outputs",
        ),
        CheckConstraint(
            "jsonb_typeof(pinned_dependencies) = 'array' AND "
            "jsonb_array_length(pinned_dependencies) BETWEEN 1 AND 100",
            name="ck_runs_dependencies",
        ),
        CheckConstraint("jsonb_typeof(artifact_snapshots) = 'array'", name="ck_runs_artifacts"),
        CheckConstraint(
            "jsonb_typeof(connector_snapshots) = 'array' AND "
            "jsonb_array_length(connector_snapshots) <= 100",
            name="ck_runs_connectors",
        ),
        CheckConstraint("expires_at > created_at", name="ck_runs_expiry"),
        CheckConstraint(
            "state <> 'SUCCEEDED' OR (outputs IS NOT NULL AND error_code IS NULL "
            "AND finished_at IS NOT NULL)",
            name="ck_runs_success",
        ),
        Index("ix_runs_owner_list", "workspace_id", "initiator_user_id", "created_at", "id"),
        Index("ix_runs_reconcile", "state", "expires_at"),
        Index("ix_runs_reconcile_fair", "state", "last_reconciled_at", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    workflow_id: Mapped[UUID | None] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    published_revision: Mapped[int | None] = mapped_column(
        Integer, Computed("NULLIF(revision, 0)", persisted=True), deferred=True
    )
    initiator_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    resumed_from_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    binding_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    pinned_dependencies: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    definition_hash: Mapped[str] = mapped_column(String(64))
    execution_hash: Mapped[str] = mapped_column(String(64))
    artifact_snapshots: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    connector_snapshots: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    state: Mapped[str] = mapped_column(String(20), default="QUEUED", server_default="QUEUED")
    state_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    max_attempts: Mapped[int] = mapped_column(Integer)
    outputs: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunStep(Base):
    __tablename__ = "run_steps"
    __table_args__ = (
        UniqueConstraint("workspace_id", "run_id", "id", name="uq_run_steps_workspace_id"),
        UniqueConstraint("run_id", "node_id", name="uq_run_steps_node"),
        UniqueConstraint("run_id", "ordinal", name="uq_run_steps_ordinal"),
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_run_steps_run",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "ordinal >= 0 AND attempts BETWEEN 0 AND 3 AND wake_version >= 1",
            name="ck_run_steps_counts",
        ),
        CheckConstraint("timeout_seconds BETWEEN 1 AND 1800", name="ck_run_steps_timeout"),
        CheckConstraint(
            "state IN ('PENDING','READY','RUNNING','RETRY_WAIT','WAITING_APPROVAL',"
            "'SUCCEEDED','FAILED','CANCELLED','SKIPPED')",
            name="ck_run_steps_state",
        ),
        CheckConstraint(
            "(state = 'RUNNING' AND lease_token IS NOT NULL AND lease_expires_at "
            "IS NOT NULL AND hard_deadline_at IS NOT NULL) OR (state <> 'RUNNING' "
            "AND lease_token IS NULL AND lease_expires_at IS NULL AND "
            "hard_deadline_at IS NULL)",
            name="ck_run_steps_lease",
        ),
        CheckConstraint(
            "output IS NULL OR octet_length(output::text) <= 262144", name="ck_run_steps_output"
        ),
        CheckConstraint(
            "error_details IS NULL OR (jsonb_typeof(error_details) = 'object' "
            "AND octet_length(error_details::text) <= 4096)",
            name="ck_run_steps_error_details",
        ),
        CheckConstraint(
            "state <> 'SUCCEEDED' OR (output IS NOT NULL AND finished_at IS NOT "
            "NULL AND error_code IS NULL)",
            name="ck_run_steps_success",
        ),
        Index("ix_run_steps_claim", "state", "available_at", "run_id"),
        Index("ix_run_steps_lease", "state", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    node_id: Mapped[str] = mapped_column(String(100))
    ordinal: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    wake_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hard_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_details: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StepAttempt(Base):
    __tablename__ = "step_attempts"
    __table_args__ = (
        UniqueConstraint("step_id", "attempt_number", name="uq_step_attempts_number"),
        UniqueConstraint(
            "workspace_id", "run_id", "step_id", "id", name="uq_step_attempts_workspace_id"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "run_id", "step_id"],
            ["run_steps.workspace_id", "run_steps.run_id", "run_steps.id"],
            name="fk_step_attempts_step",
            ondelete="CASCADE",
        ),
        CheckConstraint("attempt_number BETWEEN 1 AND 3", name="ck_step_attempts_number"),
        CheckConstraint(
            "state IN ('RUNNING','SUCCEEDED','FAILED','CANCELLED')", name="ck_step_attempts_state"
        ),
        CheckConstraint(
            "input_digest IS NULL OR input_digest ~ '^[0-9a-f]{64}$'",
            name="ck_step_attempts_digest",
        ),
        CheckConstraint(
            "output IS NULL OR octet_length(output::text) <= 262144", name="ck_step_attempts_output"
        ),
        CheckConstraint(
            "error_details IS NULL OR (jsonb_typeof(error_details) = 'object' "
            "AND octet_length(error_details::text) <= 4096)",
            name="ck_step_attempts_error_details",
        ),
        CheckConstraint(
            "state <> 'SUCCEEDED' OR (output IS NOT NULL AND finished_at IS NOT "
            "NULL AND error_code IS NULL AND input_digest IS NOT NULL)",
            name="ck_step_attempts_success",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    step_id: Mapped[UUID] = mapped_column(Uuid)
    attempt_number: Mapped[int] = mapped_column(Integer)
    worker_id: Mapped[str] = mapped_column(String(100))
    lease_token: Mapped[UUID] = mapped_column(Uuid)
    state: Mapped[str] = mapped_column(String(16))
    input_digest: Mapped[str | None] = mapped_column(String(64))
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_details: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    hard_deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RuntimeOutbox(Base):
    __tablename__ = "runtime_outbox"
    __table_args__ = (
        UniqueConstraint("step_id", "wake_version", name="uq_runtime_outbox_wakeup"),
        ForeignKeyConstraint(
            ["workspace_id", "run_id", "step_id"],
            ["run_steps.workspace_id", "run_steps.run_id", "run_steps.id"],
            name="fk_runtime_outbox_step",
            ondelete="CASCADE",
        ),
        CheckConstraint("wake_version >= 1 AND attempts >= 0", name="ck_runtime_outbox_counts"),
        CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL)", name="ck_runtime_outbox_lease"
        ),
        Index("ix_runtime_outbox_due", "delivered_at", "available_at", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    step_id: Mapped[UUID] = mapped_column(Uuid)
    wake_version: Mapped[int] = mapped_column(Integer)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunEvent(Base):
    __tablename__ = "run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_run_events_sequence"),
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_run_events_run",
            ondelete="CASCADE",
        ),
        CheckConstraint("sequence > 0", name="ck_run_events_sequence"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(20))
    step_id: Mapped[UUID | None] = mapped_column(Uuid)
    node_id: Mapped[str | None] = mapped_column(String(100))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ArtifactReference(Base):
    __tablename__ = "artifact_references"
    __table_args__ = (
        UniqueConstraint("run_id", "artifact_id", name="uq_artifact_references_input"),
        ForeignKeyConstraint(
            ["workspace_id", "run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_artifact_references_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "artifact_id"],
            ["artifacts.workspace_id", "artifacts.id"],
            name="fk_artifact_references_artifact",
            ondelete="CASCADE",
        ),
        CheckConstraint("purpose = 'input'", name="ck_artifact_references_purpose"),
        Index("ix_artifact_references_retention", "artifact_id", "required_until"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    artifact_id: Mapped[UUID] = mapped_column(Uuid)
    purpose: Mapped[str] = mapped_column(String(16), default="input", server_default="input")
    required_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RuntimeWorkspaceCapacity(Base):
    __tablename__ = "runtime_workspace_capacity"
    __table_args__ = (
        CheckConstraint("active_runs BETWEEN 0 AND 10", name="ck_runtime_capacity_count"),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    active_runs: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
