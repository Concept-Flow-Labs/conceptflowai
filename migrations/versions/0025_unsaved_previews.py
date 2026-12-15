"""Allow private preview runs before a workflow exists."""

import sqlalchemy as sa
from alembic import op

revision = "0025_unsaved_previews"
down_revision = "0024_dag_worker_gate"
branch_labels = None
depends_on = None


def _readiness(value: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text $$
    """)


def upgrade() -> None:
    op.alter_column("runs", "workflow_id", nullable=True)
    op.create_check_constraint(
        "ck_runs_unsaved_preview", "runs", "workflow_id IS NOT NULL OR revision = 0"
    )
    op.create_index(
        "uq_runs_unsaved_preview_acceptance",
        "runs",
        ["workspace_id", "initiator_user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("workflow_id IS NULL"),
    )
    _readiness(revision)


def downgrade() -> None:
    # Fail safely if the database still holds previews without workflows.
    op.alter_column("runs", "workflow_id", nullable=False)
    op.drop_index("uq_runs_unsaved_preview_acceptance", table_name="runs")
    op.drop_constraint("ck_runs_unsaved_preview", "runs", type_="check")
    _readiness(down_revision)
