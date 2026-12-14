"""Prepare and verify a dedicated standalone PostgreSQL database."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any, cast

import psycopg
from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from psycopg import sql
from psycopg.errors import DuplicateObject
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from conceptflowai.api.health import REQUIRED_SCHEMA_REVISION
from conceptflowai.db import create_database_engine
from conceptflowai.standalone.postgres import (
    AUTHORIZER_ROLES,
    LOGIN_ROLES,
    DatabaseError,
    PostgresDatabase,
)

# Use the same transaction lock for this database's initialization and upgrades.
_MIGRATION_LOCK = 278591431_724294063


@contextmanager
def migration_resources() -> Iterator[tuple[Path, Path]]:
    package = files("conceptflowai").joinpath("_standalone")
    if package.is_dir():
        with as_file(package) as root:
            paths = root / "alembic.ini", root / "migrations"
            if not all(path.exists() for path in paths):
                raise DatabaseError("STANDALONE_MIGRATION_RESOURCES_MISSING")
            yield paths
        return
    root = Path(__file__).resolve().parents[3]
    paths = root / "alembic.ini", root / "migrations"
    if not (root / "pyproject.toml").is_file() or not all(path.exists() for path in paths):
        raise DatabaseError("STANDALONE_MIGRATION_RESOURCES_MISSING")
    yield paths


def schema_revision(connection: Connection) -> str | None:
    if connection.exec_driver_sql("SELECT to_regclass('public.alembic_version')").scalar() is None:
        return None
    revisions = connection.exec_driver_sql("SELECT version_num FROM public.alembic_version").all()
    if not revisions:
        return None
    if len(revisions) != 1 or not isinstance(revisions[0][0], str):
        raise DatabaseError("STANDALONE_MIGRATION_REVIEW_REQUIRED")
    return revisions[0][0]


def _migrate(connection: Connection) -> None:
    with migration_resources() as (configuration, directory):
        config = Config(str(configuration))
        config.set_main_option("script_location", str(directory))
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    if schema_revision(connection) != REQUIRED_SCHEMA_REVISION:
        raise DatabaseError("STANDALONE_MIGRATION_REVISION_INVALID")


def _role_attributes(connection: Connection) -> None:
    roles = LOGIN_ROLES | AUTHORIZER_ROLES
    rows = connection.exec_driver_sql(
        "SELECT r.rolname,r.rolcanlogin,r.rolsuper,r.rolbypassrls,r.rolcreatedb,"
        "r.rolcreaterole,r.rolreplication,r.rolinherit,"
        "(SELECT count(*) FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid) "
        "FROM pg_roles r WHERE r.rolname=ANY(%s)",
        (list(roles),),
    ).all()
    if len(rows) != len(roles) or any(
        row[1] != (row[0] in LOGIN_ROLES) or any(row[2:]) for row in rows
    ):
        raise DatabaseError("STANDALONE_DATABASE_ROLE_INVALID")


def _role_connections(database: PostgresDatabase, passwords: Mapping[str, str]) -> None:
    for role, password in passwords.items():
        engine = create_database_engine(database.role_url(role, password))
        try:
            with engine.connect() as connection:
                identity = connection.exec_driver_sql("SELECT current_user, session_user").one()
                if tuple(identity) != (role, role):
                    raise DatabaseError("STANDALONE_DATABASE_ROLE_INVALID")
        except SQLAlchemyError:
            raise DatabaseError("STANDALONE_DATABASE_CREDENTIAL_MISMATCH") from None
        finally:
            engine.dispose()


def check_database(database: PostgresDatabase, passwords: Mapping[str, str]) -> None:
    try:
        # Use the owner connection only for inspection of the schema and roles.
        with database.admin() as connection:
            revision = schema_revision(connection)
            if revision is None:
                raise DatabaseError("STANDALONE_DATABASE_NOT_INITIALIZED")
            if revision != REQUIRED_SCHEMA_REVISION:
                raise DatabaseError("STANDALONE_MIGRATION_REVIEW_REQUIRED")
            _role_attributes(connection)
        _role_connections(database, passwords)
    except SQLAlchemyError:
        raise DatabaseError("STANDALONE_DATABASE_UNAVAILABLE") from None


def _create_roles(connection: Connection, passwords: Mapping[str, str]) -> None:
    # Plain CREATE ROLE fails on a cluster-wide collision, including another
    # installation initializing a different database concurrently.
    driver = cast("psycopg.Connection[Any]", connection.connection.driver_connection)
    for role, password in sorted(passwords.items()):
        # Send a verifier so database statement logs do not receive the password.
        verifier = driver.pgconn.encrypt_password(
            password.encode(), role.encode(), b"scram-sha-256"
        ).decode("ascii")
        statement = sql.SQL(
            "CREATE ROLE {} LOGIN PASSWORD {} "
            "NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION"
        ).format(sql.Identifier(role), sql.Literal(verifier))
        connection.exec_driver_sql(statement.as_string())
    for role in sorted(AUTHORIZER_ROLES):
        name = sql.Identifier(role).as_string()
        connection.exec_driver_sql(
            f"CREATE ROLE {name} NOLOGIN "
            "NOSUPERUSER NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION"
        )
    database_name = sql.Identifier(
        connection.exec_driver_sql("SELECT current_database()").scalar_one()
    ).as_string()
    connection.exec_driver_sql(
        f"GRANT CONNECT ON DATABASE {database_name} TO " + ", ".join(sorted(LOGIN_ROLES))
    )
    connection.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")


def _require_schema_admin(connection: Connection) -> None:
    # Migrations transfer function ownership to isolated NOLOGIN roles and
    # require those roles to have no memberships in either direction.
    if not connection.exec_driver_sql(
        "SELECT rolsuper FROM pg_roles WHERE rolname=current_user AND current_user=session_user"
    ).scalar():
        raise DatabaseError("STANDALONE_DATABASE_ADMIN_REQUIRED")


def initialize_database(database: PostgresDatabase, passwords: Mapping[str, str]) -> bool:
    if set(passwords) != LOGIN_ROLES:
        raise DatabaseError("STANDALONE_DATABASE_ROLE_INVALID")
    try:
        with database.admin() as connection:
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
            revision = schema_revision(connection)
            if revision is not None and revision != REQUIRED_SCHEMA_REVISION:
                raise DatabaseError("STANDALONE_MIGRATION_REVIEW_REQUIRED")
            if revision is None:
                _require_schema_admin(connection)
                occupied: bool = connection.exec_driver_sql(
                    "SELECT EXISTS(SELECT 1 FROM pg_class "
                    "WHERE relnamespace='public'::regnamespace) "
                    "OR EXISTS(SELECT 1 FROM pg_proc WHERE pronamespace='public'::regnamespace) "
                    "OR EXISTS(SELECT 1 FROM pg_type WHERE typnamespace='public'::regnamespace) "
                    "OR EXISTS(SELECT 1 FROM pg_namespace "
                    "WHERE nspname NOT IN ('public','information_schema') AND nspname !~ '^pg_')"
                ).scalar_one()
                if occupied:
                    raise DatabaseError("STANDALONE_DATABASE_NOT_EMPTY")
                try:
                    _create_roles(connection, passwords)
                except DBAPIError as error:
                    if isinstance(error.orig, DuplicateObject):
                        raise DatabaseError("STANDALONE_DATABASE_ROLE_EXISTS") from None
                    raise
                _migrate(connection)
            _role_attributes(connection)
        _role_connections(database, passwords)
        return revision is None
    except (CommandError, psycopg.Error, SQLAlchemyError):
        raise DatabaseError("STANDALONE_DATABASE_SETUP_FAILED") from None


def upgrade_database(database: PostgresDatabase, passwords: Mapping[str, str]) -> None:
    """Apply migrations only when the operator explicitly requests an upgrade."""
    try:
        with database.admin() as connection:
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
            _require_schema_admin(connection)
            if schema_revision(connection) is None:
                raise DatabaseError("STANDALONE_DATABASE_NOT_INITIALIZED")
            _role_attributes(connection)
            _role_connections(database, passwords)
            _migrate(connection)
    except (CommandError, SQLAlchemyError):
        raise DatabaseError("STANDALONE_DATABASE_UPGRADE_FAILED") from None
