"""Permanently revoke sessions when an account is deactivated.

Revision ID: 0002_revoke_inactive_sessions
Revises: 0001_identity_and_tenancy
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_revoke_inactive_sessions"
down_revision: str | None = "0001_identity_and_tenancy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE FUNCTION public.revoke_deactivated_user_sessions() RETURNS trigger "
        "LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$ "
        "BEGIN DELETE FROM public.auth_sessions WHERE user_id = NEW.id; RETURN NEW; END $$"
    )
    op.execute("REVOKE ALL ON FUNCTION public.revoke_deactivated_user_sessions() FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.revoke_deactivated_user_sessions() TO conceptflowai_app"
    )
    op.execute(
        "CREATE TRIGGER users_deactivate_revoke_sessions AFTER UPDATE OF active ON public.users "
        "FOR EACH ROW WHEN (OLD.active AND NOT NEW.active) "
        "EXECUTE FUNCTION public.revoke_deactivated_user_sessions()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER users_deactivate_revoke_sessions ON public.users")
    op.execute("DROP FUNCTION public.revoke_deactivated_user_sessions()")
