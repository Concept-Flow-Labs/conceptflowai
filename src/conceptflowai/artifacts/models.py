"""Private artifact snapshots and their single-use upload intent."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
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

from conceptflowai.artifacts.formats import (
    CSV_MEDIA_TYPE,
    CSV_UPLOAD_PROFILE,
    XLSX_MEDIA_TYPE,
    XLSX_UPLOAD_PROFILE,
)
from conceptflowai.tenancy.models import Base


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_artifacts_workspace_id"),
        UniqueConstraint("object_key", name="uq_artifacts_object_key"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_artifacts_reservation"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id"],
            ["memberships.workspace_id", "memberships.user_id"],
            name="fk_artifacts_owner_membership",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "state IN ('UPLOADING', 'SCAN_PENDING', 'SCANNING', 'READY', 'REJECTED', "
            "'EXPIRED', 'STAGING')",
            name="ck_artifacts_state",
        ),
        CheckConstraint(
            "expected_size_bytes > 0 AND expected_size_bytes <= 26214400",
            name="ck_artifacts_size",
        ),
        CheckConstraint("expected_sha256 ~ '^[0-9a-f]{64}$'", name="ck_artifacts_sha256"),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_artifacts_request_hash"),
        CheckConstraint(
            f"(origin = 'UPLOAD' AND ((profile = '{CSV_UPLOAD_PROFILE}' AND "
            f"media_type = '{CSV_MEDIA_TYPE}') OR (profile = '{XLSX_UPLOAD_PROFILE}' AND "
            f"media_type = '{XLSX_MEDIA_TYPE}'))) OR "
            "(origin = 'GENERATED' AND ((profile = 'table-json-v1' AND "
            "media_type = 'application/vnd.conceptflowai.table+json') OR "
            "(profile = 'pdf-report-v1' AND media_type = 'application/pdf')))",
            name="ck_artifacts_media_type",
        ),
        CheckConstraint(
            "(origin = 'UPLOAD' AND state <> 'STAGING' AND generated_run_id IS NULL "
            "AND generated_step_id IS NULL AND generated_attempt_id IS NULL "
            "AND generated_output_name IS NULL) OR (origin = 'GENERATED' "
            "AND state IN ('STAGING','READY','EXPIRED') AND generated_run_id IS NOT NULL "
            "AND generated_step_id IS NOT NULL AND generated_attempt_id IS NOT NULL "
            "AND generated_output_name IS NOT NULL "
            "AND generated_output_name ~ '^[a-z][a-z0-9_]{0,63}$')",
            name="ck_artifacts_origin",
        ),
        CheckConstraint(
            "origin <> 'GENERATED' OR (preview IS NULL OR (jsonb_typeof(preview) = 'object' "
            "AND octet_length(preview::text) <= 65536))",
            name="ck_artifacts_generated_preview",
        ),
        UniqueConstraint(
            "generated_attempt_id", "generated_output_name", name="uq_artifacts_generated_output"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "generated_run_id"],
            ["runs.workspace_id", "runs.id"],
            name="fk_artifacts_generated_run",
            ondelete="CASCADE",
            use_alter=True,
        ),
        ForeignKeyConstraint(
            ["workspace_id", "generated_run_id", "generated_step_id"],
            ["run_steps.workspace_id", "run_steps.run_id", "run_steps.id"],
            name="fk_artifacts_generated_step",
            ondelete="CASCADE",
            use_alter=True,
        ),
        ForeignKeyConstraint(
            ["workspace_id", "generated_run_id", "generated_step_id", "generated_attempt_id"],
            [
                "step_attempts.workspace_id",
                "step_attempts.run_id",
                "step_attempts.step_id",
                "step_attempts.id",
            ],
            name="fk_artifacts_generated_attempt",
            ondelete="CASCADE",
            use_alter=True,
        ),
        CheckConstraint("length(file_name) > 0", name="ck_artifacts_file_name"),
        CheckConstraint("length(idempotency_key) > 0", name="ck_artifacts_idempotency_key"),
        CheckConstraint("expires_at >= upload_expires_at", name="ck_artifacts_expiry"),
        CheckConstraint("attempts >= 0", name="ck_artifacts_attempts"),
        CheckConstraint(
            "object_key = 'artifacts/' || workspace_id::text || '/' || id::text",
            name="ck_artifacts_key",
        ),
        CheckConstraint(
            "(state = 'SCANNING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'SCANNING' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_artifacts_lease",
        ),
        CheckConstraint(
            "state NOT IN ('SCAN_PENDING', 'SCANNING', 'READY', 'REJECTED') "
            "OR (object_version_id IS NOT NULL AND length(object_version_id) > 0)",
            name="ck_artifacts_version",
        ),
        CheckConstraint(
            "state <> 'UPLOADING' OR (object_version_id IS NULL "
            "AND verified_sha256 IS NULL AND verified_size_bytes IS NULL AND preview IS NULL)",
            name="ck_artifacts_uploading",
        ),
        CheckConstraint(
            "state <> 'READY' OR (object_version_id IS NOT NULL "
            "AND verified_sha256 IS NOT NULL AND verified_sha256 = expected_sha256 "
            "AND verified_size_bytes IS NOT NULL AND verified_size_bytes = expected_size_bytes "
            "AND preview IS NOT NULL AND jsonb_typeof(preview) = 'object' "
            "AND scan_policy IS NOT NULL AND length(scan_policy) > 0 AND error_code IS NULL)",
            name="ck_artifacts_ready",
        ),
        Index("ix_artifacts_jobs", "state", "lease_expires_at", "created_at"),
        Index("ix_artifacts_expiry", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    origin: Mapped[str] = mapped_column(String(16), default="UPLOAD", server_default="UPLOAD")
    profile: Mapped[str] = mapped_column(
        String(32), default="csv-upload-v1", server_default="csv-upload-v1"
    )
    generated_run_id: Mapped[UUID | None] = mapped_column(Uuid)
    generated_step_id: Mapped[UUID | None] = mapped_column(Uuid)
    generated_attempt_id: Mapped[UUID | None] = mapped_column(Uuid)
    generated_output_name: Mapped[str | None] = mapped_column(String(64))
    object_key: Mapped[str] = mapped_column(String(200))
    file_name: Mapped[str] = mapped_column(String(200))
    media_type: Mapped[str] = mapped_column(String(128))
    expected_size_bytes: Mapped[int] = mapped_column(BigInteger)
    expected_sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="UPLOADING", server_default="UPLOADING")
    object_version_id: Mapped[str | None] = mapped_column(String(1024))
    verified_sha256: Mapped[str | None] = mapped_column(String(64))
    verified_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    preview: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    scan_policy: Mapped[str | None] = mapped_column(String(32))
    error_code: Mapped[str | None] = mapped_column(String(64))
    upload_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
