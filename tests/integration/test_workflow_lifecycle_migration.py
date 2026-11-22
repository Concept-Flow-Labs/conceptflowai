"""Archive migration preserves data/roles and refuses retained lifecycle history."""

from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import delete, text
from sqlalchemy.exc import DBAPIError

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import transaction
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.models import Workflow
from conceptflowai.workflows.repository import WorkflowNotFoundError, WorkflowRepository
from tests.integration.conftest import disposable_identity_database, migration_config
from tests.integration.test_workflow_repository import definition

pytestmark = pytest.mark.integration
HELPER = "conceptflowai_operations_authorizer"


def privilege_snapshot(connection: Any) -> dict[str, Any]:
    columns = connection.execute(
        text(
            "SELECT table_name,column_name,privilege_type "
            "FROM information_schema.column_privileges "
            "WHERE grantee=:role AND table_schema='public' ORDER BY 1,2,3"
        ),
        {"role": HELPER},
    ).all()
    function = connection.scalar(
        text("SELECT has_function_privilege(:role,'workspace_active(uuid)','EXECUTE')"),
        {"role": HELPER},
    )
    roles = connection.execute(
        text(
            "SELECT rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb "
            "FROM pg_roles WHERE rolname LIKE 'conceptflowai_%' ORDER BY rolname"
        )
    ).all()
    return {"columns": columns, "workspace_projection_execute": function, "roles": roles}


def test_workflow_deletion_migration_preserves_existing_drafts_and_fences_downgrade() -> None:
    with disposable_identity_database() as database:
        actor = (
            AuthStore(database.runtime_engine)
            .sign_in(VerifiedIdentity("deletion-roundtrip", uuid4().hex, None, False), 600)[1]
            .user_id
        )
        workspace = TenancyRepository(database.runtime_engine).list_workspaces(actor)[0].id
        repository = WorkflowRepository(database.runtime_engine)
        workflow, draft = repository.create(
            actor, workspace, "Existing draft", "", definition, uuid4().hex, "a" * 64
        )
        config = migration_config()
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0019_connector_catalog")
            assert (
                connection.scalar(text("SELECT conceptflowai_schema_revision()"))
                == "0019_connector_catalog"
            )
            assert (
                connection.scalar(
                    text(
                        "SELECT has_column_privilege("
                        ":role,'workflow_drafts','workspace_id','SELECT')"
                    ),
                    {"role": HELPER},
                )
                is True
            )
            command.upgrade(config, "head")
        assert repository.get(actor, workflow.id) == (workflow, draft)

        repository.delete(actor, workflow.id, workflow.lifecycle_version, workflow.updated_at)
        with (
            pytest.raises(DBAPIError, match="Cannot downgrade after permanent workflow deletion"),
            database.admin_engine.begin() as connection,
        ):
            config.attributes["connection"] = connection
            command.downgrade(config, "0019_connector_catalog")
        with pytest.raises(WorkflowNotFoundError):
            repository.get(actor, workflow.id)


def test_empty_archive_migration_roundtrip_preserves_existing_content_and_prior_privileges() -> (
    None
):
    with disposable_identity_database() as database:
        actor = (
            AuthStore(database.runtime_engine)
            .sign_in(VerifiedIdentity("archive-roundtrip", uuid4().hex, None, False), 600)[1]
            .user_id
        )
        workspace = TenancyRepository(database.runtime_engine).list_workspaces(actor)[0].id
        repository = WorkflowRepository(database.runtime_engine)
        workflow, draft = repository.create(
            actor, workspace, "Existing draft", "Retained", definition, uuid4().hex, "a" * 64
        )
        config = migration_config()
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0016_generated_artifact_trigger")
            baseline = privilege_snapshot(connection)
            assert (
                connection.scalar(text("SELECT to_regclass('public.workflow_lifecycle_commands')"))
                is None
            )
            stored = connection.execute(
                text(
                    "SELECT name,description,owner_user_id,published_revision "
                    "FROM workflows WHERE id=:id"
                ),
                {"id": workflow.id},
            ).one()
            assert tuple(stored) == ("Existing draft", "Retained", actor, None)
            command.upgrade(config, "head")
        reopened, current = repository.get(actor, workflow.id)
        assert (reopened.id, reopened.name, reopened.description, reopened.owner_user_id) == (
            workflow.id,
            workflow.name,
            workflow.description,
            workflow.owner_user_id,
        )
        assert (
            reopened.lifecycle_state == "ACTIVE"
            and reopened.lifecycle_version == 1
            and reopened.archived_at is None
        )
        assert current == draft
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0016_generated_artifact_trigger")
            assert privilege_snapshot(connection) == baseline
            assert (
                connection.scalar(text("SELECT to_regprocedure('workflow_active(uuid,uuid)')"))
                is None
            )
            assert (
                connection.scalar(
                    text(
                        "SELECT to_regprocedure("
                        "'workflow_set_lifecycle(uuid,integer,boolean,text,text)')"
                    )
                )
                is None
            )
            assert (
                connection.scalar(
                    text(
                        "SELECT count(*) FROM pg_attribute "
                        "WHERE attrelid='public.workflows'::regclass AND NOT attisdropped "
                        "AND attname IN ('lifecycle_state','lifecycle_version','archived_at')"
                    )
                )
                == 0
            )
            command.upgrade(config, "head")
        assert repository.get(actor, workflow.id)[1] == draft


@pytest.mark.parametrize("restore", [False, True], ids=["archived", "restored-history"])
def test_archive_downgrade_refuses_retained_history_even_after_restore(restore: bool) -> None:
    with disposable_identity_database() as database:
        actor = (
            AuthStore(database.runtime_engine)
            .sign_in(VerifiedIdentity("archive-retained", uuid4().hex, None, False), 600)[1]
            .user_id
        )
        workspace = TenancyRepository(database.runtime_engine).list_workspaces(actor)[0].id
        repository = WorkflowRepository(database.runtime_engine)
        workflow, draft = repository.create(
            actor, workspace, "Retained", "", definition, uuid4().hex, "a" * 64
        )
        archived = repository.transition_lifecycle(actor, workflow.id, 1, True, "archive", "b" * 64)
        if restore:
            repository.transition_lifecycle(
                actor, workflow.id, archived.lifecycle_version, False, "restore", "c" * 64
            )
        before = repository.get(actor, workflow.id)
        config = migration_config()
        with pytest.raises(DBAPIError), database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0016_generated_artifact_trigger")
        assert repository.get(actor, workflow.id) == before
        assert before[1] == draft
        with transaction(database.admin_engine) as session:
            # Remove only this disposable fixture after proving a production
            # rollback would refuse to discard retained lifecycle history.
            session.execute(delete(Workflow).where(Workflow.id == workflow.id))
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0016_generated_artifact_trigger")
            command.upgrade(config, "head")
        with database.admin_engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM workflow_lifecycle_commands")) == 0


def test_archive_helper_has_no_payload_privileges_and_functions_have_narrow_callers() -> None:
    with disposable_identity_database() as database, database.admin_engine.connect() as connection:
        role = connection.execute(
            text(
                "SELECT rolcanlogin,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb "
                "FROM pg_roles WHERE rolname=:role"
            ),
            {"role": HELPER},
        ).one()
        assert tuple(role) == (False, False, False, False, False)
        assert (
            connection.scalar(
                text(
                    "SELECT count(*) FROM pg_auth_members a "
                    "JOIN pg_roles r ON r.oid=a.member OR r.oid=a.roleid WHERE r.rolname=:role"
                ),
                {"role": HELPER},
            )
            == 0
        )
        for table, column in (
            ("workflow_drafts", "definition"),
            ("workflow_revisions", "definition"),
            ("runs", "inputs"),
            ("planning_payloads", "input_payload"),
            ("delivery_effects", "payload"),
            ("artifacts", "object_key"),
            ("users", "email"),
        ):
            assert (
                connection.scalar(
                    text("SELECT has_column_privilege(:role,:table,:column,'SELECT')"),
                    {"role": HELPER, "table": table, "column": column},
                )
                is False
            )
        for role_name in (
            "conceptflowai_artifact_worker",
            "conceptflowai_runtime_worker",
            "conceptflowai_scheduler_worker",
            "conceptflowai_planning_worker",
            "conceptflowai_delivery_worker",
        ):
            assert (
                connection.scalar(
                    text(
                        "SELECT has_function_privilege(:role,"
                        "'workflow_set_lifecycle(uuid,integer,boolean,text,text)','EXECUTE')"
                    ),
                    {"role": role_name},
                )
                is False
            )
        assert (
            connection.scalar(
                text(
                    "SELECT has_function_privilege('conceptflowai_app',"
                    "'workflow_set_lifecycle(uuid,integer,boolean,text,text)','EXECUTE')"
                )
            )
            is True
        )
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert (
                connection.scalar(
                    text(
                        "SELECT has_table_privilege("
                        "'conceptflowai_app','workflow_lifecycle_commands',:privilege)"
                    ),
                    {"privilege": privilege},
                )
                is False
            )
        for function in (
            "workflow_archived_write_guard()",
            "workflow_lifecycle_guard()",
            "workflow_lifecycle_command_immutable()",
        ):
            assert (
                connection.scalar(
                    text("SELECT has_function_privilege('conceptflowai_app',:function,'EXECUTE')"),
                    {"function": function},
                )
                is False
            )


@pytest.mark.parametrize(
    "inherited", [False, True], ids=["helper-granted-to-app", "helper-inherits-app"]
)
def test_archive_upgrade_refuses_helper_role_membership_both_directions(inherited: bool) -> None:
    with disposable_identity_database() as database:
        config = migration_config()
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0016_generated_artifact_trigger")
        granted, recipient = (
            ("conceptflowai_app", HELPER) if inherited else (HELPER, "conceptflowai_app")
        )
        try:
            with database.admin_engine.begin() as connection:
                connection.execute(text(f"GRANT {granted} TO {recipient}"))
            with pytest.raises(DBAPIError), database.admin_engine.begin() as connection:
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
        finally:
            with database.admin_engine.begin() as connection:
                connection.execute(text(f"REVOKE {granted} FROM {recipient}"))
        with database.admin_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
