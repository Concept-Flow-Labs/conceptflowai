from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text

from conceptflowai.artifacts.models import Artifact  # noqa: F401
from conceptflowai.connections.models import (  # noqa: F401
    ConnectionRequestWindow,
    ConnectionWorkspaceCapacity,
    SourceConnection,
    SourceImportFile,
    SourceImportJob,
    SourceImportJobFile,
    SourcePollOccurrence,
)
from conceptflowai.db import create_database_engine
from conceptflowai.operations.models import WorkspaceDeletionJob  # noqa: F401
from conceptflowai.runtime.models import (  # noqa: F401
    ArtifactReference,
    Run,
    RunEvent,
    RunStep,
    RuntimeOutbox,
    RuntimeWorkspaceCapacity,
    StepAttempt,
)
from conceptflowai.scheduling.models import (  # noqa: F401
    InputCollection,
    InputItem,
    RunInputAssignment,
    ScheduleBinding,
    ScheduleOccurrence,
)
from conceptflowai.tenancy.models import Base
from conceptflowai.workflows.models import Workflow, WorkflowDraft, WorkflowRevision  # noqa: F401

pytestmark = pytest.mark.integration


def test_models_match_migration_schema(admin_engine: Engine) -> None:
    with admin_engine.connect() as connection:
        context = MigrationContext.configure(connection)
        assert compare_metadata(context, Base.metadata) == []


def test_migration_roundtrip_preserves_roles_and_recreates_schema(admin_engine: Engine) -> None:
    database_name = "conceptflowai_roundtrip_" + uuid4().hex
    new_url = admin_engine.url.set(database=database_name).render_as_string(hide_password=False)
    engine = create_database_engine(new_url)
    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    try:
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'CREATE DATABASE "{database_name}"'))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "base")
            assert connection.scalar(text("SELECT to_regclass('public.workspaces')")) is None
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            assert (
                connection.scalar(text("SELECT to_regclass('public.workspaces')")) == "workspaces"
            )
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM pg_roles WHERE rolname = 'conceptflowai_app'")
                )
                == 1
            )
    finally:
        engine.dispose()
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)'))
