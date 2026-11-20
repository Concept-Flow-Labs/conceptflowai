"""Exact official OAuth wire contracts, encrypted state and serialized rotation."""

from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError, RequestPlan, Response
from conceptflowai.connectors.oauth import OAuthClientConfiguration, OAuthService
from conceptflowai.connectors.vault import CredentialScope
from tests.unit.test_connector_vault import NOW, SESSION, MemoryStore, vault_fixture

TENANT = "12345678-1234-1234-1234-123456789012"
CALLBACK = "http://localhost:8000/api/v1/connectors/oauth/callback"


class TokenTransport:
    def __init__(self, store: MemoryStore, responses: list[Any]) -> None:
        self.store, self.responses = store, responses
        self.calls: list[dict[str, Any]] = []

    def execute(self, plan: RequestPlan, policy: ConnectorPolicy, **kwargs: Any) -> Response:
        assert self.store.lock_depth == 1
        self.calls.append({"plan": plan, "policy": policy, **kwargs})
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return Response(value)


def setup(
    provider: str, responses: list[Any], **changes: Any
) -> tuple[CredentialScope, MemoryStore, OAuthService, TokenTransport, ConnectorPolicy]:
    scope, store, vault = vault_fixture()
    scope = CredentialScope(scope.connection_id, scope.workspace_id, scope.owner_user_id, provider)
    store.scope = scope
    client = OAuthClientConfiguration(
        provider=provider,
        client_id="synthetic-client",
        client_secret=SecretStr("synthetic-client-secret"),
        redirect_uri=CALLBACK,
        tenant_id=TENANT if provider in {"onedrive", "sharepoint", "teams"} else None,
        salesforce_domain="https://synthetic.my.salesforce.com"
        if provider == "salesforce"
        else None,
        **changes,
    )
    token_kind = "bot" if provider == "slack" else "delegated"
    policy = ConnectorPolicy(
        id="synthetic",
        label="Synthetic",
        provider=provider,
        workspace_id=scope.workspace_id,
        owner_user_id=scope.owner_user_id,
        base_url="https://synthetic.my.salesforce.com"
        if provider == "salesforce"
        else "https://api.example.com",
        allowed_operations=(provider + ".synthetic",),
        auth_mode="oauth2",
        token_kind=token_kind,
        scopes=("read",) if provider != "notion" else ("read_content",),
    )
    transport = TokenTransport(store, responses)
    return (
        scope,
        store,
        OAuthService(vault, store, transport, (client,), clock=lambda: NOW),
        transport,
        policy,
    )


def authorize(scope: CredentialScope, oauth: OAuthService, policy: ConnectorPolicy) -> str:
    url = oauth.start(scope, policy, SESSION)["authorization_url"]
    assert isinstance(url, str)
    return parse_qs(urlsplit(url).query)["state"][0]


@pytest.mark.parametrize(
    "provider,auth_host,token_host,token_path,pkce",
    [
        ("google_drive", "accounts.google.com", "oauth2.googleapis.com", "/token", False),
        ("google_sheets", "accounts.google.com", "oauth2.googleapis.com", "/token", False),
        (
            "onedrive",
            "login.microsoftonline.com",
            "login.microsoftonline.com",
            f"/{TENANT}/oauth2/v2.0/token",
            True,
        ),
        (
            "sharepoint",
            "login.microsoftonline.com",
            "login.microsoftonline.com",
            f"/{TENANT}/oauth2/v2.0/token",
            True,
        ),
        (
            "teams",
            "login.microsoftonline.com",
            "login.microsoftonline.com",
            f"/{TENANT}/oauth2/v2.0/token",
            True,
        ),
        ("slack", "slack.com", "slack.com", "/api/oauth.v2.access", False),
        ("notion", "api.notion.com", "api.notion.com", "/v1/oauth/token", False),
        (
            "salesforce",
            "synthetic.my.salesforce.com",
            "synthetic.my.salesforce.com",
            "/services/oauth2/token",
            True,
        ),
        ("hubspot", "app.hubspot.com", "api.hubspot.com", "/oauth/2026-09/token", False),
    ],
)
def test_registered_authorize_and_exact_token_wire(
    provider: str, auth_host: str, token_host: str, token_path: str, pkce: bool
) -> None:
    response: dict[str, Any] = {
        "access_token": "synthetic-access",
        "refresh_token": "synthetic-refresh",
        "expires_in": 3600,
        "scope": "read",
        "token_type": "bot" if provider == "slack" else "Bearer",
    }
    scope, store, oauth, transport, policy = setup(provider, [response])
    started = oauth.start(scope, policy, SESSION)
    url = urlsplit(started["authorization_url"])
    query = parse_qs(url.query)
    assert url.hostname == auth_host
    assert query["redirect_uri"] == [CALLBACK]
    assert ("code_challenge" in query) is pkce
    assert "client_secret" not in query
    assert "synthetic-client-secret" not in str(started)
    assert started["expires_at"] == (NOW + timedelta(minutes=10)).isoformat()
    result = oauth.finish(scope, policy, SESSION, query["state"][0], "synthetic-code")
    call = transport.calls[0]
    assert urlsplit(call["policy"].base_url).hostname == token_host
    plan = call["plan"]
    assert plan.path == token_path and plan.method == "POST" and not plan.query
    if provider == "notion":
        assert plan.json_body == {
            "grant_type": "authorization_code",
            "code": "synthetic-code",
            "redirect_uri": CALLBACK,
        }
        assert call["auth_headers"]["Authorization"].startswith("Basic ")
    else:
        body = parse_qs(plan.body_bytes.decode())
        assert body["code"] == ["synthetic-code"]
        assert body["client_secret"] == ["synthetic-client-secret"]
        assert ("code_verifier" in body) is pkce
    assert result == {
        "connection_id": str(scope.connection_id),
        "provider": provider,
        "authenticated": True,
        "credential_version": 1,
    }
    assert oauth.credential(scope, policy).get_secret_value() == "synthetic-access"
    assert len(transport.calls) == 1
    assert not store.states


def test_callback_replay_wrong_session_and_configuration_change_fail_closed() -> None:
    scope, _, oauth, transport, policy = setup("google_drive", [{"access_token": "private"}])
    state = authorize(scope, oauth, policy)
    with pytest.raises(ConnectorError):
        oauth.finish(scope, policy, "b" * 64, state, "code")
    with pytest.raises(ConnectorError):
        oauth.finish(
            scope, policy.model_copy(update={"scopes": ("write",)}), SESSION, state, "code"
        )
    with pytest.raises(ConnectorError):
        oauth.finish(scope, policy, SESSION, state, "code")
    assert not transport.calls


def test_refresh_is_serialized_rotates_both_tokens_and_cas_version() -> None:
    scope, store, oauth, transport, policy = setup(
        "hubspot",
        [
            {
                "access_token": "first",
                "refresh_token": "refresh-first",
                "expires_in": 60,
                "scopes": ["read"],
            },
            {
                "access_token": "second",
                "refresh_token": "refresh-second",
                "expires_in": 3600,
                "scopes": ["read"],
            },
        ],
    )
    oauth.finish(scope, policy, SESSION, authorize(scope, oauth, policy), "code")
    assert oauth.credential(scope, policy).get_secret_value() == "second"
    payload = parse_qs(transport.calls[1]["plan"].body_bytes.decode())
    assert payload["refresh_token"] == ["refresh-first"]
    saved = oauth.vault.load(scope)
    assert saved and saved.version == 2 and saved.value["refresh_token"] == "refresh-second"
    assert store.events == ["lock", "save", "unlock", "lock", "save", "unlock"]


def test_refresh_uncertainty_invalidates_old_rotating_credentials_without_retry() -> None:
    scope, store, oauth, transport, policy = setup(
        "hubspot",
        [
            {"access_token": "first", "refresh_token": "refresh", "expires_in": 60},
            ConnectorError("CONNECTOR_TIMEOUT"),
        ],
    )
    oauth.finish(scope, policy, SESSION, authorize(scope, oauth, policy), "code")
    with pytest.raises(ConnectorError) as error:
        oauth.credential(scope, policy)
    assert error.value.code == "CONNECTOR_RECONNECT_REQUIRED"
    assert not store.credentials and len(transport.calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        {"error": "private-provider-text"},
        {"ok": False},
        {"access_token": "x\nsecret"},
        {"access_token": "x", "token_type": "MAC"},
        {"access_token": "x", "expires_in": True},
        {"access_token": "x", "scope": "different"},
    ],
)
def test_bad_token_responses_do_not_create_usable_credentials(response: Any) -> None:
    scope, store, oauth, _, policy = setup("google_drive", [response])
    with pytest.raises(ConnectorError) as error:
        oauth.finish(scope, policy, SESSION, authorize(scope, oauth, policy), "code")
    assert "private-provider-text" not in str(error.value)
    assert not store.credentials


@pytest.mark.parametrize(
    "changes",
    [
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": "http://public.example/api/v1/connectors/oauth/callback"},
        {"redirect_uri": CALLBACK + "?return=evil"},
        {"provider": "http"},
        {"pkce": True},
    ],
)
def test_unregistered_callback_or_unsupported_profile_rejected(changes: dict[str, Any]) -> None:
    values: dict[str, Any] = {
        "provider": "google_drive",
        "client_id": "id",
        "client_secret": SecretStr("secret"),
        "redirect_uri": CALLBACK,
        **changes,
    }
    with pytest.raises(ValidationError):
        OAuthClientConfiguration(**values)


def test_slack_pkce_user_flow_no_client_secret_and_bot_localhost_rejected() -> None:
    scope, _, oauth, transport, policy = setup(
        "slack",
        [
            {
                "ok": True,
                "authed_user": {
                    "access_token": "user-token",
                    "refresh_token": "refresh",
                    "token_type": "user",
                    "scope": "read",
                },
            }
        ],
        pkce=True,
    )
    with pytest.raises(ConnectorError) as error:
        oauth.start(scope, policy, SESSION)
    assert error.value.code == "CONNECTOR_SLACK_DESKTOP_BOT_UNSUPPORTED"
    policy = policy.model_copy(update={"token_kind": "user"})
    started = oauth.start(scope, policy, SESSION)
    query = parse_qs(urlsplit(started["authorization_url"]).query)
    assert query["user_scope"] == ["read"] and "scope" not in query
    oauth.finish(scope, policy, SESSION, query["state"][0], "code")
    body = parse_qs(transport.calls[0]["plan"].body_bytes.decode())
    assert "client_secret" not in body and "code_verifier" in body


def test_notion_capabilities_are_not_oauth_query_scopes() -> None:
    scope, _, oauth, _, policy = setup("notion", [])
    query = parse_qs(urlsplit(oauth.start(scope, policy, SESSION)["authorization_url"]).query)
    assert query["owner"] == ["user"] and "scope" not in query


def test_activation_status_checks_binding_and_refreshability_without_network() -> None:
    scope, _, oauth, transport, policy = setup(
        "google_drive",
        [
            {"access_token": "access", "expires_in": 60},
        ],
    )
    assert oauth.authenticated(scope, policy) is False
    oauth.finish(scope, policy, SESSION, authorize(scope, oauth, policy), "code")
    assert oauth.authenticated(scope, policy) is False
    assert len(transport.calls) == 1
    assert oauth.authenticated(scope, policy.model_copy(update={"scopes": ("other",)})) is False


def test_rotatable_credential_is_ready_until_registered_client_changes() -> None:
    scope, _, oauth, transport, policy = setup(
        "google_drive",
        [
            {"access_token": "access", "refresh_token": "refresh", "expires_in": 60},
        ],
    )
    oauth.finish(scope, policy, SESSION, authorize(scope, oauth, policy), "code")
    assert oauth.authenticated(scope, policy) is True
    oauth.clients[policy.provider] = oauth.clients[policy.provider].model_copy(
        update={"client_secret": SecretStr("rotated-client-secret")}
    )
    assert oauth.authenticated(scope, policy) is False
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "instance", ["https://attacker.example", {"url": "https://attacker.example"}]
)
def test_salesforce_token_response_cannot_retarget_the_registered_account(instance: Any) -> None:
    scope, store, oauth, _, policy = setup(
        "salesforce", [{"access_token": "private", "instance_url": instance}]
    )
    with pytest.raises(ConnectorError) as error:
        oauth.finish(scope, policy, SESSION, authorize(scope, oauth, policy), "code")
    assert error.value.code == "CONNECTOR_ORIGIN_FORBIDDEN"
    assert not store.credentials
