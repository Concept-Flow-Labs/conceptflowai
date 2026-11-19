"""Exact XLSX upload profile without widening generated-artifact authority.

Revision ID: 0009_xlsx_uploads
Revises: 0008_delivery_effects
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_xlsx_uploads"
down_revision: str | None = "0008_delivery_effects"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CSV_UPLOAD = "(profile='csv-upload-v1' AND media_type='text/csv')"
XLSX_UPLOAD = (
    "(profile='xlsx-upload-v1' AND "
    "media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')"
)
GENERATED = (
    "(origin='GENERATED' AND ((profile='table-json-v1' AND "
    "media_type='application/vnd.conceptflowai.table+json') OR "
    "(profile='pdf-report-v1' AND media_type='application/pdf')))"
)


def upgrade() -> None:
    op.execute("LOCK TABLE artifacts IN ACCESS EXCLUSIVE MODE")
    op.execute("DROP POLICY artifacts_upload_only ON artifacts")
    op.drop_constraint("ck_artifacts_media_type", "artifacts", type_="check")
    op.alter_column(
        "artifacts",
        "media_type",
        existing_type=sa.String(64),
        type_=sa.String(128),
        existing_nullable=False,
    )
    upload = f"(origin='UPLOAD' AND ({CSV_UPLOAD} OR {XLSX_UPLOAD}))"
    op.create_check_constraint("ck_artifacts_media_type", "artifacts", f"{upload} OR {GENERATED}")
    op.execute(
        "CREATE POLICY artifacts_upload_only ON artifacts AS RESTRICTIVE FOR INSERT "
        f"TO conceptflowai_app WITH CHECK({upload})"
    )
    # The existing permissive finalize policy still requires an owned UPLOADING
    # intent to become SCAN_PENDING; this adds only its upload format boundary.
    op.execute(
        "CREATE POLICY artifacts_upload_finalize_only ON artifacts AS RESTRICTIVE FOR UPDATE "
        f"TO conceptflowai_app USING({upload}) WITH CHECK({upload})"
    )


def downgrade() -> None:
    # Refuse before changing schema or policies. The lock also excludes a new
    # XLSX reservation racing the check; no retained data is truncated/deleted.
    op.execute("LOCK TABLE artifacts IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS(SELECT 1 FROM artifacts WHERE profile='xlsx-upload-v1' OR
                media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            THEN RAISE EXCEPTION 'Cannot downgrade while XLSX artifact snapshots remain'
                USING ERRCODE='23514'; END IF;
        END $$
    """)
    op.execute("DROP POLICY artifacts_upload_finalize_only ON artifacts")
    op.execute("DROP POLICY artifacts_upload_only ON artifacts")
    op.drop_constraint("ck_artifacts_media_type", "artifacts", type_="check")
    op.alter_column(
        "artifacts",
        "media_type",
        existing_type=sa.String(128),
        type_=sa.String(64),
        existing_nullable=False,
    )
    op.create_check_constraint(
        "ck_artifacts_media_type", "artifacts", f"(origin='UPLOAD' AND {CSV_UPLOAD}) OR {GENERATED}"
    )
    op.execute(
        "CREATE POLICY artifacts_upload_only ON artifacts AS RESTRICTIVE FOR INSERT "
        f"TO conceptflowai_app WITH CHECK(origin='UPLOAD' AND {CSV_UPLOAD})"
    )
