"""External PostgreSQL configuration and explicit standalone schema setup."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import PostgresDsn
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from conceptflowai.api.health import REQUIRED_SCHEMA_REVISION
from conceptflowai.standalone import migrations
from conceptflowai.standalone.postgres import LOGIN_ROLES, DatabaseError, PostgresDatabase


def test_database_url_comes_from_dotenv_and_projections_keep_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "DATABASE_URL='postgresql://admin:a%40b@db.example.test:5433/workspace"
        "?sslmode=verify-full&sslrootcert=%2Ftmp%2Fca.pem'\n"
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://other:other@localhost/other")
    database = PostgresDatabase.from_dotenv(env)
    role_url = make_url(database.role_url("conceptflowai_app", "secret-role"))
    assert role_url.username == "conceptflowai_app" and role_url.password == "secret-role"
    assert (role_url.host, role_url.port, role_url.database) == (
        "db.example.test",
        5433,
        "workspace",
    )
    assert role_url.query == {
        "sslmode": "verify-full",
        "sslrootcert": "/tmp/ca.pem",
        "connect_timeout": "5",
    }
    assert "secret-role" not in repr(role_url) and "a@b" not in repr(database)


def test_dotenv_does_not_fall_back_to_an_ambient_database_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://other:other@localhost/other")
    with pytest.raises(DatabaseError, match="STANDALONE_DATABASE_URL_REQUIRED"):
        PostgresDatabase.from_dotenv(tmp_path / ".env")


def test_unix_socket_url_is_accepted_by_worker_settings() -> None:
    database = PostgresDatabase("postgresql://admin:secret@/workspace?host=/tmp/cfa-db")
    role_url = database.role_url("conceptflowai_app", "fixture-role-secret")
    PostgresDsn(role_url)
    assert make_url(role_url).query["host"] == "/tmp/cfa-db"


@pytest.mark.parametrize(
    "value",
    [
        "mysql://admin:private-secret@localhost/workspace",
        "postgresql://admin:private-secret@localhost/",
        "postgresql://admin:private-secret@/workspace",
        "postgresql://conceptflowai_app:private-secret@localhost/workspace",
        "postgresql://admin:private-secret@localhost/workspace?user=admin",
        "postgresql://admin:private-secret@localhost/workspace?password=override",
        "postgresql://admin:private-secret@localhost/workspace?options=-c+role%3Dadmin",
        "postgresql://admin:private-secret@localhost/workspace?sslmode=disable&sslmode=require",
    ],
)
def test_invalid_or_role_overriding_urls_fail_without_printing_secrets(value: str) -> None:
    with pytest.raises(DatabaseError, match="STANDALONE_DATABASE_URL_INVALID") as error:
        PostgresDatabase(value)
    assert "private-secret" not in str(error.value)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> tuple[PostgresDatabase, Mock, list[str]]:
    database = PostgresDatabase("postgresql://admin:private-secret@127.0.0.1/workspace")
    connection = Mock()
    events: list[str] = []

    @contextmanager
    def admin() -> Iterator[Mock]:
        try:
            yield connection
        except Exception:
            events.append("rollback")
            raise
        else:
            events.append("commit")

    monkeypatch.setattr(database, "admin", admin)
    return database, connection, events


def passwords() -> dict[str, str]:
    return dict.fromkeys(LOGIN_ROLES, "fixture-role-secret")


def test_role_creation_sends_scram_verifiers_instead_of_passwords() -> None:
    connection = Mock()
    encrypt = connection.connection.driver_connection.pgconn.encrypt_password
    encrypt.return_value = b"SCRAM-SHA-256$fixture-verifier"
    connection.exec_driver_sql.return_value.scalar_one.return_value = "workspace"
    migrations._create_roles(connection, passwords())
    statements = [item.args[0] for item in connection.exec_driver_sql.call_args_list]
    assert encrypt.call_count == len(LOGIN_ROLES)
    assert not any("fixture-role-secret" in statement for statement in statements)
    assert sum("PASSWORD 'SCRAM-SHA-256$fixture-verifier'" in stmt for stmt in statements) == len(
        LOGIN_ROLES
    )


@pytest.mark.parametrize("occupied", [False, True])
def test_initialization_provisions_only_a_fresh_database(
    database: tuple[PostgresDatabase, Mock, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    occupied: bool,
) -> None:
    instance, connection, events = database
    created, migrate, verify = Mock(), Mock(), Mock()
    connection.exec_driver_sql.return_value.scalar_one.return_value = occupied
    monkeypatch.setattr(migrations, "schema_revision", Mock(return_value=None))
    monkeypatch.setattr(migrations, "_require_schema_admin", Mock())
    monkeypatch.setattr(migrations, "_create_roles", created)
    monkeypatch.setattr(migrations, "_migrate", migrate)
    monkeypatch.setattr(migrations, "_role_attributes", Mock())
    monkeypatch.setattr(migrations, "_role_connections", verify)
    if occupied:
        with pytest.raises(DatabaseError, match="STANDALONE_DATABASE_NOT_EMPTY"):
            migrations.initialize_database(instance, passwords())
        assert events == ["rollback"]
        created.assert_not_called()
        migrate.assert_not_called()
        verify.assert_not_called()
    else:
        assert migrations.initialize_database(instance, passwords()) is True
        assert events == ["commit"]
        created.assert_called_once_with(connection, passwords())
        migrate.assert_called_once_with(connection)
        verify.assert_called_once_with(instance, passwords())


def test_initialization_rolls_back_role_and_schema_changes_on_failure(
    database: tuple[PostgresDatabase, Mock, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    instance, connection, events = database
    connection.exec_driver_sql.return_value.scalar_one.return_value = False
    monkeypatch.setattr(migrations, "schema_revision", Mock(return_value=None))
    monkeypatch.setattr(migrations, "_require_schema_admin", Mock())
    monkeypatch.setattr(migrations, "_create_roles", Mock())
    error = OperationalError("private query", {}, RuntimeError("private password"))
    monkeypatch.setattr(migrations, "_migrate", Mock(side_effect=error))
    with pytest.raises(DatabaseError, match="STANDALONE_DATABASE_SETUP_FAILED") as result:
        migrations.initialize_database(instance, passwords())
    assert events == ["rollback"]
    assert "private" not in str(result.value)


def test_reinitializing_a_current_database_only_verifies_roles(
    database: tuple[PostgresDatabase, Mock, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    instance, connection, _ = database
    created, migrate, verify = Mock(), Mock(), Mock()
    monkeypatch.setattr(migrations, "schema_revision", Mock(return_value=REQUIRED_SCHEMA_REVISION))
    monkeypatch.setattr(migrations, "_create_roles", created)
    monkeypatch.setattr(migrations, "_migrate", migrate)
    monkeypatch.setattr(migrations, "_role_attributes", verify)
    monkeypatch.setattr(migrations, "_role_connections", Mock())
    assert migrations.initialize_database(instance, passwords()) is False
    created.assert_not_called()
    migrate.assert_not_called()
    verify.assert_called_once_with(connection)


@pytest.mark.parametrize(
    ("revision", "expected"),
    [
        (None, "STANDALONE_DATABASE_NOT_INITIALIZED"),
        ("older", "STANDALONE_MIGRATION_REVIEW_REQUIRED"),
    ],
)
def test_start_checks_schema_without_initializing_or_upgrading(
    database: tuple[PostgresDatabase, Mock, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    revision: str | None,
    expected: str,
) -> None:
    instance, connection, _ = database
    monkeypatch.setattr(migrations, "schema_revision", Mock(return_value=revision))
    with pytest.raises(DatabaseError, match=expected):
        migrations.check_database(instance, passwords())
    assert connection.exec_driver_sql.call_args_list == []
