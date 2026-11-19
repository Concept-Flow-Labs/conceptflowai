"""Keep upload commits outside generated-output runtime authorization queries.

Revision ID: 0016_generated_artifact_trigger
Revises: 0015_source_polling

PL/pgSQL can plan every subquery in one Boolean expression before evaluating its
row predicates. Separate control flow keeps the scanner from requiring runtime
table privileges, including when a cached generic plan is used. Generated READY
outputs retain the existing deferred committed-success check.

Downgrade restores the historical expression and its fail-closed upload behavior;
it does not grant the scanner any runtime privileges or change retained data.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016_generated_artifact_trigger"
down_revision: str | None = "0015_source_polling"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_guard(*, separate_applicability: bool) -> None:
    applicability = (
        "IF NEW.origin<>'GENERATED' OR NEW.state<>'READY' THEN RETURN NEW; END IF;"
        if separate_applicability
        else ""
    )
    condition = (
        "NOT EXISTS"
        if separate_applicability
        else "NEW.origin='GENERATED' AND NEW.state='READY' AND NOT EXISTS"
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION generated_artifact_committed() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $$ BEGIN
        {applicability}
        IF {condition}(
            SELECT 1 FROM public.run_steps s JOIN public.step_attempts a
            ON a.step_id=s.id AND a.run_id=s.run_id AND a.workspace_id=s.workspace_id
            WHERE s.id=NEW.generated_step_id AND s.run_id=NEW.generated_run_id
            AND s.workspace_id=NEW.workspace_id AND s.state='SUCCEEDED'
            AND a.id=NEW.generated_attempt_id AND a.state='SUCCEEDED'
            AND a.output=s.output AND (s.output->>'artifact_id'=NEW.id::text
                OR s.output->>'table_artifact'=NEW.id::text)
        ) THEN
            RAISE EXCEPTION 'Generated publication requires committed step success'
                USING ERRCODE='23514';
        END IF;
        RETURN NEW; END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION generated_artifact_committed() FROM PUBLIC")


def _readiness_revision(value: str) -> None:
    # Both callers supply migration constants, never external identifiers or SQL.
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{value}'::text $$
    """)
    op.execute("REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO conceptflowai_app")


def upgrade() -> None:
    _replace_guard(separate_applicability=True)
    _readiness_revision(revision)


def downgrade() -> None:
    _replace_guard(separate_applicability=False)
    _readiness_revision("0015_source_polling")
