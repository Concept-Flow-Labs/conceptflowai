"""Allow a durable read-only preview to pin a draft without publishing it."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_workflow_previews"
down_revision: str | None = "0020_workflow_deletion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _readiness(value: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text $$
    """)


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column(
            "published_revision", sa.Integer(), sa.Computed("NULLIF(revision, 0)", persisted=True)
        ),
    )
    op.create_foreign_key(
        "fk_runs_workflow",
        "runs",
        "workflows",
        ["workspace_id", "workflow_id"],
        ["workspace_id", "id"],
    )
    op.create_check_constraint("ck_runs_revision_nonnegative", "runs", "revision >= 0")
    op.drop_constraint("fk_runs_revision", "runs", type_="foreignkey")
    op.create_foreign_key(
        "fk_runs_revision",
        "runs",
        "workflow_revisions",
        ["workspace_id", "workflow_id", "published_revision"],
        ["workspace_id", "workflow_id", "revision"],
    )
    _readiness(revision)


def downgrade() -> None:
    # Restoring the original foreign key fails safely if previews are retained.
    op.drop_constraint("fk_runs_revision", "runs", type_="foreignkey")
    op.create_foreign_key(
        "fk_runs_revision",
        "runs",
        "workflow_revisions",
        ["workspace_id", "workflow_id", "revision"],
        ["workspace_id", "workflow_id", "revision"],
    )
    op.drop_constraint("ck_runs_revision_nonnegative", "runs", type_="check")
    op.drop_constraint("fk_runs_workflow", "runs", type_="foreignkey")
    op.drop_column("runs", "published_revision")
    assert down_revision is not None
    _readiness(down_revision)
