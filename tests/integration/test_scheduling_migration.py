"""Scheduling rollback refuses retained authority and revokes source projections."""

from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import delete, text
from sqlalchemy.exc import DBAPIError

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import transaction
from conceptflowai.scheduling.models import InputCollection
from conceptflowai.scheduling.repository import CollectionSpec, SchedulingRepository
from conceptflowai.tenancy.repository import TenancyRepository
from tests.integration.conftest import disposable_identity_database, migration_config

pytestmark = pytest.mark.integration


def test_scheduling_downgrade_refuses_history_then_revokes_column_grants() -> None:
    with disposable_identity_database() as database:
        actor = (
            AuthStore(database.runtime_engine)
            .sign_in(
                VerifiedIdentity("schedule-rollback", uuid4().hex, None, False),
                600,
            )[1]
            .user_id
        )
        workspace = TenancyRepository(database.runtime_engine).list_workspaces(actor)[0].id
        collection = SchedulingRepository(database.runtime_engine).create_collection(
            actor,
            workspace,
            CollectionSpec("Rollback fixture"),
            uuid4().hex,
            "a" * 64,
        )
        config = migration_config()
        with pytest.raises(DBAPIError), database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0009_xlsx_uploads")
        assert (
            SchedulingRepository(database.runtime_engine).get_collection(actor, collection.id).id
            == collection.id
        )
        with transaction(database.admin_engine) as session:
            # Remove only this isolated fixture after proving refusal. No runtime
            # or source history is discarded to make a production rollback work.
            session.execute(delete(InputCollection).where(InputCollection.id == collection.id))
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0009_xlsx_uploads")
            assert connection.scalar(text("SELECT to_regclass('public.input_collections')")) is None
            for role in ("conceptflowai_scheduler_worker", "conceptflowai_scheduler_authorizer"):
                assert (
                    connection.scalar(
                        text("SELECT has_any_column_privilege(:role,'users','SELECT')"),
                        {"role": role},
                    )
                    is False
                )
            command.upgrade(config, "head")
            assert (
                connection.scalar(text("SELECT to_regclass('public.input_collections')"))
                is not None
            )
