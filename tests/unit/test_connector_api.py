"""Session/CSRF, owned policies, exact approvals and safe OAuth callbacks."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from conceptflowai.api.connectors import (
    ConnectorConnectionView,
    ConnectorEffectView,
    connector_router,
)
from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.auth.store import token_digest
from conceptflowai.connectors.catalog import get_operation
from conceptflowai.connectors.configuration import ConnectorPolicy
from tests.unit.test_scheduling_api import ORIGIN, TOKEN, Reader, headers
from tests.unit.test_scheduling_service import settings

MODULE = "conceptflowai.api.connectors."


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Any:
    configuration = settings().model_copy(
        update={
            "app_public_origin": ORIGIN,
            "connectors_enabled": getattr(request, "param", True),
            "connector_socket_path": "/fixture/broker.sock",
            "connector_broker_digest": "1" * 64,
        }
    )
    repository, broker, tenancy = Mock(), Mock(), Mock()
    tenancy.get_workspace.return_value = SimpleNamespace(role="builder")
    monkeypatch.setattr(MODULE + "ConnectorRepository", Mock(return_value=repository))
    monkeypatch.setattr(MODULE + "ConnectorClient", Mock(return_value=broker))
    monkeypatch.setattr(MODULE + "TenancyRepository", Mock(return_value=tenancy))
    workspace, connection = uuid4(), uuid4()
    now = datetime.now(UTC)
    record: dict[str, Any] = {key: None for key in ConnectorConnectionView.model_fields}
    record.update(
        id=connection,
        workspace_id=workspace,
        owner_user_id=uuid4(),
        name="Account",
        provider="http",
        policy_id="test",
        policy_hash="1" * 64,
        permissions={},
        scope_hash="2" * 64,
        credential_source="operator",
        credential_version=1,
        state="DRAFT",
        state_version=1,
        revocation_generation=1,
        daily_request_limit=10,
        max_requests=1,
        grant_max_days=30,
        expires_at=now + timedelta(days=1),
        created_at=now,
        updated_at=now,
    )
    row = SimpleNamespace(**record)
    repository.list_connections.return_value = [row]
    repository.get_connection.return_value = row
    repository.create_connection.return_value = row
    repository.transition_connection.return_value = row
    repository.list_effects.return_value = []
    policy = ConnectorPolicy(
        id="test",
        label="Fixture",
        provider="http",
        workspace_id=workspace,
        owner_user_id=record["owner_user_id"],
        base_url="https://example.com",
        allowed_operations=("http.get_json",),
        auth_mode="none",
        token_kind="none",
    )
    broker.policies.return_value = [
        policy.model_dump(mode="json") | {"policy_hash": policy.binding_hash()}
    ]
    broker.connection_status.return_value = {"authenticated": True}
    broker.oauth_start.return_value = {
        "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?state=public",
        "expires_at": now + timedelta(minutes=10),
    }
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    app.include_router(
        connector_router(
            configuration, cast(Engine, Mock()), SessionSecurity(configuration, Reader())
        )
    )
    with TestClient(app, base_url=ORIGIN) as client:
        yield SimpleNamespace(
            client=client,
            configuration=configuration,
            repository=repository,
            broker=broker,
            tenancy=tenancy,
            workspace=workspace,
            connection=connection,
            row=row,
            path=f"/api/v1/workspaces/{workspace}",
        )


@pytest.mark.parametrize(
    "suffix",
    [
        "/connector-catalog",
        "/workspaces/{id}/connector-policies",
        "/workspaces/{id}/connector-connections",
        "/workspaces/{id}/connector-effects",
    ],
)
def test_private_catalog_and_accounts_require_session(endpoint: Any, suffix: str) -> None:
    response = endpoint.client.get("/api/v1" + suffix.replace("{id}", str(endpoint.workspace)))
    assert response.status_code == 401
    endpoint.repository.list_connections.assert_not_called()
    endpoint.broker.policies.assert_not_called()


@pytest.mark.parametrize(
    "suffix",
    [
        "/connector-connections",
        "/connector-connections/{id}/activate",
        "/connector-connections/{id}/oauth/start",
        "/connector-effects/{id}/approve",
    ],
)
def test_mutations_require_csrf_before_private_work(endpoint: Any, suffix: str) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.post(
        endpoint.path + suffix.replace("{id}", str(endpoint.connection)), json={}
    )
    assert response.status_code == 403
    assert endpoint.repository.mock_calls == [] and endpoint.broker.mock_calls == []


def test_catalog_documents_versioned_capabilities_without_secrets(endpoint: Any) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.get("/api/v1/connector-catalog")
    assert response.status_code == 200
    assert len(response.json()["operations"]) == 96 and len(response.json()["providers"]) == 20
    assert get_operation("http.get_json").implementation_state == "implemented"


def test_grants_remain_listable_while_broker_unavailable(endpoint: Any) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    endpoint.broker.policies.side_effect = AssertionError("no broker needed")
    response = endpoint.client.get(endpoint.path + "/connector-connections")
    assert response.status_code == 200 and response.json()["connections"][0]["state"] == "DRAFT"


def test_create_uses_only_broker_policies_and_idempotency(endpoint: Any) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.post(
        endpoint.path + "/connector-connections",
        json={"name": "Account", "policy_id": "test"},
        headers=headers(**{"Idempotency-Key": "create-fixture"}),
    )
    assert response.status_code == 201 and response.headers["etag"] == '"1"'
    assert endpoint.repository.create_connection.call_args.args[-1] == "create-fixture"
    endpoint.broker.policies.assert_called_once()


@pytest.mark.parametrize("action", ["activate", "pause", "revoke"])
def test_grant_commands_require_matching_version(endpoint: Any, action: str) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.post(
        endpoint.path + f"/connector-connections/{endpoint.connection}/{action}",
        json={"expected_version": 1, "scope_hash": "2" * 64},
        headers=headers(**{"Idempotency-Key": "cmd-fixture", "If-Match": '"2"'}),
    )
    assert response.status_code == 428
    endpoint.repository.transition_connection.assert_not_called()


@pytest.mark.parametrize("action", ["pause", "revoke"])
def test_stop_commands_work_without_broker(endpoint: Any, action: str) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.post(
        endpoint.path + f"/connector-connections/{endpoint.connection}/{action}",
        json={"expected_version": 1, "scope_hash": "2" * 64},
        headers=headers(**{"Idempotency-Key": "stop-fixture", "If-Match": '"1"'}),
    )
    assert response.status_code == 200
    endpoint.broker.connection_status.assert_not_called()


def test_activation_checks_broker_credential_readiness(endpoint: Any) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.post(
        endpoint.path + f"/connector-connections/{endpoint.connection}/activate",
        json={"expected_version": 1, "scope_hash": "2" * 64},
        headers=headers(**{"Idempotency-Key": "activate-fixture", "If-Match": '"1"'}),
    )
    assert response.status_code == 200
    assert endpoint.broker.connection_status.call_args.args[-1] == token_digest(TOKEN)


def test_oauth_callback_binds_session_and_removes_code_from_navigation(endpoint: Any) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.get(
        "/api/v1/connectors/oauth/callback",
        params={"state": "s" * 43, "code": "private-code"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/app/connectors?oauth=connected"
    assert (
        response.headers["referrer-policy"] == "no-referrer"
        and response.headers["cache-control"] == "no-store"
    )
    assert endpoint.broker.oauth_finish_callback.call_args.args[-1] == token_digest(TOKEN)


def test_effect_view_omits_dispatch_and_lease_secrets() -> None:
    assert not {"dispatch_token", "attempt_id", "lease_token"} & set(
        ConnectorEffectView.model_fields
    )


def test_activation_rejects_missing_credentials(endpoint: Any) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    endpoint.broker.connection_status.return_value = {"authenticated": False}
    response = endpoint.client.post(
        endpoint.path + f"/connector-connections/{endpoint.connection}/activate",
        json={"expected_version": 1, "scope_hash": "2" * 64},
        headers=headers(**{"Idempotency-Key": "missing-fixture", "If-Match": '"1"'}),
    )
    assert response.status_code == 409
    endpoint.repository.transition_connection.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [
        {"state": "private-state", "code": "private-code"},
        {"state": "s" * 43, "code": "private-code" * 1000},
        {"state": "s" * 43, "error": "private-provider-error"},
    ],
)
def test_invalid_callback_never_echoes_query_credentials(
    endpoint: Any, params: dict[str, str]
) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    response = endpoint.client.get("/api/v1/connectors/oauth/callback", params=params)
    assert response.status_code == 422 and "private-" not in response.text
    endpoint.broker.oauth_finish_callback.assert_not_called()


@pytest.mark.parametrize("endpoint", [False], indirect=True)
@pytest.mark.parametrize("action", ["approve", "deny"])
def test_disabled_profile_blocks_new_approvals_but_allows_denial(
    endpoint: Any, action: str
) -> None:
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    endpoint.repository.decide_effect.side_effect = APIError(409, "FIXTURE_DECISION", "Fixture")
    response = endpoint.client.post(
        endpoint.path + f"/connector-effects/{uuid4()}/{action}",
        json={"expected_version": 1, "request_hash": "2" * 64},
        headers=headers(**{"Idempotency-Key": "decision-fixture", "If-Match": '"1"'}),
    )
    assert response.status_code == (503 if action == "approve" else 409)
    if action == "approve":
        endpoint.repository.decide_effect.assert_not_called()
    else:
        assert endpoint.repository.decide_effect.call_args.kwargs["approve"] is False
