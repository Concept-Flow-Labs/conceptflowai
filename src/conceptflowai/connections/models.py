"""Credential-free source authority, immutable receipts and bounded import ledgers."""

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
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


class SourceConnection(Base):
    __tablename__ = "source_connections"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_source_connections_owner"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_source_connections_command"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "collection_id"],
            [
                "input_collections.workspace_id",
                "input_collections.owner_user_id",
                "input_collections.id",
            ],
            name="fk_source_connections_collection",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "replaces_connection_id"],
            [
                "source_connections.workspace_id",
                "source_connections.owner_user_id",
                "source_connections.id",
            ],
            name="fk_source_connections_replaces",
        ),
        CheckConstraint(
            "provider='imap' AND state IN ('DRAFT','ACTIVE','PAUSED','REVOKED','NEEDS_AUTH') "
            "AND state_version>0 AND revocation_generation>0 AND credential_version>0 "
            "AND collection_policy_version=1 AND authorized_role IN ('owner','admin','builder')",
            name="ck_source_connections_state",
        ),
        CheckConstraint(
            "policy_id ~ '^[a-z][a-z0-9_-]{0,63}$' AND policy_hash ~ '^[0-9a-f]{64}$' "
            "AND source_identity ~ '^[0-9a-f]{64}$' AND collection_policy_hash ~ '^[0-9a-f]{64}$' "
            "AND scope_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_source_connections_hash",
        ),
        CheckConstraint(
            "daily_request_limit BETWEEN 1 AND 10000 AND max_messages_per_import BETWEEN 1 AND 5 "
            "AND max_import_bytes BETWEEN 1 AND 26214400 "
            "AND requests_per_operation BETWEEN 1 AND 40 "
            "AND grant_max_days BETWEEN 1 AND 90 AND start_mode IN ('new_only','existing')",
            name="ck_source_connections_limits",
        ),
        CheckConstraint(
            "expires_at>created_at AND expires_at<=created_at+grant_max_days*interval '24 hours' "
            "AND (state<>'ACTIVE' OR authorized_at IS NOT NULL)",
            name="ck_source_connections_expiry",
        ),
        CheckConstraint(
            "cursor IS NULL OR (jsonb_typeof(cursor)='object' "
            "AND octet_length(cursor::text)<=2048)",
            name="ck_source_connections_cursor",
        ),
        CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="ck_source_connections_name"),
        CheckConstraint(
            "poll_every_minutes IS NULL OR (poll_every_minutes BETWEEN 5 AND 1440 AND "
            "((1440+poll_every_minutes-1)/poll_every_minutes) * "
            "((1+max_messages_per_import)*requests_per_operation)<=daily_request_limit)",
            name="ck_source_connections_poll_budget",
        ),
        CheckConstraint(
            "(poll_every_minutes IS NULL AND next_poll_at IS NULL) OR "
            "(poll_every_minutes IS NOT NULL AND ((state='ACTIVE' AND next_poll_at IS NOT NULL) "
            "OR (state<>'ACTIVE' AND next_poll_at IS NULL)))",
            name="ck_source_connections_poll_state",
        ),
        Index("ix_source_connections_poll_due", "state", "next_poll_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(20), default="imap")
    policy_id: Mapped[str] = mapped_column(String(64))
    policy_hash: Mapped[str] = mapped_column(String(64))
    source_identity: Mapped[str] = mapped_column(String(64))
    credential_version: Mapped[int] = mapped_column(Integer)
    collection_id: Mapped[UUID] = mapped_column(Uuid)
    collection_policy_version: Mapped[int] = mapped_column(Integer)
    collection_policy_hash: Mapped[str] = mapped_column(String(64))
    authorized_role: Mapped[str] = mapped_column(String(20))
    daily_request_limit: Mapped[int] = mapped_column(Integer)
    max_messages_per_import: Mapped[int] = mapped_column(Integer)
    max_import_bytes: Mapped[int] = mapped_column(Integer)
    requests_per_operation: Mapped[int] = mapped_column(Integer)
    grant_max_days: Mapped[int] = mapped_column(Integer)
    start_mode: Mapped[str] = mapped_column(String(16), default="new_only")
    poll_every_minutes: Mapped[int | None] = mapped_column(Integer)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scope_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="DRAFT")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    revocation_generation: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaces_connection_id: Mapped[UUID | None] = mapped_column(Uuid)
    cursor: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SourceImportJob(Base):
    __tablename__ = "source_import_jobs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_source_import_jobs_owner"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_source_import_jobs_command"
        ),
        UniqueConstraint("poll_occurrence_id", name="uq_source_import_jobs_poll"),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "connection_id"],
            [
                "source_connections.workspace_id",
                "source_connections.owner_user_id",
                "source_connections.id",
            ],
            name="fk_source_import_jobs_connection",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "retry_of_job_id"],
            [
                "source_import_jobs.workspace_id",
                "source_import_jobs.owner_user_id",
                "source_import_jobs.id",
            ],
            name="fk_source_import_jobs_retry",
        ),
        CheckConstraint(
            "state IN ('QUEUED','RUNNING','WAITING_SCAN','FINALIZING','SUCCEEDED','FAILED',"
            "'CANCELLED','NEEDS_ATTENTION') AND state_version>0 AND attempts BETWEEN 0 AND 1 "
            "AND connection_version>0 AND revocation_generation>0",
            name="ck_source_import_jobs_state",
        ),
        CheckConstraint(
            "scope_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND "
            "request_allowance BETWEEN 1 AND 240 AND max_active_imports BETWEEN 1 AND 5",
            name="ck_source_import_jobs_scope",
        ),
        CheckConstraint(
            "reservation_state IN ('NONE','RESERVED','CHARGED','RELEASED') AND "
            "((reservation_state='NONE' AND request_day IS NULL) OR "
            "(reservation_state<>'NONE' AND request_day IS NOT NULL))",
            name="ck_source_import_jobs_reservation",
        ),
        CheckConstraint(
            "(state IN ('RUNNING','FINALIZING') AND lease_token IS NOT NULL AND "
            "lease_expires_at IS NOT NULL AND lease_expires_at<=expires_at) OR "
            "(state NOT IN ('RUNNING','FINALIZING') AND lease_token IS NULL "
            "AND lease_expires_at IS NULL)",
            name="ck_source_import_jobs_lease",
        ),
        CheckConstraint(
            "(state IN ('QUEUED','RUNNING','WAITING_SCAN','FINALIZING') AND capacity_held) OR "
            "(state IN ('SUCCEEDED','FAILED','CANCELLED','NEEDS_ATTENTION') AND NOT capacity_held)",
            name="ck_source_import_jobs_capacity",
        ),
        CheckConstraint(
            "file_count BETWEEN 0 AND 100 AND total_bytes BETWEEN 0 AND 26214400 "
            "AND jsonb_typeof(started_uids)='array' AND jsonb_array_length(started_uids)<=5 "
            "AND jsonb_typeof(completed_uids)='array' AND jsonb_array_length(completed_uids)<=5 "
            "AND (page_items IS NULL OR (jsonb_typeof(page_items)='array' AND "
            "jsonb_array_length(page_items)<=5 AND octet_length(page_items::text)<=4096))",
            name="ck_source_import_jobs_page",
        ),
        CheckConstraint(
            "(cursor_before IS NULL OR (jsonb_typeof(cursor_before)='object' AND "
            "octet_length(cursor_before::text)<=2048)) AND "
            "(cursor_after IS NULL OR (jsonb_typeof(cursor_after)='object' AND "
            "octet_length(cursor_after::text)<=2048))",
            name="ck_source_import_jobs_cursor",
        ),
        Index(
            "uq_source_import_jobs_active_connection",
            "connection_id",
            unique=True,
            postgresql_where=text("state IN ('QUEUED','RUNNING','WAITING_SCAN','FINALIZING')"),
        ),
        Index("ix_source_import_jobs_claim", "state", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    connection_id: Mapped[UUID] = mapped_column(Uuid)
    connection_version: Mapped[int] = mapped_column(Integer)
    revocation_generation: Mapped[int] = mapped_column(Integer)
    scope_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20), default="QUEUED")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    retry_of_job_id: Mapped[UUID | None] = mapped_column(Uuid)
    poll_occurrence_id: Mapped[UUID | None] = mapped_column(Uuid)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    request_allowance: Mapped[int] = mapped_column(Integer)
    max_active_imports: Mapped[int] = mapped_column(Integer, default=1)
    capacity_held: Mapped[bool] = mapped_column(default=True)
    request_day: Mapped[date | None] = mapped_column(Date)
    reservation_state: Mapped[str] = mapped_column(String(16), default="NONE")
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cursor_before: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    cursor_after: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    page_items: Mapped[list[dict[str, int]] | None] = mapped_column(JSONB(none_as_null=True))
    page_started: Mapped[bool] = mapped_column(default=False)
    started_uids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    completed_uids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    inflight_uid: Mapped[int | None] = mapped_column(BigInteger)
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    total_bytes: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0)
    worker_id: Mapped[str | None] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SourceImportFile(Base):
    __tablename__ = "source_import_files"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "owner_user_id", "id", name="uq_source_import_files_owner"
        ),
        UniqueConstraint(
            "workspace_id",
            "owner_user_id",
            "collection_id",
            "source_identity",
            "uidvalidity",
            "uid",
            "part",
            name="uq_source_import_files_receipt",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "first_job_id"],
            [
                "source_import_jobs.workspace_id",
                "source_import_jobs.owner_user_id",
                "source_import_jobs.id",
            ],
            name="fk_source_import_files_first_job",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "collection_id"],
            [
                "input_collections.workspace_id",
                "input_collections.owner_user_id",
                "input_collections.id",
            ],
            name="fk_source_import_files_collection",
        ),
        CheckConstraint(
            "source_identity ~ '^[0-9a-f]{64}$' AND receipt_hash ~ '^[0-9a-f]{64}$' "
            "AND sha256 ~ '^[0-9a-f]{64}$' AND size_bytes BETWEEN 1 AND 26214400",
            name="ck_source_import_files_receipt",
        ),
        CheckConstraint(
            "uidvalidity BETWEEN 1 AND 4294967295 AND uid BETWEEN 1 AND 4294967295 "
            "AND char_length(part) BETWEEN 1 AND 32 AND "
            r"part ~ '^(100|[1-9][0-9]?)(\.(100|[1-9][0-9]?)){0,7}$'",
            name="ck_source_import_files_uid",
        ),
        CheckConstraint(
            "state IN ('STAGING','SCAN_PENDING','ENROLLED','REJECTED') AND "
            "(state='STAGING' OR object_version_id IS NOT NULL) AND "
            "(state<>'ENROLLED' OR input_item_id IS NOT NULL) AND "
            "(state='ENROLLED' OR input_item_id IS NULL) AND "
            "(state<>'REJECTED' OR error_code IS NOT NULL)",
            name="ck_source_import_files_state",
        ),
        CheckConstraint(
            "char_length(file_name) BETWEEN 1 AND 200 AND "
            "media_type IN ('text/csv',"
            "'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')",
            name="ck_source_import_files_format",
        ),
        UniqueConstraint("artifact_id", name="uq_source_import_files_artifact"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    collection_id: Mapped[UUID] = mapped_column(Uuid)
    first_connection_id: Mapped[UUID] = mapped_column(ForeignKey("source_connections.id"))
    first_job_id: Mapped[UUID] = mapped_column(Uuid)
    source_identity: Mapped[str] = mapped_column(String(64))
    uidvalidity: Mapped[int] = mapped_column(BigInteger)
    uid: Mapped[int] = mapped_column(BigInteger)
    part: Mapped[str] = mapped_column(String(32))
    receipt_hash: Mapped[str] = mapped_column(String(64))
    artifact_ref_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("artifacts.id", ondelete="SET NULL", deferrable=True, initially="DEFERRED")
    )
    artifact_id: Mapped[UUID] = mapped_column(Uuid)
    file_name: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(128))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    object_version_id: Mapped[str | None] = mapped_column(String(1024))
    state: Mapped[str] = mapped_column(String(20), default="STAGING")
    input_item_id: Mapped[UUID | None] = mapped_column(ForeignKey("input_items.id"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def object_key(self) -> str:
        return f"artifacts/{self.workspace_id}/{self.artifact_id}"


class SourceImportJobFile(Base):
    __tablename__ = "source_import_job_files"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "job_id"],
            [
                "source_import_jobs.workspace_id",
                "source_import_jobs.owner_user_id",
                "source_import_jobs.id",
            ],
            name="fk_source_import_job_files_job",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "file_id"],
            [
                "source_import_files.workspace_id",
                "source_import_files.owner_user_id",
                "source_import_files.id",
            ],
            name="fk_source_import_job_files_file",
        ),
    )
    job_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    file_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)


class ConnectionRequestWindow(Base):
    __tablename__ = "connection_request_windows"
    __table_args__ = (
        CheckConstraint(
            "reserved_requests>=0 AND charged_unknown_requests>=0 "
            "AND daily_limit BETWEEN 1 AND 10000 "
            "AND reserved_requests+charged_unknown_requests<=daily_limit",
            name="ck_connection_request_windows_limits",
        ),
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    policy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    daily_limit: Mapped[int] = mapped_column(Integer)
    reserved_requests: Mapped[int] = mapped_column(Integer, default=0)
    charged_unknown_requests: Mapped[int] = mapped_column(Integer, default=0)


class ConnectionWorkspaceCapacity(Base):
    __tablename__ = "connection_workspace_capacity"
    __table_args__ = (
        CheckConstraint("active_imports BETWEEN 0 AND 5", name="ck_connection_workspace_capacity"),
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    active_imports: Mapped[int] = mapped_column(Integer, default=0)


class SourcePollOccurrence(Base):
    __tablename__ = "source_poll_occurrences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "connection_id"],
            [
                "source_connections.workspace_id",
                "source_connections.owner_user_id",
                "source_connections.id",
            ],
            name="fk_source_poll_occurrences_connection",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "connection_id", "revocation_generation", "scheduled_for", name="uq_source_poll_slot"
        ),
        UniqueConstraint("job_id", name="uq_source_poll_job"),
        CheckConstraint(
            "state IN ('ADMITTING','ACCEPTED','SKIPPED') AND connection_version>0 "
            "AND revocation_generation>0 AND skipped_count>=0 AND due_from<=scheduled_for "
            "AND scope_hash ~ '^[0-9a-f]{64}$'",
            name="ck_source_poll_occurrences_scope",
        ),
        CheckConstraint(
            "(state IN ('ADMITTING','ACCEPTED') AND job_id IS NOT NULL AND error_code IS NULL) OR "
            "(state='SKIPPED' AND job_id IS NULL AND error_code IS NOT NULL)",
            name="ck_source_poll_occurrences_outcome",
        ),
        Index("ix_source_poll_history", "connection_id", "scheduled_for", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    connection_id: Mapped[UUID] = mapped_column(Uuid)
    connection_version: Mapped[int] = mapped_column(Integer)
    revocation_generation: Mapped[int] = mapped_column(Integer)
    scope_hash: Mapped[str] = mapped_column(String(64))
    due_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(20))
    skipped_count: Mapped[int] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    # Deferred admission proves reciprocal UUIDs without a purge-order FK cycle.
    job_id: Mapped[UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
