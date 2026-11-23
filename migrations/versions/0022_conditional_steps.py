"""Record unselected workflow steps as skipped."""

from collections.abc import Sequence

from alembic import op

revision: str = "0022_conditional_steps"
down_revision: str = "0021_workflow_previews"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATES = (
    "'PENDING','READY','RUNNING','RETRY_WAIT','WAITING_APPROVAL','SUCCEEDED','FAILED','CANCELLED'"
)
_PENDING = "(OLD.state='PENDING' AND NEW.state IN ('READY','FAILED','CANCELLED'))"
_SKIPPABLE = "(OLD.state='PENDING' AND NEW.state IN ('READY','FAILED','CANCELLED','SKIPPED'))"
_TERMINAL = "OLD.state IN ('SUCCEEDED','FAILED','CANCELLED')"
_WITH_SKIPPED = "OLD.state IN ('SUCCEEDED','FAILED','CANCELLED','SKIPPED')"


def _replace_guard(old_transition: str, new_transition: str, old_end: str, new_end: str) -> None:
    op.execute(f"""
        DO $migration$ DECLARE original text; BEGIN
            original = pg_get_functiondef('public.runtime_snapshot_guard()'::regprocedure);
            IF strpos(original, $old${old_transition}$old$) = 0
                OR strpos(original, $old${old_end}$old$) = 0 THEN
                RAISE EXCEPTION 'Unexpected runtime snapshot guard';
            END IF;
            EXECUTE replace(replace(original, $old${old_transition}$old$,
                $new${new_transition}$new$), $old${old_end}$old$, $new${new_end}$new$);
        END $migration$
    """)


def _set_states(states: str, schema_revision: str) -> None:
    op.drop_constraint("ck_run_steps_state", "run_steps", type_="check")
    op.create_check_constraint("ck_run_steps_state", "run_steps", f"state IN ({states})")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION conceptflowai_schema_revision() RETURNS text
        LANGUAGE sql STABLE SET search_path=pg_catalog AS $$ SELECT '{schema_revision}'::text $$
    """)


def upgrade() -> None:
    _set_states(_STATES + ",'SKIPPED'", revision)
    _replace_guard(_PENDING, _SKIPPABLE, _TERMINAL, _WITH_SKIPPED)


def downgrade() -> None:
    # The prior runtime can display the bypassed steps as cancelled.
    convert = _PENDING + " OR (OLD.state='SKIPPED' AND NEW.state='CANCELLED')"
    _replace_guard(_SKIPPABLE, convert, _WITH_SKIPPED, _TERMINAL)
    op.execute("UPDATE run_steps SET state = 'CANCELLED' WHERE state = 'SKIPPED'")
    _replace_guard(convert, _PENDING, _TERMINAL, _TERMINAL)
    _set_states(_STATES, down_revision)
