"""Link a resumed run to one failed source and preserve workflow run bindings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_run_resume"
down_revision: str = "0022_conditional_steps"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GUARD_START = "IF TG_TABLE_NAME='runs' THEN"
_RESUME_GUARD = (
    _GUARD_START
    + """
            IF ROW(NEW.resumed_from_run_id,NEW.binding_run_id)
                IS DISTINCT FROM ROW(OLD.resumed_from_run_id,OLD.binding_run_id) THEN
                RAISE EXCEPTION 'Run lineage is immutable' USING ERRCODE='42501';
            END IF;"""
)
_BROKER = "connector_broker_context(uuid,uuid,uuid)"
_SELECT = "execution_hash,state,expires_at INTO r FROM public.runs WHERE"
_SELECT_RESUME = "execution_hash,state,expires_at,binding_run_id INTO r FROM public.runs WHERE"
_BIND = "bound=to_jsonb(r.id::text);"
_BIND_RESUME = "bound=to_jsonb(COALESCE(r.binding_run_id,r.id)::text);"


def _replace_function(function: str, before: str, after: str) -> None:
    op.execute(f"""
        DO $migration$ DECLARE original text; BEGIN
            original=pg_get_functiondef('public.{function}'::regprocedure);
            IF strpos(original,$before${before}$before$)=0 THEN
                RAISE EXCEPTION 'Unexpected run resume migration prerequisite';
            END IF;
            EXECUTE replace(original,$before${before}$before$,$after${after}$after$);
        END $migration$
    """)


def _schema_version(version: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{version}'::text $$
    """)


def upgrade() -> None:
    op.add_column("runs", sa.Column("resumed_from_run_id", sa.Uuid(), nullable=True))
    op.add_column("runs", sa.Column("binding_run_id", sa.Uuid(), nullable=True))
    op.create_unique_constraint("uq_runs_resume_source", "runs", ["resumed_from_run_id"])
    op.create_foreign_key(
        "fk_runs_resume_source",
        "runs",
        "runs",
        ["workspace_id", "resumed_from_run_id"],
        ["workspace_id", "id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_check_constraint(
        "ck_runs_resume_lineage",
        "runs",
        "(resumed_from_run_id IS NULL) = (binding_run_id IS NULL) "
        "AND (resumed_from_run_id IS NULL OR (resumed_from_run_id <> id AND binding_run_id <> id))",
    )
    _replace_function("runtime_snapshot_guard()", _GUARD_START, _RESUME_GUARD)
    op.execute("GRANT SELECT(binding_run_id) ON runs TO conceptflowai_connector_authorizer")
    _replace_function(_BROKER, _SELECT, _SELECT_RESUME)
    _replace_function(_BROKER, _BIND, _BIND_RESUME)
    _schema_version(revision)


def downgrade() -> None:
    op.execute("""
        DO $migration$ BEGIN
            IF EXISTS(SELECT 1 FROM public.runs WHERE resumed_from_run_id IS NOT NULL
                AND state IN ('QUEUED','RUNNING','CANCEL_REQUESTED')) THEN
                RAISE EXCEPTION 'Finish or cancel active continuations before downgrading';
            END IF;
        END $migration$
    """)
    _replace_function(_BROKER, _BIND_RESUME, _BIND)
    _replace_function(_BROKER, _SELECT_RESUME, _SELECT)
    op.execute("REVOKE SELECT(binding_run_id) ON runs FROM conceptflowai_connector_authorizer")
    _replace_function("runtime_snapshot_guard()", _RESUME_GUARD, _GUARD_START)
    op.drop_constraint("ck_runs_resume_lineage", "runs", type_="check")
    op.drop_constraint("fk_runs_resume_source", "runs", type_="foreignkey")
    op.drop_constraint("uq_runs_resume_source", "runs", type_="unique")
    op.drop_column("runs", "binding_run_id")
    op.drop_column("runs", "resumed_from_run_id")
    _schema_version(down_revision)
