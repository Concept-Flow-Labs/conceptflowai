"""Bootstrap only the private native cluster, using the normal role/migration chain."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from importlib.resources import as_file, files
from pathlib import Path
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from psycopg import sql

from conceptflowai.api.health import REQUIRED_SCHEMA_REVISION
from conceptflowai.db import create_database_engine
from conceptflowai.standalone.postgres import LOGIN_ROLES, NativePostgresError

if TYPE_CHECKING:
    from conceptflowai.standalone.postgres import NativePostgres


@contextmanager
def migration_resources() -> Iterator[tuple[Path, Path, Path]]:
    package = files("conceptflowai").joinpath("_standalone")
    if package.is_dir():
        with as_file(package) as root:
            paths = root / "roles.sql", root / "alembic.ini", root / "migrations"
            if not all(path.exists() for path in paths):
                raise NativePostgresError("STANDALONE_MIGRATION_RESOURCES_MISSING")
            yield paths
        return
    root = Path(__file__).resolve().parents[3]
    paths = root / "infra/compose/initdb/010-roles.sql", root / "alembic.ini", root / "migrations"
    if not (root / "pyproject.toml").is_file() or not all(path.exists() for path in paths):
        raise NativePostgresError("STANDALONE_MIGRATION_RESOURCES_MISSING")
    yield paths


def schema_revision(server: NativePostgres) -> str | None:
    with server.connect() as connection:
        present = connection.execute("SELECT to_regclass('public.alembic_version')").fetchone()
        if present is None or present[0] is None:
            return None
        revisions = connection.execute("SELECT version_num FROM alembic_version").fetchall()
        if not revisions:
            return None
        if len(revisions) != 1 or not isinstance(revisions[0][0], str):
            raise NativePostgresError("STANDALONE_MIGRATION_REVIEW_REQUIRED")
        return revisions[0][0]


def _migrate(server: NativePostgres, configuration: Path, directory: Path) -> None:
    engine = create_database_engine(server.admin_url())
    try:
        with engine.begin() as connection:
            config = Config(str(configuration))
            config.set_main_option("script_location", str(directory))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()
    if schema_revision(server) != REQUIRED_SCHEMA_REVISION:
        raise NativePostgresError("STANDALONE_MIGRATION_REVISION_INVALID")


NOLOGIN_ROLES = frozenset(
    {
        "conceptflowai_delivery_authorizer",
        "conceptflowai_scheduler_authorizer",
        "conceptflowai_connection_authorizer",
        "conceptflowai_connector_authorizer",
        "conceptflowai_purge_authorizer",
    }
)


def _verify_roles(server: NativePostgres, passwords: Mapping[str, str]) -> None:
    import psycopg

    with server.connect() as connection:
        rows = connection.execute(
            "SELECT r.rolname,r.rolcanlogin,r.rolsuper,r.rolbypassrls,r.rolcreatedb,"
            "r.rolcreaterole,r.rolreplication,r.rolinherit,"
            "(SELECT count(*) FROM pg_auth_members m WHERE m.member=r.oid) "
            "FROM pg_roles r WHERE r.rolname=ANY(%s)",
            (list(LOGIN_ROLES | NOLOGIN_ROLES),),
        ).fetchall()
        if len(rows) != len(LOGIN_ROLES | NOLOGIN_ROLES) or any(
            row[1] != (row[0] in LOGIN_ROLES) or any(row[2:]) for row in rows
        ):
            raise NativePostgresError("STANDALONE_DATABASE_ROLE_INVALID")
    try:
        for role, password in passwords.items():
            with server.connect_as(role, password) as connection:
                identity = connection.execute("SELECT current_user").fetchone()
                if identity != (role,):
                    raise NativePostgresError("STANDALONE_DATABASE_ROLE_INVALID")
    except psycopg.OperationalError:
        raise NativePostgresError("STANDALONE_DATABASE_CREDENTIAL_MISMATCH") from None


def bootstrap_database(server: NativePostgres, role_passwords: Mapping[str, str]) -> bool:
    if set(role_passwords) != LOGIN_ROLES:
        raise NativePostgresError("STANDALONE_DATABASE_ROLE_INVALID")
    with server.connect("postgres") as connection:
        databases = {
            row[0]
            for row in connection.execute("SELECT datname FROM pg_database WHERE NOT datistemplate")
        }
        if not databases <= {"postgres", "conceptflowai"}:
            raise NativePostgresError("STANDALONE_DATABASE_UNEXPECTED_CONTENT")
        if "conceptflowai" not in databases:
            connection.commit()
            connection.autocommit = True
            connection.execute("CREATE DATABASE conceptflowai OWNER conceptflowai")
    current = schema_revision(server)
    if current == REQUIRED_SCHEMA_REVISION:
        _verify_roles(server, role_passwords)
        return False
    if current is not None:
        raise NativePostgresError("STANDALONE_MIGRATION_REVIEW_REQUIRED")
    with server.connect() as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace "
                "AND relkind IN ('r','p','v','m','f')"
            )
        }
        if tables - {"alembic_version"}:
            raise NativePostgresError("STANDALONE_DATABASE_UNEXPECTED_CONTENT")
    with migration_resources() as (roles, configuration, directory):
        with server.connect() as connection:
            # Role creation and replacement of template fixture passwords commit
            # together; no template password is visible to another connection.
            connection.execute(roles.read_text(), prepare=False)
            for role, password in role_passwords.items():
                connection.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
        _migrate(server, configuration, directory)
    _verify_roles(server, role_passwords)
    return True


def upgrade_database(server: NativePostgres) -> None:
    """An explicit CLI upgrade; never invoked automatically on an old schema."""
    if schema_revision(server) is None:
        raise NativePostgresError("STANDALONE_DATABASE_NOT_INITIALIZED")
    try:
        with migration_resources() as (_, configuration, directory):
            _migrate(server, configuration, directory)
    except NativePostgresError:
        raise
    except Exception:
        raise NativePostgresError("STANDALONE_DATABASE_UPGRADE_FAILED") from None
