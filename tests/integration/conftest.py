"""Disposable PostgreSQL databases shared by identity and tenant integration tests."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from conceptflowai.db import create_database_engine

ROOT = Path(__file__).resolve().parents[2]


class PrivateDatabaseURL(str):
    """Prevent pytest fixture argument diagnostics from printing credentials."""

    def __repr__(self) -> str:
        return "<redacted database URL>"


@dataclass(frozen=True)
class IdentityDatabase:
    admin_engine: Engine
    runtime_engine: Engine
    database_url: str = field(repr=False)
    migration_url: str = field(repr=False)


def migration_config() -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return config


@contextmanager
def disposable_identity_database() -> Iterator[IdentityDatabase]:
    migration_url = os.environ.get("MIGRATION_DATABASE_URL") or dotenv_values(
        ROOT / ".env.migrations"
    ).get("MIGRATION_DATABASE_URL")
    runtime_url = os.environ.get("DATABASE_URL") or dotenv_values(ROOT / ".env").get("DATABASE_URL")
    if not migration_url or not runtime_url:
        message = "Identity integration requires migration and unprivileged runtime database URLs"
        if os.environ.get("CFA_REQUIRE_INTEGRATION") == "1":
            pytest.fail(message)
        pytest.skip(message)
    database_name = "conceptflowai_test_" + uuid4().hex
    administrator = create_database_engine(migration_url)
    admin_url = (
        make_url(migration_url).set(database=database_name).render_as_string(hide_password=False)
    )
    app_url = (
        make_url(runtime_url).set(database=database_name).render_as_string(hide_password=False)
    )
    admin = create_database_engine(admin_url)
    runtime = create_database_engine(app_url)
    try:
        with administrator.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            # Only a locally generated, identifier-safe database name is interpolated.
            connection.execute(text(f'CREATE DATABASE "{database_name}"'))
        with admin.begin() as connection:
            config = migration_config()
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        yield IdentityDatabase(admin, runtime, app_url, admin_url)
    finally:
        runtime.dispose()
        admin.dispose()
        with administrator.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)'))
        administrator.dispose()


@pytest.fixture(scope="session")
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


@pytest.fixture
def runtime_engine(identity_database: IdentityDatabase) -> Engine:
    return identity_database.runtime_engine


@pytest.fixture
def admin_engine(identity_database: IdentityDatabase) -> Engine:
    return identity_database.admin_engine


@pytest.fixture
def runtime_database_url(identity_database: IdentityDatabase) -> str:
    return PrivateDatabaseURL(identity_database.database_url)


@pytest.fixture
def migration_database_url(identity_database: IdentityDatabase) -> str:
    return PrivateDatabaseURL(identity_database.migration_url)
