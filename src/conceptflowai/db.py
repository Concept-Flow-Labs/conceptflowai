"""PostgreSQL connections and transaction-local identity/tenant context."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


class RuntimeRoleError(RuntimeError):
    """A privileged connection must not handle authenticated application work."""


def create_database_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("The database must use the PostgreSQL psycopg driver")
    return create_engine(
        url.set(drivername="postgresql+psycopg"),
        pool_pre_ping=True,
        hide_parameters=True,
    )


def verify_runtime_role(engine: Engine) -> None:
    """Reject privileged or table-owning connections before authenticated work."""
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user = 'conceptflowai_app' AND session_user = current_user "
                "AND NOT r.rolsuper AND NOT r.rolbypassrls "
                "AND NOT r.rolcreatedb AND NOT r.rolcreaterole "
                "AND NOT EXISTS (SELECT 1 FROM pg_roles privileged "
                "WHERE (privileged.rolsuper OR privileged.rolbypassrls "
                "OR privileged.oid IN (SELECT relowner FROM pg_class "
                "WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p'))) "
                "AND pg_has_role(current_user, privileged.oid, 'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError(
            "Authenticated access requires the unprivileged runtime database role"
        )


@contextmanager
def transaction(
    engine: Engine,
    user_id: UUID | None = None,
    workspace_id: UUID | None = None,
) -> Iterator[Session]:
    """Every transaction sets both contexts, including explicit empty values.

    `set_config(..., true)` expires at commit/rollback; setting empty values also
    fails closed if a pooled connection previously carried a different context.
    """
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.execute(
            text(
                "SELECT set_config('app.user_id', :user_id, true), "
                "set_config('app.workspace_id', :workspace_id, true)"
            ),
            {
                "user_id": str(user_id) if user_id else "",
                "workspace_id": str(workspace_id) if workspace_id else "",
            },
        )
        yield session
