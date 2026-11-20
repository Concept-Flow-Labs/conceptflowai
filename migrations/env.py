"""Migrations use a separate principal and never fall back to the API URL."""

from alembic import context
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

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
from conceptflowai.connectors.models import (  # noqa: F401
    ConnectorCommand,
    ConnectorConnection,
    ConnectorCredential,
    ConnectorEffect,
    ConnectorOAuthState,
    ConnectorQuota,
)
from conceptflowai.db import create_database_engine
from conceptflowai.delivery.models import (  # noqa: F401
    DeliveryApproval,
    DeliveryAttempt,
    DeliveryEffect,
    DeliveryEvent,
    DeliveryQuotaWindow,
    DeliveryRecipientBinding,
    DeliveryStandingAuthorization,
    DeliveryWorkspaceQuotaWindow,
)
from conceptflowai.operations.models import WorkspaceDeletionJob  # noqa: F401
from conceptflowai.planning.models import (  # noqa: F401
    PlanningAttempt,
    PlanningBudgetWindow,
    PlanningJob,
    PlanningPayload,
)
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
from conceptflowai.triggers.models import JsonTrigger, JsonTriggerCommand  # noqa: F401
from conceptflowai.workflows.models import Workflow, WorkflowDraft, WorkflowRevision  # noqa: F401


class MigrationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env.migrations",
        extra="forbid",
        hide_input_in_errors=True,
    )

    migration_database_url: SecretStr


config = context.config
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    settings = MigrationSettings()
    engine = create_database_engine(settings.migration_database_url.get_secret_value())
    try:
        context.configure(
            url=engine.url,
            target_metadata=target_metadata,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
        )
        with context.begin_transaction():
            context.run_migrations()
    finally:
        engine.dispose()


def run_migrations_online() -> None:
    supplied = config.attributes.get("connection")
    if supplied is not None:
        context.configure(connection=supplied, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return
    settings = MigrationSettings()
    engine = create_database_engine(settings.migration_database_url.get_secret_value())
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
