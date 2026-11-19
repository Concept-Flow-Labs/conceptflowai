"""Ownership guard regressions run in databases created solely by these tests."""

import os
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from conceptflowai.artifacts.repository import verify_artifact_worker_role
from conceptflowai.db import RuntimeRoleError, create_database_engine, verify_runtime_role

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("owner_role", "table_name", "guard"),
    [
        ("conceptflowai_app", "artifacts", verify_runtime_role),
        (
            "conceptflowai_artifact_worker",
            "guard_future_resource",
            verify_artifact_worker_role,
        ),
    ],
)
def test_runtime_guards_reject_public_table_ownership(
    admin_engine: Engine,
    runtime_engine: Engine,
    owner_role: str,
    table_name: str,
    guard: Callable[[Engine], None],
) -> None:
    database_name = "conceptflowai_role_guard_" + uuid4().hex
    administrator_url = admin_engine.url.set(database=database_name)
    target_url = runtime_engine.url
    root = Path(__file__).resolve().parents[2]
    if owner_role == "conceptflowai_artifact_worker":
        configured = os.environ.get("ARTIFACT_DATABASE_URL") or dotenv_values(
            root / ".env.artifacts"
        ).get("ARTIFACT_DATABASE_URL")
        target_url = (
            make_url(configured)
            if configured
            else target_url.set(username=owner_role, password="conceptflowai-artifact-worker-local")
        )
    target_url = target_url.set(database=database_name)
    administrator = create_database_engine(administrator_url.render_as_string(hide_password=False))
    target = create_database_engine(target_url.render_as_string(hide_password=False))
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    try:
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            # Database/table/role identifiers here are fixed test values or a generated UUID.
            connection.execute(text(f'CREATE DATABASE "{database_name}"'))
        with administrator.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        guard(target)
        with administrator.begin() as connection:
            if table_name == "guard_future_resource":
                connection.execute(text("CREATE TABLE guard_future_resource (id integer)"))
            connection.execute(text(f'ALTER TABLE "{table_name}" OWNER TO "{owner_role}"'))
        with pytest.raises(RuntimeRoleError):
            guard(target)
    finally:
        target.dispose()
        administrator.dispose()
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)'))
