"""Tenant workflow identities, editable drafts and immutable publication snapshots."""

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
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from conceptflowai.tenancy.models import Base


class Workflow(Base):
    __tablename__ = "workflows"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_workflows_workspace_id"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_workflows_creation"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "id", "published_revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
            name="fk_workflows_published_revision",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("length(name) > 0", name="ck_workflows_name"),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_workflows_request_hash"),
        CheckConstraint("length(idempotency_key) > 0", name="ck_workflows_idempotency_key"),
        CheckConstraint(
            "published_revision IS NULL OR published_revision > 0", name="ck_workflows_revision"
        ),
        CheckConstraint(
            "lifecycle_state IN ('ACTIVE','ARCHIVED') AND lifecycle_version>0 AND "
            "((lifecycle_state='ACTIVE' AND archived_at IS NULL) OR "
            "(lifecycle_state='ARCHIVED' AND archived_at IS NOT NULL))",
            name="ck_workflows_lifecycle",
        ),
        CheckConstraint(
            "deleted_at IS NULL OR lifecycle_state='ARCHIVED'", name="ck_workflows_deleted"
        ),
        Index("ix_workflows_workspace_list", "workspace_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(2000))
    published_revision: Mapped[int | None] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lifecycle_state: Mapped[str] = mapped_column(
        String(16), default="ACTIVE", server_default="ACTIVE"
    )
    lifecycle_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowLifecycleCommand(Base):
    __tablename__ = "workflow_lifecycle_commands"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_workflow_lifecycle_workflow",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "workflow_id", "actor_user_id", "idempotency_key", name="uq_workflow_lifecycle_command"
        ),
        UniqueConstraint("workflow_id", "lifecycle_version", name="uq_workflow_lifecycle_version"),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$' AND length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_workflow_lifecycle_command",
        ),
        CheckConstraint(
            "lifecycle_state IN ('ACTIVE','ARCHIVED') AND lifecycle_version>1 AND "
            "((lifecycle_state='ACTIVE' AND archived_at IS NULL) OR "
            "(lifecycle_state='ARCHIVED' AND archived_at IS NOT NULL))",
            name="ck_workflow_lifecycle_result",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    actor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    lifecycle_state: Mapped[str] = mapped_column(String(16))
    lifecycle_version: Mapped[int] = mapped_column(Integer)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkflowDraft(Base):
    __tablename__ = "workflow_drafts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_workflow_drafts_workflow",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "jsonb_typeof(definition) = 'object'", name="ck_workflow_drafts_definition"
        ),
        CheckConstraint(
            "octet_length(definition::text) <= 1048576", name="ck_workflow_drafts_size"
        ),
        CheckConstraint(
            "COALESCE(definition->>'workflow_id' = 'wf_' "
            "|| replace(workflow_id::text, '-', '') "
            "AND definition->'revision' = '0'::jsonb, false)",
            name="ck_workflow_drafts_identity",
        ),
    )

    workflow_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    draft_edit_token: Mapped[str] = mapped_column(String(36))
    last_editor_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkflowRevision(Base):
    __tablename__ = "workflow_revisions"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "workflow_id", "revision", name="uq_workflow_revisions_number"
        ),
        UniqueConstraint(
            "workflow_id",
            "publisher_user_id",
            "idempotency_key",
            name="uq_workflow_revisions_publication",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_workflow_revisions_workflow",
            ondelete="CASCADE",
        ),
        CheckConstraint("revision > 0", name="ck_workflow_revisions_number"),
        CheckConstraint(
            "jsonb_typeof(definition) = 'object'", name="ck_workflow_revisions_definition"
        ),
        CheckConstraint(
            "octet_length(definition::text) <= 1048576", name="ck_workflow_revisions_size"
        ),
        CheckConstraint(
            "COALESCE(definition->>'workflow_id' = 'wf_' "
            "|| replace(workflow_id::text, '-', '') "
            "AND definition->'revision' = to_jsonb(revision), false)",
            name="ck_workflow_revisions_identity",
        ),
        CheckConstraint(
            "definition_hash ~ '^[0-9a-f]{64}$'", name="ck_workflow_revisions_definition_hash"
        ),
        CheckConstraint(
            "execution_hash ~ '^[0-9a-f]{64}$'", name="ck_workflow_revisions_execution_hash"
        ),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'", name="ck_workflow_revisions_request_hash"
        ),
        CheckConstraint(
            "jsonb_typeof(pinned_dependencies) = 'array' "
            "AND jsonb_array_length(pinned_dependencies) BETWEEN 1 AND 100",
            name="ck_workflow_revisions_dependencies",
        ),
        CheckConstraint(
            "length(idempotency_key) > 0", name="ck_workflow_revisions_idempotency_key"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workflow_id: Mapped[UUID] = mapped_column(Uuid)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    definition_hash: Mapped[str] = mapped_column(String(64))
    execution_hash: Mapped[str] = mapped_column(String(64))
    pinned_dependencies: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    publisher_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    source_draft_edit_token: Mapped[str] = mapped_column(String(36))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
