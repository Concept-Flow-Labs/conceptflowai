"""Private, retained planning inputs with durable leases and exact usage accounting."""

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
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


class PlanningBudgetWindow(Base):
    __tablename__ = "planning_budget_windows"
    __table_args__ = (
        CheckConstraint(
            "token_limit > 0 AND (cost_limit_microusd IS NULL OR cost_limit_microusd > 0)",
            name="ck_planning_budget_limits",
        ),
        CheckConstraint(
            "reserved_tokens >= 0 AND charged_tokens >= 0 AND reserved_cost_microusd >= 0 "
            "AND charged_cost_microusd >= 0 AND unknown_cost_attempts >= 0",
            name="ck_planning_budget_counters",
        ),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    policy_version: Mapped[str] = mapped_column(String(100))
    token_limit: Mapped[int] = mapped_column(BigInteger)
    cost_limit_microusd: Mapped[int | None] = mapped_column(BigInteger)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    charged_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    reserved_cost_microusd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    charged_cost_microusd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    unknown_cost_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class PlanningJob(Base):
    __tablename__ = "planning_jobs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_planning_jobs_workspace_id"),
        UniqueConstraint("workspace_id", "actor_user_id", "id", name="uq_planning_jobs_actor_id"),
        UniqueConstraint(
            "workspace_id", "actor_user_id", "idempotency_key", name="uq_planning_jobs_acceptance"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "budget_day"],
            ["planning_budget_windows.workspace_id", "planning_budget_windows.day"],
            name="fk_planning_jobs_budget",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_planning_jobs_target",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "actor_user_id", "parent_job_id"],
            ["planning_jobs.workspace_id", "planning_jobs.actor_user_id", "planning_jobs.id"],
            name="fk_planning_jobs_parent",
        ),
        CheckConstraint(
            "state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED')",
            name="ck_planning_jobs_state",
        ),
        CheckConstraint(
            "result_kind IS NULL OR result_kind IN "
            "('CLARIFICATION','PROPOSAL','UNSUPPORTED','EXPLANATION')",
            name="ck_planning_jobs_kind",
        ),
        CheckConstraint(
            "(target_workflow_id IS NULL AND expected_draft_edit_token IS NULL) OR "
            "(target_workflow_id=workflow_id AND expected_draft_edit_token IS NOT NULL)",
            name="ck_planning_jobs_target",
        ),
        CheckConstraint(
            "state_version > 0 AND lease_epoch >= 0 AND attempts BETWEEN 0 AND max_attempts "
            "AND max_attempts BETWEEN 1 AND 3 AND timeout_seconds BETWEEN 1 AND 900",
            name="ck_planning_jobs_counts",
        ),
        CheckConstraint(
            "attempt_tokens > 0 AND reserved_tokens >= 0 AND charged_tokens >= 0 AND "
            "(attempt_cost_microusd IS NULL OR attempt_cost_microusd > 0) AND "
            "(reserved_cost_microusd IS NULL OR reserved_cost_microusd >= 0) AND "
            "(charged_cost_microusd IS NULL OR charged_cost_microusd >= 0)",
            name="ck_planning_jobs_usage",
        ),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$' AND input_hash ~ '^[0-9a-f]{64}$' AND "
            "prompt_hash ~ '^[0-9a-f]{64}$' AND schema_hash ~ '^[0-9a-f]{64}$' AND "
            "catalog_hash ~ '^[0-9a-f]{64}$' AND context_hash ~ '^[0-9a-f]{64}$' AND "
            "(result_hash IS NULL OR result_hash ~ '^[0-9a-f]{64}$')",
            name="ck_planning_jobs_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(input_metadata)='object' AND octet_length(input_metadata::text)<=16384 "
            "AND jsonb_typeof(consent_scope)='object' AND octet_length(consent_scope::text)<=16384",
            name="ck_planning_jobs_metadata",
        ),
        CheckConstraint(
            "(state='RUNNING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND hard_deadline_at IS NOT NULL) OR (state<>'RUNNING' AND lease_token IS NULL "
            "AND lease_expires_at IS NULL AND hard_deadline_at IS NULL)",
            name="ck_planning_jobs_lease",
        ),
        CheckConstraint(
            "state<>'SUCCEEDED' OR (result_kind IS NOT NULL AND result_hash IS NOT NULL "
            "AND error_code IS NULL AND finished_at IS NOT NULL)",
            name="ck_planning_jobs_success",
        ),
        CheckConstraint(
            "(applied_at IS NULL AND applied_workflow_id IS NULL AND "
            "applied_draft_edit_token IS NULL) OR (applied_at IS NOT NULL AND "
            "applied_workflow_id=workflow_id AND applied_draft_edit_token IS NOT NULL "
            "AND state='SUCCEEDED' AND result_kind='PROPOSAL')",
            name="ck_planning_jobs_application",
        ),
        CheckConstraint(
            "expires_at>created_at AND retain_until>=expires_at AND "
            "retain_until<=created_at+interval '30 days'",
            name="ck_planning_jobs_retention",
        ),
        Index("ix_planning_jobs_owner", "workspace_id", "actor_user_id", "created_at", "id"),
        Index("ix_planning_jobs_claim", "state", "available_at", "created_at"),
        Index("ix_planning_jobs_lease", "state", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    budget_day: Mapped[date] = mapped_column(Date)
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    target_workflow_id: Mapped[UUID | None] = mapped_column(Uuid)
    expected_draft_edit_token: Mapped[str | None] = mapped_column(String(36))
    parent_job_id: Mapped[UUID | None] = mapped_column(Uuid)
    provider: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(200))
    policy_version: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(100))
    prompt_hash: Mapped[str] = mapped_column(String(64))
    schema_hash: Mapped[str] = mapped_column(String(64))
    catalog_hash: Mapped[str] = mapped_column(String(64))
    context_hash: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str] = mapped_column(String(64))
    input_metadata: Mapped[dict[str, Any]] = mapped_column(JSONB)
    consent_scope: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="QUEUED", server_default="QUEUED")
    state_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer)
    timeout_seconds: Mapped[int] = mapped_column(Integer)
    attempt_tokens: Mapped[int] = mapped_column(BigInteger)
    attempt_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger)
    charged_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    reserved_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    charged_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    usage_anomaly: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    result_kind: Mapped[str | None] = mapped_column(String(20))
    result_hash: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(64))
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hard_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retain_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_workflow_id: Mapped[UUID | None] = mapped_column(Uuid)
    applied_draft_edit_token: Mapped[str | None] = mapped_column(String(36))


class PlanningPayload(Base):
    __tablename__ = "planning_payloads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["planning_jobs.workspace_id", "planning_jobs.id"],
            name="fk_planning_payloads_job",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "jsonb_typeof(input_payload)='object' AND "
            "octet_length(input_payload::text)<=262144 AND (result IS NULL OR "
            "(jsonb_typeof(result)='object' AND octet_length(result::text)<=1048576))",
            name="ck_planning_payloads_size",
        ),
        CheckConstraint(
            "checkpoint IS NULL OR (jsonb_typeof(checkpoint)='object' AND "
            "octet_length(checkpoint::text)<=262144)",
            name="ck_planning_payloads_checkpoint",
        ),
        Index("ix_planning_payloads_retention", "retain_until"),
    )

    job_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    input_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    checkpoint: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    retain_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PlanningAttempt(Base):
    __tablename__ = "planning_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["planning_jobs.workspace_id", "planning_jobs.id"],
            name="fk_planning_attempts_job",
            ondelete="CASCADE",
        ),
        UniqueConstraint("job_id", "number", name="uq_planning_attempts_number"),
        CheckConstraint(
            "request_context_hash ~ '^[0-9a-f]{64}$'", name="ck_planning_attempts_context"
        ),
        CheckConstraint(
            "number BETWEEN 1 AND 3 AND lease_epoch>0", name="ck_planning_attempts_number"
        ),
        CheckConstraint(
            "state IN ('RUNNING','SUCCEEDED','FAILED','CANCELLED','EXPIRED') AND "
            "settlement_state IN ('RESERVED','KNOWN','UNKNOWN')",
            name="ck_planning_attempts_state",
        ),
        CheckConstraint(
            "charged_tokens>=0 AND (charged_cost_microusd IS NULL OR "
            "charged_cost_microusd>=0) AND (usage IS NULL OR "
            "(jsonb_typeof(usage)='object' AND octet_length(usage::text)<=4096))",
            name="ck_planning_attempts_usage",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    job_id: Mapped[UUID] = mapped_column(Uuid)
    number: Mapped[int] = mapped_column(Integer)
    lease_epoch: Mapped[int] = mapped_column(Integer)
    lease_token: Mapped[UUID] = mapped_column(Uuid)
    worker_id: Mapped[str] = mapped_column(String(100))
    request_context_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="RUNNING", server_default="RUNNING")
    settlement_state: Mapped[str] = mapped_column(
        String(16), default="RESERVED", server_default="RESERVED"
    )
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    charged_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    charged_cost_microusd: Mapped[int | None] = mapped_column(BigInteger)
    cost_unknown: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    provider_request_id: Mapped[str | None] = mapped_column(String(255))
    error_code: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
