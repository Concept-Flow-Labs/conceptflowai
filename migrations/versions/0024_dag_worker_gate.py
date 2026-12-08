"""Hide parallel DAG runs from workers that use the single-path scheduler.

Revision ID: 0024_dag_worker_gate
Revises: 0023_run_resume
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024_dag_worker_gate"
down_revision: str = "0023_run_resume"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _schema_version(version: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{version}'::text $$
    """)


def upgrade() -> None:
    op.execute("""
        CREATE POLICY runs_dag_worker_gate ON runs AS RESTRICTIVE
        TO conceptflowai_runtime_worker
        USING (
            definition -> 'policy' ->> 'execution_profile' IS DISTINCT FROM 'dag.v1'
            OR current_setting('app.runtime_execution_profile', true) = 'dag.v1'
        )
    """)
    op.execute("""
        DO $migration$
        DECLARE
            original text;
            existing_types text := $types$ARRAY['python.function'::text, $types$
                || $types$'connector.operation'::text]$types$;
            dag_types text := $types$ARRAY['python.function', 'connector.operation', 'ai.analyze',
                'data.map_fields', 'logic.if', 'logic.match', 'logic.merge',
                'logic.join']::text[]$types$;
        BEGIN
            SELECT pg_get_expr(polwithcheck, polrelid) INTO original FROM pg_policy
              WHERE polname = 'runs_json_timer_admit' AND polrelid = 'public.runs'::regclass;
            IF original IS NULL OR strpos(original, existing_types) = 0 THEN
                RAISE EXCEPTION 'Unexpected JSON timer policy prerequisite';
            END IF;
            EXECUTE format(
                'CREATE FUNCTION dag_timer_policy_before() RETURNS text LANGUAGE sql
                 SET search_path=pg_catalog AS %L',
                'SELECT ' || quote_literal(original) || '::text'
            );
            REVOKE ALL ON FUNCTION dag_timer_policy_before() FROM PUBLIC;
            EXECUTE 'ALTER POLICY runs_json_timer_admit ON runs WITH CHECK (' ||
                replace(original, existing_types,
                    $profile$(CASE WHEN v.definition->'policy'->>'execution_profile' = 'dag.v1'
                    THEN $profile$ ||
                    dag_types || ' ELSE ' || existing_types || ' END)') || ')';
        END
        $migration$
    """)
    _schema_version(revision)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM runs WHERE definition -> 'policy' ->> 'execution_profile' = 'dag.v1'
            ) THEN
                RAISE EXCEPTION 'DAG runs exist. Use forward recovery to preserve their history.';
            END IF;
        END
        $$
    """)
    op.execute("DROP POLICY runs_dag_worker_gate ON runs")
    op.execute("""
        DO $migration$ BEGIN
            EXECUTE 'ALTER POLICY runs_json_timer_admit ON runs WITH CHECK (' ||
                public.dag_timer_policy_before() || ')';
        END $migration$
    """)
    op.execute("DROP FUNCTION dag_timer_policy_before()")
    _schema_version(down_revision)
