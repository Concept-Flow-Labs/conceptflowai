"""User intent cannot select credentials, broaden policy or bypass disabled imports."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.connections.repository import ConnectionInputError, ConnectionNotFoundError
from conceptflowai.connections.service import (
    ConnectionActivation,
    ConnectionRequest,
    ConnectionServiceError,
    ConnectionsService,
    ImportRequest,
    policy_pin,
)
from tests.unit.test_connection_broker import harness
from tests.unit.test_scheduling_service import settings


def service(*, enabled: bool = True) -> tuple[ConnectionsService, Mock]:
    broker, _, _, _ = harness()
    configuration = settings(enabled=enabled).model_copy(
        update={"connections_enabled": enabled, "connection_providers": (broker.policy,)}
    )
    repository = Mock()
    return ConnectionsService(configuration, repository), repository


def request(**updates: object) -> ConnectionRequest:
    return ConnectionRequest.model_validate(
        {
            "name": "Reports",
            "policy_id": "fixture",
            "collection_id": str(uuid4()),
            "collection_policy_version": 1,
            "collection_policy_hash": "a" * 64,
            **updates,
        }
    )


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "https://private.invalid"},
        {"credential": "private-fixture-secret"},
        {"grant_days": True},
        {"grant_days": 91},
        {"start_mode": "automatic"},
        {"collection_policy_version": "1"},
        {"collection_policy_hash": "bad"},
        {"replaces_connection_id": "bad"},
    ],
)
def test_unreviewed_or_weakly_typed_input_is_rejected(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        request(**change)


def test_disabled_create_does_no_database_or_source_work() -> None:
    app, repository = service(enabled=False)
    with pytest.raises(ConnectionServiceError, match="CONNECTIONS_DISABLED"):
        app.create(uuid4(), uuid4(), request(), "fixture")
    assert repository.mock_calls == []


def test_policy_selection_is_scoped_to_exact_actor_and_workspace() -> None:
    app, repository = service()
    policy = app.settings.connection_providers[0]
    for actor, workspace in [(uuid4(), policy.workspace_id), (policy.owner_user_id, uuid4())]:
        with pytest.raises(ConnectionNotFoundError):
            app.create(actor, workspace, request(), "fixture")
    assert repository.mock_calls == []
    assert app.policies(policy.owner_user_id, policy.workspace_id) == (policy,)
    assert app.policies(uuid4(), policy.workspace_id) == ()
    repository.list.assert_called()


def test_create_defaults_to_new_only_and_uses_server_policy_pin() -> None:
    app, repository = service()
    policy = app.settings.connection_providers[0]
    payload = request()
    app.create(policy.owner_user_id, policy.workspace_id, payload, "fixture")
    spec = repository.create.call_args.args[2]
    assert spec.start_mode == "new_only" and spec.policy == policy_pin(policy)
    assert "private-fixture-secret" not in repr(spec)
    assert spec.collection_policy_hash == payload.collection_policy_hash
    with pytest.raises(ConnectionInputError):
        app.create(policy.owner_user_id, policy.workspace_id, request(grant_days=31), "other")


def test_activation_and_import_recheck_current_operator_credential_version() -> None:
    app, repository = service()
    policy = app.settings.connection_providers[0]
    row = SimpleNamespace(
        id=uuid4(),
        workspace_id=policy.workspace_id,
        policy_id=policy.id,
        policy_hash=policy.binding_hash(),
        credential_version=policy.credential_version,
    )
    repository.get.return_value = row
    app.activate(policy.owner_user_id, row.id, 1, ConnectionActivation(scope_hash="a" * 64))
    assert repository.activate.call_args.args[-1] == policy_pin(policy)
    app.import_files(policy.owner_user_id, row.id, 2, ImportRequest(), "fixture")
    repository.queue_import.assert_called_once()
    repository.get.return_value = SimpleNamespace(**{**vars(row), "credential_version": 2})
    with pytest.raises(ConnectionServiceError, match="CONNECTION_POLICY_CHANGED"):
        app.import_files(policy.owner_user_id, row.id, 2, ImportRequest(), "second")
    repository.queue_import.assert_called_once()
    changed = replace(policy_pin(policy), credential_version=2)
    assert changed.policy_hash == policy_pin(policy).policy_hash
