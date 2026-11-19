"""Opt-in real Keycloak authorization-code flow through the application API."""

import os
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from conceptflowai.api.app import create_app
from conceptflowai.config import Settings

pytestmark = [pytest.mark.integration, pytest.mark.oidc]


class LoginForm(HTMLParser):
    action: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form" and attributes.get("id") == "kc-form-login":
            self.action = attributes.get("action")


def test_real_keycloak_sign_in_and_logout(
    runtime_engine: Engine,
    runtime_database_url: str,
) -> None:
    if os.environ.get("CFA_TEST_OIDC") != "1":
        pytest.skip("Run make test-oidc after make identity-up")
    local = Settings()
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(runtime_database_url),
        redis_url=local.redis_url,
        app_public_origin="https://localhost:8000",
        api_public_origin="https://localhost:8000",
        oidc_issuer_url=local.oidc_issuer_url or "http://localhost:8081/realms/conceptflowai",
        oidc_client_id="conceptflowai-local",
    )
    with TestClient(
        create_app(settings, database_engine=runtime_engine), base_url="https://localhost:8000"
    ) as app:
        login = app.get("/api/v1/auth/login", follow_redirects=False)
        assert login.status_code == 303, "Start the local provider with make identity-up"
        with httpx.Client(follow_redirects=False, timeout=30, trust_env=False) as browser:
            page = browser.get(login.headers["location"])
            assert page.status_code == 200
            form = LoginForm()
            form.feed(page.text)
            assert form.action is not None
            action = urlsplit(form.action)
            issuer = urlsplit(settings.oidc_issuer_url or "")
            assert action.hostname in {"localhost", "127.0.0.1", "::1"}
            assert action.username is None and action.password is None
            assert (action.scheme, action.hostname, action.port) == (
                issuer.scheme,
                issuer.hostname,
                issuer.port,
            )
            # HTTPX lacks the browser localhost Secure-cookie exception. Return
            # the IdP jar only to the exact local issuer, preserving Secure flags.
            provider_cookies = "; ".join(
                f"{cookie.name}={cookie.value}" for cookie in browser.cookies.jar
            )
            authenticated = browser.post(
                form.action,
                headers={"Cookie": provider_cookies},
                data={
                    "username": "demo",
                    "password": "conceptflowai-demo-local",
                    "credentialId": "",
                },
            )
            assert authenticated.status_code in {302, 303}
            callback = urlsplit(authenticated.headers["location"])
            assert callback.scheme == "https" and callback.netloc == "localhost:8000"
        result = app.get(callback.path + "?" + callback.query, follow_redirects=False)
        assert result.status_code == 303
        session = app.get("/api/v1/auth/session")
        assert session.status_code == 200
        assert session.json()["email"] == "demo@example.com"
        assert "access_token" not in session.text and "refresh_token" not in session.text
        workspaces = app.get("/api/v1/workspaces")
        assert workspaces.status_code == 200
        assert len(workspaces.json()) == 1 and workspaces.json()[0]["role"] == "owner"
        logout = app.post(
            "/api/v1/auth/logout",
            headers={
                "Origin": settings.app_public_origin,
                "X-CSRF-Token": session.json()["csrf_token"],
            },
        )
        assert logout.status_code == 204
        assert app.get("/api/v1/auth/session").status_code == 401
