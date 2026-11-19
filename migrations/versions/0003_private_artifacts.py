"""Private versioned upload intents and fenced validation jobs.

Revision ID: 0003_private_artifacts
Revises: 0002_revoke_inactive_sessions
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_private_artifacts"
down_revision: str | None = "0002_revoke_inactive_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER_ID = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_WORKSPACE_ID = "NULLIF(current_setting('app.workspace_id', true), '')::uuid"


def upgrade() -> None:
    if not op.get_context().as_sql:
        role = (
            op.get_bind()
            .execute(
                sa.text(
                    "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles "
                    "WHERE rolname = 'conceptflowai_artifact_worker'"
                )
            )
            .first()
        )
        if role is None or any(role):
            raise RuntimeError("Provision the restricted artifact worker role before migrating")
    op.create_table(
        "artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("object_key", sa.String(200), nullable=False),
        sa.Column("file_name", sa.String(200), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False),
        sa.Column("expected_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("expected_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="UPLOADING"),
        sa.Column("object_version_id", sa.String(1024), nullable=True),
        sa.Column("verified_sha256", sa.String(64), nullable=True),
        sa.Column("verified_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("preview", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("scan_policy", sa.String(32), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("upload_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_artifacts_workspace_id"),
        sa.UniqueConstraint("object_key", name="uq_artifacts_object_key"),
        sa.UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_artifacts_reservation"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "owner_user_id"],
            ["memberships.workspace_id", "memberships.user_id"],
            name="fk_artifacts_owner_membership",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "state IN ('UPLOADING', 'SCAN_PENDING', 'SCANNING', 'READY', 'REJECTED', 'EXPIRED')",
            name="ck_artifacts_state",
        ),
        sa.CheckConstraint(
            "expected_size_bytes > 0 AND expected_size_bytes <= 26214400", name="ck_artifacts_size"
        ),
        sa.CheckConstraint("expected_sha256 ~ '^[0-9a-f]{64}$'", name="ck_artifacts_sha256"),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_artifacts_request_hash"),
        sa.CheckConstraint("media_type = 'text/csv'", name="ck_artifacts_media_type"),
        sa.CheckConstraint("length(file_name) > 0", name="ck_artifacts_file_name"),
        sa.CheckConstraint("length(idempotency_key) > 0", name="ck_artifacts_idempotency_key"),
        sa.CheckConstraint("expires_at >= upload_expires_at", name="ck_artifacts_expiry"),
        sa.CheckConstraint("attempts >= 0", name="ck_artifacts_attempts"),
        sa.CheckConstraint(
            "object_key = 'artifacts/' || workspace_id::text || '/' || id::text",
            name="ck_artifacts_key",
        ),
        sa.CheckConstraint(
            "(state = 'SCANNING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'SCANNING' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_artifacts_lease",
        ),
        sa.CheckConstraint(
            "state NOT IN ('SCAN_PENDING', 'SCANNING', 'READY', 'REJECTED') "
            "OR (object_version_id IS NOT NULL AND length(object_version_id) > 0)",
            name="ck_artifacts_version",
        ),
        sa.CheckConstraint(
            "state <> 'UPLOADING' OR (object_version_id IS NULL AND verified_sha256 IS NULL "
            "AND verified_size_bytes IS NULL AND preview IS NULL)",
            name="ck_artifacts_uploading",
        ),
        sa.CheckConstraint(
            "state <> 'READY' OR (object_version_id IS NOT NULL "
            "AND verified_sha256 IS NOT NULL AND verified_sha256 = expected_sha256 "
            "AND verified_size_bytes IS NOT NULL AND verified_size_bytes = expected_size_bytes "
            "AND preview IS NOT NULL AND jsonb_typeof(preview) = 'object' "
            "AND scan_policy IS NOT NULL AND length(scan_policy) > 0 AND error_code IS NULL)",
            name="ck_artifacts_ready",
        ),
    )
    op.create_index("ix_artifacts_jobs", "artifacts", ["state", "lease_expires_at", "created_at"])
    op.create_index("ix_artifacts_expiry", "artifacts", ["expires_at"])
    op.execute("REVOKE ALL ON TABLE artifacts FROM PUBLIC")
    op.execute("GRANT SELECT, INSERT ON TABLE artifacts TO conceptflowai_app")
    op.execute("GRANT UPDATE (state, object_version_id) ON TABLE artifacts TO conceptflowai_app")
    op.execute("GRANT USAGE ON SCHEMA public TO conceptflowai_artifact_worker")
    op.execute("GRANT SELECT, DELETE ON TABLE artifacts TO conceptflowai_artifact_worker")
    op.execute(
        "GRANT UPDATE (state, verified_sha256, verified_size_bytes, preview, scan_policy, "
        "error_code, lease_token, lease_expires_at, attempts) ON TABLE artifacts "
        "TO conceptflowai_artifact_worker"
    )
    op.execute("ALTER TABLE artifacts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE artifacts FORCE ROW LEVEL SECURITY")
    owner = (
        f"owner_user_id = {CURRENT_USER_ID} AND "
        f"({CURRENT_WORKSPACE_ID} IS NULL OR workspace_id = {CURRENT_WORKSPACE_ID}) AND "
        "EXISTS (SELECT 1 FROM memberships JOIN users ON users.id = memberships.user_id "
        "WHERE memberships.workspace_id = artifacts.workspace_id "
        f"AND memberships.user_id = {CURRENT_USER_ID} AND users.active)"
    )
    uploader = owner + (
        " AND EXISTS (SELECT 1 FROM memberships "
        "WHERE memberships.workspace_id = artifacts.workspace_id "
        f"AND memberships.user_id = {CURRENT_USER_ID} AND role IN ('owner', 'admin', 'builder'))"
    )
    op.execute(
        "CREATE POLICY artifacts_owner_read ON artifacts FOR SELECT "
        f"TO conceptflowai_app USING ({owner})"
    )
    op.execute(
        "CREATE POLICY artifacts_owner_reserve ON artifacts FOR INSERT TO conceptflowai_app "
        f"WITH CHECK ({uploader} AND state = 'UPLOADING' AND object_version_id IS NULL "
        "AND verified_sha256 IS NULL AND verified_size_bytes IS NULL AND preview IS NULL "
        "AND scan_policy IS NULL AND error_code IS NULL AND lease_token IS NULL "
        "AND lease_expires_at IS NULL AND attempts = 0)"
    )
    op.execute(
        "CREATE POLICY artifacts_owner_finalize ON artifacts FOR UPDATE TO conceptflowai_app "
        f"USING ({uploader} AND state = 'UPLOADING') "
        f"WITH CHECK ({uploader} AND state = 'SCAN_PENDING' AND object_version_id IS NOT NULL)"
    )
    op.execute(
        "CREATE POLICY artifacts_worker_access ON artifacts FOR ALL "
        "TO conceptflowai_artifact_worker USING (true) WITH CHECK (true)"
    )


def downgrade() -> None:
    op.drop_table("artifacts")
