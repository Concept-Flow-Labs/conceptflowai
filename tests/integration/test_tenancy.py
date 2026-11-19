from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from conceptflowai.db import create_database_engine, transaction, verify_runtime_role
from conceptflowai.tenancy.models import AuthSession, Membership, User, Workspace
from conceptflowai.tenancy.repository import TenancyRepository

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class TenantPair:
    first_user: UUID
    first_workspace: UUID
    second_user: UUID
    second_workspace: UUID


def provision_personal(engine: Engine, user_id: UUID, workspace_id: UUID, subject: str) -> None:
    with transaction(engine, user_id=user_id, workspace_id=workspace_id) as session:
        session.add(User(id=user_id, oidc_issuer="https://issuer.test", oidc_subject=subject))
        session.flush()
        session.execute(
            insert(Workspace)
            .inline()
            .values(id=workspace_id, owner_user_id=user_id, name="Personal workspace")
        )
        session.add(Membership(workspace_id=workspace_id, user_id=user_id, role="owner"))


@pytest.fixture
def tenant_pair(runtime_engine: Engine) -> TenantPair:
    first_user, second_user, first_workspace, second_workspace = [uuid4() for _ in range(4)]
    provision_personal(runtime_engine, first_user, first_workspace, str(first_user))
    provision_personal(runtime_engine, second_user, second_workspace, str(second_user))
    return TenantPair(first_user, first_workspace, second_user, second_workspace)


def test_runtime_role_cannot_bypass_or_own_tables(
    runtime_engine: Engine, admin_engine: Engine
) -> None:
    verify_runtime_role(runtime_engine)
    with pytest.raises(RuntimeError, match="unprivileged"):
        verify_runtime_role(admin_engine)
    with runtime_engine.connect() as connection:
        assert connection.scalar(text("SELECT current_user")) == "conceptflowai_app"
        assert not connection.scalar(
            text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")
        )


def test_privileged_login_cannot_disguise_itself_with_set_role(admin_engine: Engine) -> None:
    disguised_url = admin_engine.url.update_query_dict(
        {"options": "-c role=conceptflowai_app"}
    ).render_as_string(hide_password=False)
    disguised = create_database_engine(disguised_url)
    try:
        with pytest.raises(RuntimeError, match="unprivileged"):
            verify_runtime_role(disguised)
    finally:
        disguised.dispose()


def test_repositories_require_membership(runtime_engine: Engine, tenant_pair: TenantPair) -> None:
    repository = TenancyRepository(runtime_engine)
    first = repository.list_workspaces(tenant_pair.first_user)
    second = repository.list_workspaces(tenant_pair.second_user)
    assert [(workspace.id, workspace.role) for workspace in first] == [
        (tenant_pair.first_workspace, "owner")
    ]
    assert [workspace.id for workspace in second] == [tenant_pair.second_workspace]
    assert repository.get_workspace(tenant_pair.first_user, tenant_pair.second_workspace) is None
    assert repository.get_workspace(tenant_pair.first_user, uuid4()) is None


def test_rls_blocks_spoofed_workspace_context(
    runtime_engine: Engine, tenant_pair: TenantPair
) -> None:
    with transaction(
        runtime_engine, user_id=tenant_pair.first_user, workspace_id=tenant_pair.second_workspace
    ) as session:
        assert list(session.scalars(select(Workspace))) == []
        assert list(session.scalars(select(Membership))) == []


def test_no_context_fails_closed(runtime_engine: Engine, tenant_pair: TenantPair) -> None:
    with transaction(runtime_engine) as session:
        assert list(session.scalars(select(Workspace))) == []
        assert list(session.scalars(select(Membership))) == []


def test_pooled_connections_do_not_retain_context(
    runtime_database_url: str, tenant_pair: TenantPair
) -> None:
    # One physical connection makes context reuse deterministic.
    engine = create_database_engine(runtime_database_url)
    try:
        with transaction(engine, user_id=tenant_pair.first_user) as session:
            assert list(session.scalars(select(Workspace.id))) == [tenant_pair.first_workspace]
        with transaction(engine, user_id=tenant_pair.second_user) as session:
            assert list(session.scalars(select(Workspace.id))) == [tenant_pair.second_workspace]
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT current_setting('app.user_id', true)")) in {
                None,
                "",
            }
            assert list(connection.scalars(select(Workspace.id))) == []
        with transaction(engine) as session:
            assert list(session.scalars(select(Workspace.id))) == []
    finally:
        engine.dispose()


def test_rollback_discards_context(runtime_engine: Engine, tenant_pair: TenantPair) -> None:
    with (
        pytest.raises(ValueError, match="deliberate"),
        transaction(runtime_engine, user_id=tenant_pair.first_user) as session,
    ):
        assert session.scalar(select(Workspace.id)) == tenant_pair.first_workspace
        raise ValueError("deliberate rollback")
    with transaction(runtime_engine) as session:
        assert session.scalar(select(Workspace.id)) is None


def test_cannot_attach_own_membership_to_another_workspace(
    runtime_engine: Engine, tenant_pair: TenantPair
) -> None:
    with (
        pytest.raises(IntegrityError),
        transaction(
            runtime_engine,
            user_id=tenant_pair.first_user,
            workspace_id=tenant_pair.second_workspace,
        ) as session,
    ):
        session.add(
            Membership(
                workspace_id=tenant_pair.second_workspace,
                user_id=tenant_pair.first_user,
                role="owner",
            )
        )


def test_cannot_provision_workspace_for_someone_else(
    runtime_engine: Engine, tenant_pair: TenantPair
) -> None:
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, user_id=tenant_pair.first_user) as session,
    ):
        session.execute(
            insert(Workspace)
            .inline()
            .values(id=uuid4(), owner_user_id=tenant_pair.second_user, name="Wrong owner")
        )


def test_runtime_cannot_change_membership_roles(
    runtime_engine: Engine, tenant_pair: TenantPair
) -> None:
    with (
        pytest.raises(DBAPIError),
        transaction(runtime_engine, user_id=tenant_pair.first_user) as session,
    ):
        session.execute(update(Membership).values(role="admin"))


def test_database_owner_reference_rejects_cross_workspace_member(
    admin_engine: Engine, tenant_pair: TenantPair
) -> None:
    other_member = uuid4()
    with transaction(admin_engine) as session:
        session.add(
            User(id=other_member, oidc_issuer="https://issuer.test", oidc_subject=str(other_member))
        )
        session.flush()
        session.add(
            Membership(
                workspace_id=tenant_pair.second_workspace, user_id=other_member, role="viewer"
            )
        )
    # Lifecycle immutability rejects reassignment before the deferred owner FK.
    with pytest.raises(DBAPIError) as lifecycle_error, transaction(admin_engine) as session:
        session.execute(
            update(Workspace)
            .where(Workspace.id == tenant_pair.first_workspace)
            .values(owner_user_id=other_member)
        )
    assert getattr(lifecycle_error.value.orig, "sqlstate", None) == "42501"
    # Exercise the FK independently with a new invalid fixture, keeping both
    # lifecycle enforcement and the named cross-workspace owner defense intact.
    with pytest.raises(IntegrityError) as error, transaction(admin_engine) as session:
        session.execute(
            insert(Workspace)
            .inline()
            .values(id=uuid4(), owner_user_id=other_member, name="Invalid isolated owner fixture")
        )
    assert getattr(error.value.orig, "sqlstate", None) == "23503"
    assert getattr(getattr(error.value.orig, "diag", None), "constraint_name", None) == (
        "fk_workspaces_owner_membership"
    )
    with transaction(admin_engine) as session:
        assert (
            session.scalar(
                select(Workspace.owner_user_id).where(Workspace.id == tenant_pair.first_workspace)
            )
            == tenant_pair.first_user
        )


def test_inactive_identity_loses_workspace_access(
    runtime_engine: Engine, admin_engine: Engine, tenant_pair: TenantPair
) -> None:
    with transaction(admin_engine) as session:
        session.execute(update(User).where(User.id == tenant_pair.first_user).values(active=False))
    assert TenancyRepository(runtime_engine).list_workspaces(tenant_pair.first_user) == []
    with transaction(runtime_engine, user_id=tenant_pair.first_user) as session:
        assert list(session.scalars(select(Workspace))) == []


def test_identity_is_issuer_and_subject_not_email(runtime_engine: Engine) -> None:
    subject = str(uuid4())
    with transaction(runtime_engine) as session:
        first = User(
            oidc_issuer="https://issuer-a.test", oidc_subject=subject, email="same@test.test"
        )
        second = User(
            oidc_issuer="https://issuer-b.test", oidc_subject=subject, email="same@test.test"
        )
        session.add_all([first, second])
        session.flush()
        assert first.id != second.id
    with pytest.raises(IntegrityError), transaction(runtime_engine) as session:
        session.add(User(oidc_issuer="https://issuer-a.test", oidc_subject=subject))


def test_role_values_are_constrained(admin_engine: Engine, tenant_pair: TenantPair) -> None:
    with pytest.raises(IntegrityError), transaction(admin_engine) as session:
        session.execute(update(Membership).values(role="superadmin"))


def test_membership_revocation_removes_access(
    runtime_engine: Engine, admin_engine: Engine, tenant_pair: TenantPair
) -> None:
    viewer = uuid4()
    with transaction(admin_engine) as session:
        session.add(User(id=viewer, oidc_issuer="https://issuer.test", oidc_subject=str(viewer)))
        session.flush()
        session.add(
            Membership(workspace_id=tenant_pair.first_workspace, user_id=viewer, role="viewer")
        )
    repository = TenancyRepository(runtime_engine)
    workspace = repository.get_workspace(viewer, tenant_pair.first_workspace)
    assert workspace is not None and workspace.role == "viewer"
    with transaction(admin_engine) as session:
        session.execute(delete(Membership).where(Membership.user_id == viewer))
    assert repository.get_workspace(viewer, tenant_pair.first_workspace) is None
    with transaction(runtime_engine, user_id=viewer) as session:
        assert list(session.scalars(select(Workspace))) == []


def test_runtime_cannot_disable_rls(runtime_engine: Engine) -> None:
    with pytest.raises(DBAPIError), runtime_engine.begin() as connection:
        connection.execute(text("ALTER TABLE workspaces DISABLE ROW LEVEL SECURITY"))


def test_missing_context_cannot_insert_workspace(
    runtime_engine: Engine, tenant_pair: TenantPair
) -> None:
    with pytest.raises(DBAPIError), transaction(runtime_engine) as session:
        session.execute(
            insert(Workspace)
            .inline()
            .values(id=uuid4(), owner_user_id=tenant_pair.first_user, name="No verified context")
        )


def test_account_reactivation_does_not_restore_old_session(
    runtime_engine: Engine, admin_engine: Engine
) -> None:
    user_id = uuid4()
    token_hash = uuid4().hex + uuid4().hex
    with transaction(runtime_engine) as session:
        session.add(User(id=user_id, oidc_issuer="https://issuer.test", oidc_subject=str(user_id)))
        session.flush()
        session.add(
            AuthSession(
                token_hash=token_hash,
                user_id=user_id,
                csrf_token="test-csrf-token",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    with transaction(admin_engine) as session:
        session.execute(update(User).where(User.id == user_id).values(active=False))
    with transaction(admin_engine) as session:
        session.execute(update(User).where(User.id == user_id).values(active=True))
    with transaction(runtime_engine) as session:
        assert session.get(AuthSession, token_hash) is None
