"""Retained owner-reviewed workspace deletion intent; physical purge is separate."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from conceptflowai.tenancy.models import Base


class WorkspaceDeletionJob(Base):
    __tablename__ = "workspace_deletion_jobs"
    __table_args__ = (
        UniqueConstraint("workspace_id", name="uq_workspace_deletion_scope"),
        UniqueConstraint("generation", name="uq_workspace_deletion_generation"),
        CheckConstraint(
            "state IN ('FENCED','PURGING','COMPLETED','NEEDS_ATTENTION') AND "
            "phase IN ('AWAITING_OPERATOR','OBJECTS','CONTENT','VERIFY','COMPLETE') "
            "AND state_version>=1",
            name="ck_workspace_deletion_stage",
        ),
        CheckConstraint(
            "plan_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_workspace_deletion_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(reviewed_plan)='object' AND octet_length(reviewed_plan::text)<=16384",
            name="ck_workspace_deletion_plan",
        ),
        CheckConstraint("not_before>=requested_at", name="ck_workspace_deletion_deadline"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # Immutable scope survives eventual physical workspace/membership removal;
    # the INSERT policy proves current ownership without retaining a workspace FK.
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    generation: Mapped[UUID] = mapped_column(Uuid, default=uuid4)
    policy_version: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="FENCED")
    phase: Mapped[str] = mapped_column(String(32), default="AWAITING_OPERATOR")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    plan_hash: Mapped[str] = mapped_column(String(64))
    reviewed_plan: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NotificationRead(Base):
    """Recipient-only dedupe/read receipt, containing no copied source payload."""

    __tablename__ = "notification_reads"
    __table_args__ = (
        CheckConstraint("event_key ~ '^[0-9a-f]{64}$'", name="ck_notification_read_key"),
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    recipient_user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    event_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    read_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WorkspacePurgeClaim(Base):
    """Minimal operator erasure scope, including journal replay before a job backup."""

    __tablename__ = "workspace_purge_claims"
    __table_args__ = (
        UniqueConstraint("workspace_id", name="uq_workspace_purge_scope"),
        UniqueConstraint("generation", name="uq_workspace_purge_generation"),
        CheckConstraint(
            "state IN ('FENCED','PURGING','COMPLETED','NEEDS_ATTENTION') AND "
            "phase IN ('AWAITING_OPERATOR','OBJECTS','CONTENT','VERIFY','COMPLETE') "
            "AND state_version>=1 AND lease_epoch>=0 AND origin IN ('REQUEST','REPLAY')",
            name="ck_workspace_purge_stage",
        ),
        CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL) OR "
            "(lease_token IS NOT NULL AND lease_expires_at IS NOT NULL AND state='PURGING')",
            name="ck_workspace_purge_lease",
        ),
        CheckConstraint(
            "journal_entry_hash ~ '^[0-9a-f]{64}$' AND journal_sequence>=1 "
            "AND watermark_sequence>=journal_sequence AND watermark_hash ~ '^[0-9a-f]{64}$' "
            "AND char_length(journal_key_id) BETWEEN 1 AND 100 AND not_before>=requested_at",
            name="ck_workspace_purge_journal",
        ),
    )
    # The external journal may predate every deletion row in a restored backup.
    # Admission functions prove exact scope without inventing owner foreign keys.
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    generation: Mapped[UUID] = mapped_column(Uuid)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    origin: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    phase: Mapped[str] = mapped_column(String(32))
    state_version: Mapped[int] = mapped_column(Integer)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_epoch: Mapped[int] = mapped_column(Integer)
    journal_entry_hash: Mapped[str] = mapped_column(String(64))
    journal_sequence: Mapped[int] = mapped_column(Integer)
    journal_key_id: Mapped[str] = mapped_column(String(100))
    watermark_sequence: Mapped[int] = mapped_column(Integer)
    watermark_hash: Mapped[str] = mapped_column(String(64))
    storage_writers_drained_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_calls_drained_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    objects_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
