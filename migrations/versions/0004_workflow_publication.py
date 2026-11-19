"""Mutable workflow drafts and immutable publication snapshots.

Revision ID: 0004_workflow_publication
Revises: 0003_private_artifacts
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_workflow_publication"
down_revision: str | None = "0003_private_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER_ID = "NULLIF(current_setting('app.user_id', true), '')::uuid"
CURRENT_WORKSPACE_ID = "NULLIF(current_setting('app.workspace_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "workflows",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=2000), nullable=False),
        sa.Column("published_revision", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_workflows_request_hash"),
        sa.CheckConstraint("length(idempotency_key) > 0", name="ck_workflows_idempotency_key"),
        sa.CheckConstraint("length(name) > 0", name="ck_workflows_name"),
        sa.CheckConstraint(
            "published_revision IS NULL OR published_revision > 0", name="ck_workflows_revision"
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_workflows_workspace_id"),
        sa.UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_workflows_creation"
        ),
    )
    op.create_table(
        "workflow_drafts",
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("draft_edit_token", sa.String(length=36), nullable=False),
        sa.Column("last_editor_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "COALESCE(definition->>'workflow_id' = 'wf_' "
            "|| replace(workflow_id::text, '-', '') "
            "AND definition->'revision' = '0'::jsonb, false)",
            name="ck_workflow_drafts_identity",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(definition) = 'object'", name="ck_workflow_drafts_definition"
        ),
        sa.CheckConstraint(
            "octet_length(definition::text) <= 1048576", name="ck_workflow_drafts_size"
        ),
        sa.ForeignKeyConstraint(
            ["last_editor_user_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_workflow_drafts_workflow",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workflow_id"),
    )
    op.create_table(
        "workflow_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workflow_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("definition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("execution_hash", sa.String(length=64), nullable=False),
        sa.Column("pinned_dependencies", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("publisher_user_id", sa.Uuid(), nullable=False),
        sa.Column("source_draft_edit_token", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "COALESCE(definition->>'workflow_id' = 'wf_' "
            "|| replace(workflow_id::text, '-', '') "
            "AND definition->'revision' = to_jsonb(revision), false)",
            name="ck_workflow_revisions_identity",
        ),
        sa.CheckConstraint(
            "definition_hash ~ '^[0-9a-f]{64}$'", name="ck_workflow_revisions_definition_hash"
        ),
        sa.CheckConstraint(
            "execution_hash ~ '^[0-9a-f]{64}$'", name="ck_workflow_revisions_execution_hash"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(definition) = 'object'", name="ck_workflow_revisions_definition"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(pinned_dependencies) = 'array' "
            "AND jsonb_array_length(pinned_dependencies) BETWEEN 1 AND 100",
            name="ck_workflow_revisions_dependencies",
        ),
        sa.CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'", name="ck_workflow_revisions_request_hash"
        ),
        sa.CheckConstraint(
            "length(idempotency_key) > 0", name="ck_workflow_revisions_idempotency_key"
        ),
        sa.CheckConstraint(
            "octet_length(definition::text) <= 1048576", name="ck_workflow_revisions_size"
        ),
        sa.CheckConstraint("revision > 0", name="ck_workflow_revisions_number"),
        sa.ForeignKeyConstraint(
            ["publisher_user_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "workflow_id"],
            ["workflows.workspace_id", "workflows.id"],
            name="fk_workflow_revisions_workflow",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workflow_id",
            "publisher_user_id",
            "idempotency_key",
            name="uq_workflow_revisions_publication",
        ),
        sa.UniqueConstraint(
            "workspace_id", "workflow_id", "revision", name="uq_workflow_revisions_number"
        ),
    )
    op.create_index(
        "ix_workflows_workspace_list", "workflows", ["workspace_id", "id"], unique=False
    )
    op.create_foreign_key(
        "fk_workflows_published_revision",
        "workflows",
        "workflow_revisions",
        ["workspace_id", "id", "published_revision"],
        ["workspace_id", "workflow_id", "revision"],
        initially="DEFERRED",
        deferrable=True,
        use_alter=True,
    )
    for table in ("workflows", "workflow_drafts", "workflow_revisions"):
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"GRANT SELECT, INSERT ON TABLE {table} TO conceptflowai_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        "GRANT UPDATE (name, description, published_revision, updated_at) "
        "ON TABLE workflows TO conceptflowai_app"
    )
    op.execute(
        "GRANT UPDATE (definition, draft_edit_token, last_editor_user_id, updated_at) "
        "ON TABLE workflow_drafts TO conceptflowai_app"
    )
    scoped = f"({CURRENT_WORKSPACE_ID} IS NULL OR workspace_id = {CURRENT_WORKSPACE_ID})"
    for table in ("workflows", "workflow_drafts", "workflow_revisions"):
        member = (
            f"{scoped} AND EXISTS (SELECT 1 FROM memberships JOIN users "
            "ON users.id = memberships.user_id "
            f"WHERE memberships.workspace_id = {table}.workspace_id "
            f"AND memberships.user_id = {CURRENT_USER_ID} AND users.active)"
        )
        editor = member + (
            " AND EXISTS (SELECT 1 FROM memberships "
            f"WHERE memberships.workspace_id = {table}.workspace_id "
            f"AND memberships.user_id = {CURRENT_USER_ID} "
            "AND memberships.role IN ('owner', 'admin', 'builder'))"
        )
        op.execute(
            f"CREATE POLICY {table}_member_read ON {table} FOR SELECT "
            f"TO conceptflowai_app USING ({member})"
        )
        if table == "workflows":
            create_guard = f"owner_user_id = {CURRENT_USER_ID} AND published_revision IS NULL"
        elif table == "workflow_drafts":
            create_guard = f"last_editor_user_id = {CURRENT_USER_ID}"
        else:
            create_guard = (
                f"publisher_user_id = {CURRENT_USER_ID} AND EXISTS ("
                "SELECT 1 FROM workflows JOIN workflow_drafts "
                "ON workflow_drafts.workflow_id = workflows.id "
                "AND workflow_drafts.workspace_id = workflows.workspace_id "
                "WHERE workflows.id = workflow_revisions.workflow_id "
                "AND workflows.workspace_id = workflow_revisions.workspace_id "
                "AND workflow_revisions.revision = COALESCE(workflows.published_revision, 0) + 1 "
                "AND workflow_drafts.draft_edit_token = "
                "workflow_revisions.source_draft_edit_token)"
            )
        op.execute(
            f"CREATE POLICY {table}_editor_create ON {table} FOR INSERT "
            f"TO conceptflowai_app WITH CHECK ({editor} AND {create_guard})"
        )
        if table != "workflow_revisions":
            actor = (
                f" AND last_editor_user_id = {CURRENT_USER_ID}"
                if table == "workflow_drafts"
                else ""
            )
            op.execute(
                f"CREATE POLICY {table}_editor_update ON {table} FOR UPDATE "
                f"TO conceptflowai_app USING ({editor}) WITH CHECK ({editor}{actor})"
            )
    op.execute(
        "CREATE FUNCTION workflow_revision_immutable() RETURNS trigger "
        "LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN "
        "IF current_user = 'conceptflowai_app' THEN "
        "RAISE EXCEPTION 'Published workflow revisions are immutable' "
        "USING ERRCODE = '42501'; END IF; "
        "IF TG_OP = 'DELETE' THEN RETURN OLD; END IF; RETURN NEW; END $$"
    )
    op.execute("REVOKE ALL ON FUNCTION workflow_revision_immutable() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER workflow_revision_immutable BEFORE UPDATE OR DELETE "
        "ON workflow_revisions FOR EACH ROW EXECUTE FUNCTION workflow_revision_immutable()"
    )
    op.execute(
        "CREATE FUNCTION workflow_revision_monotonic() RETURNS trigger "
        "LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN "
        "IF current_user = 'conceptflowai_app' AND "
        "NEW.published_revision IS DISTINCT FROM OLD.published_revision AND "
        "(NEW.published_revision IS NULL OR NEW.published_revision <> "
        "COALESCE(OLD.published_revision, 0) + 1) THEN "
        "RAISE EXCEPTION 'Published workflow revision numbers must increase' "
        "USING ERRCODE = '23514'; END IF; RETURN NEW; END $$"
    )
    op.execute("REVOKE ALL ON FUNCTION workflow_revision_monotonic() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER workflow_revision_monotonic BEFORE UPDATE "
        "ON workflows FOR EACH ROW EXECUTE FUNCTION workflow_revision_monotonic()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER workflow_revision_monotonic ON workflows")
    op.execute("DROP FUNCTION workflow_revision_monotonic()")
    op.execute("DROP TRIGGER workflow_revision_immutable ON workflow_revisions")
    op.execute("DROP FUNCTION workflow_revision_immutable()")
    op.drop_constraint("fk_workflows_published_revision", "workflows", type_="foreignkey")
    op.drop_table("workflow_revisions")
    op.drop_table("workflow_drafts")
    op.drop_table("workflows")
