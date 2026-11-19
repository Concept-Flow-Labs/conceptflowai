"""Generate a private local scheduler credential without committing a password."""

import os
import secrets
import stat
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import make_url

from conceptflowai.db import create_database_engine


class LocalSetupError(ValueError):
    """Only deliberately public setup guidance may use this exception."""


def configure_local_scheduler(root: Path) -> bool:
    target = root / ".env.scheduler"
    if target.is_symlink():
        raise LocalSetupError("Scheduler configuration must not be a symlink")
    if target.exists():
        if stat.S_IMODE(target.stat().st_mode) & 0o077:
            raise LocalSetupError("Restrict .env.scheduler permissions to0600 before continuing")
        raise LocalSetupError(
            "Preserve existing .env.scheduler; configure its role without replacing it"
        )
    source = os.environ.get("MIGRATION_DATABASE_URL") or dotenv_values(
        root / ".env.migrations"
    ).get("MIGRATION_DATABASE_URL")
    if not source:
        raise LocalSetupError("Configure the separate local migration environment first")
    migration = make_url(source)
    if (
        migration.host not in {"localhost", "127.0.0.1", "::1"}
        or migration.port != 55432
        or migration.database != "conceptflowai"
    ):
        raise LocalSetupError(
            "This setup command supports only the documented local development database"
        )
    try:
        content = (root / "infra/env/scheduler.env.example").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise LocalSetupError("Restore the public scheduler template before setup") from None
    if sum(line.startswith("SCHEDULER_DATABASE_URL=") for line in content.splitlines()) != 1:
        raise LocalSetupError("Repair the public scheduler template before setup")
    password = secrets.token_urlsafe(32)
    worker_url = migration.set(
        username="conceptflowai_scheduler_worker", password=password, query={}
    ).render_as_string(hide_password=False)
    engine = create_database_engine(source)
    try:
        with engine.begin() as connection:
            for role, login in (
                ("conceptflowai_scheduler_worker", "LOGIN"),
                ("conceptflowai_scheduler_authorizer", "NOLOGIN"),
            ):
                exists = connection.scalar(
                    text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:role)"),
                    {"role": role},
                )
                if not exists:
                    # Both identifiers and modes are fixed local roles above.
                    connection.execute(
                        text(
                            f"CREATE ROLE {role} {login} NOSUPERUSER NOBYPASSRLS NOINHERIT "
                            "NOCREATEDB NOCREATEROLE NOREPLICATION"
                        )
                    )
            allowed = connection.scalar(
                text(
                    "SELECT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls "
                    "AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication "
                    "AND NOT rolinherit "
                    "FROM pg_roles WHERE rolname='conceptflowai_scheduler_worker'"
                )
            )
            if allowed is not True:
                raise LocalSetupError("The local scheduler role needs a privilege review")
            helper_safe = connection.scalar(
                text(
                    "SELECT NOT rolcanlogin AND NOT rolsuper AND NOT rolbypassrls "
                    "AND NOT rolcreatedb AND NOT rolcreaterole AND NOT rolreplication "
                    "AND NOT rolinherit FROM pg_roles "
                    "WHERE rolname='conceptflowai_scheduler_authorizer'"
                )
            )
            if helper_safe is not True:
                raise LocalSetupError("The local scheduler helper needs a privilege review")
            connection.execute(
                text("GRANT CONNECT ON DATABASE conceptflowai TO conceptflowai_scheduler_worker")
            )
            # psycopg's SQL literal escaping avoids SQL/shell interpolation. Neither
            # the credential nor the composed statement is printed on failure.
            driver = connection.connection.driver_connection
            assert driver is not None
            driver.execute(
                sql.SQL("ALTER ROLE conceptflowai_scheduler_worker PASSWORD {}").format(
                    sql.Literal(password)
                )
            )
        content = (
            "\n".join(
                "SCHEDULER_DATABASE_URL=" + worker_url
                if line.startswith("SCHEDULER_DATABASE_URL=")
                else line
                for line in content.splitlines()
            )
            + "\n"
        )
        descriptor, temporary = tempfile.mkstemp(prefix=".env.scheduler.", dir=root)
        try:
            with os.fdopen(descriptor, "w") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if target.exists():
                raise LocalSetupError(
                    "Scheduler configuration appeared; preserve it and retry manually"
                )
            os.link(temporary, target)
        finally:
            os.unlink(temporary)
    finally:
        engine.dispose()
    return True


def main() -> int:
    try:
        configure_local_scheduler(Path.cwd())
    except LocalSetupError as error:
        # These deliberately fixed messages do not include DSNs/provider data.
        print(str(error), file=sys.stderr)
        return 2
    except Exception:
        print("Local scheduler setup failed; no credential was printed.", file=sys.stderr)
        return 1
    print(
        "Created private .env.scheduler with schedules disabled. "
        "Keep this file out of version control."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
