"""Registered provider OAuth code flows; tokens stay inside the connector broker.

Official profiles verified 2026-11-20. These are authorization-code clients,
not arbitrary token URLs or an identity/login implementation. OAuth consent
does not replace the application's exact resource and write approvals.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast
from urllib.parse import urlencode, urlsplit

from authlib.oauth2.rfc6749.parameters import prepare_grant_uri
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError, RequestPlan, Response
from conceptflowai.connectors.vault import CredentialScope, CredentialVault
from conceptflowai.sandbox.contract import encode_json
from conceptflowai.sandbox.errors import SandboxError
from conceptflowai.workflows.documents import canonical_hash

OAUTH_DOCS = {
    "google": "https://developers.google.com/identity/protocols/oauth2/web-server",
    "microsoft": "https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow",
    "slack": "https://docs.slack.dev/authentication/using-pkce/",
    "notion": "https://developers.notion.com/guides/authorization/overview",
    "salesforce": "https://developer.salesforce.com/docs/platform/data-loader-impl/guide/loader-eca-oauth-pkce.html",
    "hubspot": "https://developers.hubspot.com/docs/api-reference/latest/authentication/manage-oauth-tokens",
}
_FAMILIES = {
    "google_drive": "google",
    "google_sheets": "google",
    "onedrive": "microsoft",
    "sharepoint": "microsoft",
    "teams": "microsoft",
    "slack": "slack",
    "notion": "notion",
    "salesforce": "salesforce",
    "hubspot": "hubspot",
}


class OAuthClientConfiguration(BaseModel):
    """An operator-registered app. No field is accepted from an OAuth callback."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    provider: str
    client_id: str = Field(min_length=1, max_length=1024, repr=False)
    client_secret: SecretStr | None = Field(default=None, repr=False)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    tenant_id: str | None = None
    salesforce_domain: str | None = None
    pkce: bool | None = None

    @property
    def family(self) -> str:
        return _FAMILIES[self.provider]

    @property
    def use_pkce(self) -> bool:
        return self.pkce if self.pkce is not None else self.family in {"microsoft", "salesforce"}

    @model_validator(mode="after")
    def registered_configuration(self) -> OAuthClientConfiguration:
        if self.provider not in _FAMILIES or any(ord(c) < 33 for c in self.client_id):
            raise ValueError("Choose a supported registered OAuth application")
        uri = urlsplit(self.redirect_uri)
        if (
            not uri.hostname
            or uri.scheme not in {"http", "https"}
            or uri.scheme == "http"
            and uri.hostname not in {"localhost", "127.0.0.1", "::1"}
            or uri.username is not None
            or uri.password is not None
            or uri.query
            or uri.fragment
            or uri.path != "/api/v1/connectors/oauth/callback"
            or any(ord(c) < 33 or ord(c) == 127 for c in self.redirect_uri)
            or "\\" in self.redirect_uri
        ):
            raise ValueError("Register the exact application connector callback URL")
        if self.family == "microsoft" and (
            self.tenant_id is None
            or re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", self.tenant_id)
            is None
        ):
            raise ValueError("Configure an exact Microsoft Entra tenant UUID")
        if self.family == "salesforce":
            domain = urlsplit(self.salesforce_domain or "")
            if (
                domain.scheme != "https"
                or not domain.hostname
                or not domain.hostname.endswith(
                    (".my.salesforce.com", ".sandbox.my.salesforce.com")
                )
                or domain.netloc != domain.hostname
                or domain.path not in {"", "/"}
                or domain.query
                or domain.fragment
            ):
                raise ValueError("Configure the exact Salesforce My Domain HTTPS origin")
        if self.family in {"google", "notion", "hubspot"} and self.use_pkce:
            raise ValueError("This provider profile uses a confidential registered web client")
        if self.family in {"microsoft", "salesforce"} and not self.use_pkce:
            raise ValueError("This provider profile requires S256 PKCE")
        if self.client_secret is None and not (self.family == "slack" and self.use_pkce):
            raise ValueError("Configure the registered confidential client secret")
        return self

    def binding_hash(self) -> str:
        # A secret rotation invalidates an in-flight authorization, without ever
        # exposing the secret or its fingerprint in public readiness metadata.
        return canonical_hash(
            {
                "provider": self.provider,
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "tenant_id": self.tenant_id,
                "salesforce_domain": self.salesforce_domain,
                "pkce": self.use_pkce,
                "secret_hash": hashlib.sha256(
                    (self.client_secret.get_secret_value() if self.client_secret else "").encode()
                ).hexdigest(),
            }
        )

    def endpoints(self) -> tuple[str, str]:
        if self.family == "google":
            return (
                "https://accounts.google.com/o/oauth2/v2/auth",
                "https://oauth2.googleapis.com/token",
            )
        if self.family == "microsoft":
            base = f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/"
            return base + "authorize", base + "token"
        if self.family == "slack":
            return "https://slack.com/oauth/v2/authorize", "https://slack.com/api/oauth.v2.access"
        if self.family == "notion":
            return (
                "https://api.notion.com/v1/oauth/authorize",
                "https://api.notion.com/v1/oauth/token",
            )
        if self.family == "hubspot":
            return (
                "https://app.hubspot.com/oauth/authorize",
                "https://api.hubspot.com/oauth/2026-09/token",
            )
        base = (self.salesforce_domain or "").rstrip("/") + "/services/oauth2/"
        return base + "authorize", base + "token"


class OAuthAuthority(Protocol):
    def credential_lock(self, connection_id: Any) -> AbstractContextManager[None]: ...


class OAuthTransport(Protocol):
    def execute(
        self,
        plan: RequestPlan,
        policy: ConnectorPolicy,
        *,
        auth_headers: Mapping[str, str] | None = None,
        write: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> Response: ...


def _secret(value: Any, maximum: int = 16_384) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= maximum
        or any(ord(c) < 33 or ord(c) > 126 for c in value)
    ):
        raise ConnectorError("CONNECTOR_OAUTH_RESPONSE_INVALID")
    return value


class OAuthService:
    def __init__(
        self,
        vault: CredentialVault,
        authority: OAuthAuthority,
        transport: OAuthTransport,
        clients: tuple[OAuthClientConfiguration, ...],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if len(clients) > 20 or len({c.provider for c in clients}) != len(clients):
            raise ConnectorError("CONNECTOR_OAUTH_CONFIGURATION_INVALID")
        self.vault, self.authority, self.transport = vault, authority, transport
        self.clients = {c.provider: c for c in clients}
        self.clock = clock

    def _client(self, policy: ConnectorPolicy) -> OAuthClientConfiguration:
        if policy.auth_mode != "oauth2" or policy.provider not in self.clients:
            raise ConnectorError("CONNECTOR_OAUTH_UNAVAILABLE")
        return self.clients[policy.provider]

    def start(
        self,
        scope: CredentialScope,
        policy: ConnectorPolicy,
        session_hash: str,
    ) -> dict[str, Any]:
        client = self._client(policy)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        expires = self.clock() + timedelta(minutes=10)
        scopes = list(policy.scopes)
        kwargs: dict[str, Any] = {}
        if client.family == "google":
            kwargs = {"access_type": "offline", "prompt": "consent"}
        if client.family == "microsoft" and "offline_access" not in scopes:
            scopes.append("offline_access")
        if client.family == "notion":
            # Notion integration capabilities are set in the app, not OAuth scopes.
            scopes, kwargs = [], {"owner": "user"}
        if client.family == "slack":
            if policy.token_kind not in {"bot", "user"}:
                raise ConnectorError("CONNECTOR_TOKEN_KIND_FORBIDDEN")
            if (
                client.use_pkce
                and policy.token_kind == "bot"
                and urlsplit(client.redirect_uri).hostname in {"localhost", "127.0.0.1", "::1"}
            ):
                raise ConnectorError("CONNECTOR_SLACK_DESKTOP_BOT_UNSUPPORTED")
            if policy.token_kind == "user":
                kwargs["user_scope"] = ",".join(scopes)
                scopes = []
        if client.use_pkce:
            kwargs.update(
                code_challenge=cast(Callable[[str], str], create_s256_code_challenge)(verifier),
                code_challenge_method="S256",
            )
        authorization_url = prepare_grant_uri(
            client.endpoints()[0],
            client.client_id,
            "code",
            redirect_uri=client.redirect_uri,
            scope=("," if client.family == "slack" else " ").join(scopes) or None,
            state=state,
            **kwargs,
        )
        self.vault.create_state(
            scope,
            state,
            session_hash,
            {
                "client_binding": client.binding_hash(),
                "policy_hash": policy.binding_hash(),
                "verifier": verifier if client.use_pkce else "",
                "expires_at": expires.isoformat(),
            },
            expires,
        )
        return {"authorization_url": authorization_url, "expires_at": expires.isoformat()}

    def _tokens(
        self,
        client: OAuthClientConfiguration,
        policy: ConnectorPolicy,
        payload: dict[str, str],
        *,
        previous: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], datetime | None]:
        endpoint = urlsplit(client.endpoints()[1])
        auth_headers: dict[str, str] = {}
        if client.family == "notion":
            secret = client.client_secret.get_secret_value() if client.client_secret else ""
            auth_headers["Authorization"] = "Basic " + base64.b64encode(
                f"{client.client_id}:{secret}".encode()
            ).decode("ascii")
            plan = RequestPlan("POST", endpoint.path, json_body=payload)
        else:
            payload["client_id"] = client.client_id
            if client.client_secret and not (client.family == "slack" and client.use_pkce):
                payload["client_secret"] = client.client_secret.get_secret_value()
            plan = RequestPlan(
                "POST",
                endpoint.path,
                body_bytes=urlencode(payload).encode(),
                headers=(("Content-Type", "application/x-www-form-urlencoded"),),
            )
        origin = f"{endpoint.scheme}://{endpoint.netloc}"
        token_policy = policy.model_copy(
            update={
                "base_url": origin,
                "allowed_origins": (origin,),
                "private_networks": (),
                "download_origins": (),
                "max_requests": 1,
                "max_response_bytes": 65_536,
            }
        )
        try:
            raw = self.transport.execute(plan, token_policy, auth_headers=auth_headers).value
        except ConnectorError:
            # The auth code/refresh token may be single-use. Never retry blindly.
            raise ConnectorError("CONNECTOR_RECONNECT_REQUIRED") from None
        if not isinstance(raw, dict) or "error" in raw or raw.get("ok") is False:
            raise ConnectorError("CONNECTOR_OAUTH_RESPONSE_INVALID")
        value = raw
        if client.family == "slack" and policy.token_kind == "user" and previous is None:
            user_value = raw.get("authed_user")
            if not isinstance(user_value, dict):
                raise ConnectorError("CONNECTOR_TOKEN_KIND_FORBIDDEN")
            value = user_value
        if client.family == "slack" and value.get("token_type") != policy.token_kind:
            raise ConnectorError("CONNECTOR_TOKEN_KIND_FORBIDDEN")
        token_type = value.get("token_type", "bearer")
        if client.family != "slack" and (
            not isinstance(token_type, str) or token_type.lower() != "bearer"
        ):
            raise ConnectorError("CONNECTOR_TOKEN_KIND_FORBIDDEN")
        access = _secret(value.get("access_token"))
        refresh = value.get("refresh_token", (previous or {}).get("refresh_token"))
        if refresh is not None:
            refresh = _secret(refresh)
        if client.family == "notion" and refresh is None:
            raise ConnectorError("CONNECTOR_OAUTH_RESPONSE_INVALID")
        lifetime = value.get("expires_in")
        if lifetime is not None and (type(lifetime) is not int or not 30 <= lifetime <= 31_536_000):
            raise ConnectorError("CONNECTOR_OAUTH_RESPONSE_INVALID")
        expires = self.clock() + timedelta(seconds=lifetime) if lifetime is not None else None
        returned_scopes = value.get("scope", raw.get("scopes"))
        if returned_scopes is None:
            granted = (previous or {}).get("scopes", list(policy.scopes))
        elif isinstance(returned_scopes, str):
            granted = returned_scopes.replace(",", " ").split()
        elif isinstance(returned_scopes, list) and all(isinstance(v, str) for v in returned_scopes):
            granted = returned_scopes
        else:
            raise ConnectorError("CONNECTOR_OAUTH_RESPONSE_INVALID")
        if client.family != "notion" and not set(policy.scopes) <= set(granted):
            raise ConnectorError("CONNECTOR_SCOPE_FORBIDDEN")
        if client.family == "salesforce":
            instance_url = value.get("instance_url", policy.base_url)
            if not isinstance(instance_url, str) or instance_url.rstrip(
                "/"
            ) != policy.base_url.rstrip("/"):
                raise ConnectorError("CONNECTOR_ORIGIN_FORBIDDEN")
        return {
            "access_token": access,
            "refresh_token": refresh,
            "scopes": granted,
            "client_binding": client.binding_hash(),
            "policy_hash": policy.binding_hash(),
            "token_kind": policy.token_kind,
        }, expires

    def finish(
        self,
        scope: CredentialScope,
        policy: ConnectorPolicy,
        session_hash: str,
        state: str,
        code: str,
    ) -> dict[str, Any]:
        client = self._client(policy)
        _secret(code, 8192)
        saved = self.vault.consume_state(scope, state, session_hash, now=self.clock())
        if (
            saved.get("client_binding") != client.binding_hash()
            or saved.get("policy_hash") != policy.binding_hash()
        ):
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": client.redirect_uri,
        }
        if client.use_pkce:
            payload["code_verifier"] = _secret(saved.get("verifier"), 128)
        with self.authority.credential_lock(scope.connection_id):
            previous = self.vault.load(scope)
            tokens, expires = self._tokens(client, policy, payload)
            stored = self.vault.save(
                scope,
                tokens,
                expected_version=previous.version if previous else None,
                expires_at=expires,
            )
        return {
            "connection_id": str(scope.connection_id),
            "provider": scope.provider,
            "authenticated": True,
            "credential_version": stored.version,
        }

    def credential(self, scope: CredentialScope, policy: ConnectorPolicy) -> SecretStr:
        client = self._client(policy)
        with self.authority.credential_lock(scope.connection_id):
            saved = self.vault.load(scope)
            if saved is None:
                raise ConnectorError("CONNECTOR_RECONNECT_REQUIRED")
            value = saved.value
            if (
                value.get("client_binding") != client.binding_hash()
                or value.get("policy_hash") != policy.binding_hash()
                or value.get("token_kind") != policy.token_kind
            ):
                raise ConnectorError("CONNECTOR_RECONNECT_REQUIRED")
            if saved.expires_at and saved.expires_at <= self.clock() + timedelta(seconds=60):
                refresh = _secret(value.get("refresh_token"))
                payload = {"grant_type": "refresh_token", "refresh_token": refresh}
                if client.family == "microsoft":
                    payload["scope"] = " ".join(policy.scopes)
                try:
                    tokens, expires = self._tokens(client, policy, payload, previous=value)
                    saved = self.vault.save(
                        scope, tokens, expected_version=saved.version, expires_at=expires
                    )
                except ConnectorError:
                    # Rotation may have consumed the old refresh token even if the
                    # response or CAS failed. Remove the unusable local authority.
                    self.vault.delete(scope)
                    raise ConnectorError("CONNECTOR_RECONNECT_REQUIRED") from None
            return SecretStr(_secret(saved.value.get("access_token")))

    def authenticated(self, scope: CredentialScope, policy: ConnectorPolicy) -> bool:
        """Check activation metadata without refreshing or contacting a provider."""
        try:
            client = self._client(policy)
            saved = self.vault.load(scope)
            if saved is None or (
                saved.value.get("client_binding") != client.binding_hash()
                or saved.value.get("policy_hash") != policy.binding_hash()
                or saved.value.get("token_kind") != policy.token_kind
            ):
                return False
            _secret(saved.value.get("access_token"))
            if saved.expires_at and saved.expires_at <= self.clock() + timedelta(seconds=60):
                _secret(saved.value.get("refresh_token"))
            return True
        except ConnectorError:
            return False

    def sensitive_values(self, scope: CredentialScope, policy: ConnectorPolicy) -> tuple[str, ...]:
        """Broker-only echo defense; never expose this method through the socket."""
        client = self._client(policy)
        saved = self.vault.load(scope)
        values = [client.client_secret.get_secret_value()] if client.client_secret else []
        if saved is not None:
            values.extend(
                value
                for key in ("access_token", "refresh_token")
                if isinstance(value := saved.value.get(key), str)
            )
        return tuple(value for value in values if value)


def encode_static_credential(value: str | SecretStr) -> str:
    """Bound broker-only environment references before transport/driver use."""
    secret = value.get_secret_value() if isinstance(value, SecretStr) else value
    try:
        encode_json({"credential": secret}, 65_536, "CONNECTOR_CREDENTIAL_INVALID")
    except SandboxError:
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID") from None
    if not isinstance(secret, str) or not secret:
        raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID")
    return secret
