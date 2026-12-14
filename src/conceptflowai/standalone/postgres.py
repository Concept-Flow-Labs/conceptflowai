"""Connections to the PostgreSQL database supplied by the standalone operator."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.exc import ArgumentError

from conceptflowai.db import create_database_engine
from conceptflowai.planning.environment import read_dotenv

LOGIN_ROLES = frozenset(
    {
        "conceptflowai_app",
        "conceptflowai_artifact_worker",
        "conceptflowai_runtime_worker",
        "conceptflowai_planning_worker",
        "conceptflowai_delivery_worker",
        "conceptflowai_scheduler_worker",
        "conceptflowai_connection_worker",
        "conceptflowai_connector_worker",
        "conceptflowai_purge_operator",
    }
)
AUTHORIZER_ROLES = frozenset(
    {
        "conceptflowai_delivery_authorizer",
        "conceptflowai_scheduler_authorizer",
        "conceptflowai_connection_authorizer",
        "conceptflowai_connector_authorizer",
        "conceptflowai_operations_authorizer",
        "conceptflowai_purge_authorizer",
    }
)
TRANSPORT_OPTIONS = frozenset({"host", "sslmode", "sslrootcert", "connect_timeout"})


class DatabaseError(RuntimeError):
    """Fixed diagnostics that never reveal the URL or driver output."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class PostgresDatabase:
    def __init__(self, value: str) -> None:
        try:
            url = make_url(value)
            if (
                url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}
                or not url.database
                or not url.username
                or url.username in LOGIN_ROLES | AUTHORIZER_ROLES
                or not (url.host or url.query.get("host"))
                or any(
                    key not in TRANSPORT_OPTIONS or not isinstance(setting, str) or not setting
                    for key, setting in url.query.items()
                )
            ):
                raise ValueError
            # The worker settings require an authority host. The query's host
            # still takes precedence for Unix-socket connections.
            self._url: URL = url.set(drivername="postgresql+psycopg", host=url.host or "localhost")
            if "connect_timeout" not in url.query:
                self._url = self._url.update_query_dict({"connect_timeout": "5"})
        except (ArgumentError, ValueError):
            raise DatabaseError("STANDALONE_DATABASE_URL_INVALID") from None

    @classmethod
    def from_dotenv(cls, path: Path = Path(".env")) -> PostgresDatabase:
        try:
            value = read_dotenv(path).get("DATABASE_URL")
        except (OSError, ValueError):
            raise DatabaseError("STANDALONE_DATABASE_URL_INVALID") from None
        if not value or not value.strip():
            raise DatabaseError("STANDALONE_DATABASE_URL_REQUIRED")
        return cls(value.strip())

    def role_url(self, role: str, password: str) -> str:
        if role not in LOGIN_ROLES or not password:
            raise DatabaseError("STANDALONE_DATABASE_ROLE_INVALID")
        return self._url.set(username=role, password=password).render_as_string(hide_password=False)

    @contextmanager
    def admin(self) -> Iterator[Connection]:
        engine = create_database_engine(self._url.render_as_string(hide_password=False))
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql("SET LOCAL search_path TO public")
                yield connection
        finally:
            engine.dispose()
