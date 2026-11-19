"""Session and HTTP authorization tests against real PostgreSQL persistence."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, func, select, update

from conceptflowai.api.app import create_app
from conceptflowai.api.identity import LOGIN_COOKIE, SESSION_COOKIE
from conceptflowai.auth.models import LoginChallenge
from conceptflowai.auth.oidc import OIDCError, VerifiedIdentity
from conceptflowai.auth.store import AccountDisabledError, AuthStore, token_digest
from conceptflowai.config import Settings
from conceptflowai.db import transaction
from conceptflowai.tenancy.models import AuthSession, Membership, OidcLoginAttempt, User, Workspace
from conceptflowai.tenancy.repository import TenancyRepository

pytestmark = pytest.mark.integration
ORIGIN = "https://localhost:8000"


class Provider:
    def __init__(self, *, subject: str | None = None, fail: bool = False) -> None:
        self.subject = subject or uuid4().hex
        self.fail = fail
        self.exchanges = 0

    def authorization_url(self, state: str, nonce: str, code_verifier: str) -> str:
        return "http://localhost:8081/authorize?" + urlencode({"state": state})

    def exchange_code(self, code: str, nonce: str, code_verifier: str) -> VerifiedIdentity:
        self.exchanges += 1
        if self.fail or code != "valid-code":
            raise OIDCError()
        return VerifiedIdentity(
            "http://localhost:8081/test", self.subject, "same@example.com", True
        )


class Limiter:
    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed

    def allow(self, origin: str) -> bool:
        return self.allowed


def client_for(
    engine: Engine, url: str, provider: Provider, limiter: Limiter | None = None
) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(url),
        redis_url=SecretStr("redis://localhost:56379/0"),
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
    )
    return TestClient(
        create_app(
            settings,
            database_engine=engine,
            identity_provider=provider,
            login_limiter=limiter or Limiter(),
        ),
        base_url=ORIGIN,
    )


def start_login(client: TestClient) -> tuple[str, str]:
    response = client.get("/api/v1/auth/login", follow_redirects=False)
    assert response.status_code == 303, response.text
    cookie = response.headers["set-cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "Domain=" not in cookie
    state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
    return state, client.cookies[LOGIN_COOKIE]


def sign_in(client: TestClient) -> dict[str, object]:
    state, _ = start_login(client)
    response = client.get(
        "/api/v1/auth/callback",
        params={"state": state, "code": "valid-code"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert "HttpOnly" in response.headers["set-cookie"]
    session = client.get("/api/v1/auth/session")
    assert session.status_code == 200
    assert session.headers["cache-control"] == "no-store"
    result: dict[str, object] = session.json()
    return result


def test_two_users_are_isolated_through_http_and_email_is_not_identity(
    runtime_engine: Engine,
    runtime_database_url: str,
) -> None:
    with (
        client_for(runtime_engine, runtime_database_url, Provider()) as first,
        client_for(runtime_engine, runtime_database_url, Provider()) as second,
    ):
        alice, bob = sign_in(first), sign_in(second)
        assert alice["user_id"] != bob["user_id"]
        assert alice["email"] == bob["email"]
        workspaces = first.get("/api/v1/workspaces").json()
        assert len(workspaces) == 1 and workspaces[0]["role"] == "owner"
        own = workspaces[0]["id"]
        assert first.get(f"/api/v1/workspaces/{own}").status_code == 200
        forbidden = second.get(
            f"/api/v1/workspaces/{own}",
            headers={"X-Workspace-ID": own, "X-User-ID": str(alice["user_id"])},
        )
        absent = second.get(f"/api/v1/workspaces/{uuid4()}")
        assert forbidden.status_code == absent.status_code == 404
        assert forbidden.json()["error"]["code"] == absent.json()["error"]["code"]
        assert forbidden.headers["x-request-id"] == forbidden.json()["error"]["request_id"]


@pytest.mark.parametrize("path", ["/api/v1/auth/session", "/api/v1/workspaces"])
def test_missing_authentication_fails_closed(
    runtime_engine: Engine,
    runtime_database_url: str,
    path: str,
) -> None:
    with client_for(runtime_engine, runtime_database_url, Provider()) as client:
        assert client.get(path, headers={"X-User-ID": str(uuid4())}).status_code == 401
        assert client.get(path, headers={"Cookie": f"{SESSION_COOKIE}=forged"}).status_code == 401


def test_login_is_browser_bound_and_consumed_once(
    runtime_engine: Engine, runtime_database_url: str
) -> None:
    provider = Provider()
    with client_for(runtime_engine, runtime_database_url, provider) as client:
        state, browser = start_login(client)
        client.cookies.clear()
        assert (
            client.get(
                "/api/v1/auth/callback", params={"state": state, "code": "valid-code"}
            ).status_code
            == 400
        )
        assert provider.exchanges == 0
        response = client.get(
            "/api/v1/auth/callback",
            params={"state": state, "code": "valid-code"},
            headers={"Cookie": f"{LOGIN_COOKIE}={browser}"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        replay = client.get(
            "/api/v1/auth/callback",
            params={"state": state, "code": "valid-code"},
            headers={"Cookie": f"{LOGIN_COOKIE}={browser}"},
        )
        assert replay.status_code == 400
        assert provider.exchanges == 1


@pytest.mark.parametrize(
    "origin,csrf",
    [(None, "valid"), ("https://attacker.example", "valid"), (ORIGIN, "wrong"), (ORIGIN, "")],
)
def test_logout_requires_csrf_and_trusted_origin(
    runtime_engine: Engine,
    runtime_database_url: str,
    origin: str | None,
    csrf: str,
) -> None:
    with client_for(runtime_engine, runtime_database_url, Provider()) as client:
        session = sign_in(client)
        headers = {"X-CSRF-Token": str(session["csrf_token"]) if csrf == "valid" else csrf}
        if origin:
            headers["Origin"] = origin
        assert client.post("/api/v1/auth/logout", headers=headers).status_code == 403
        assert client.get("/api/v1/auth/session").status_code == 200


def test_logout_revokes_cookie_and_session_rotation_invalidates_old_token(
    runtime_engine: Engine,
    runtime_database_url: str,
) -> None:
    with client_for(runtime_engine, runtime_database_url, Provider()) as client:
        first = sign_in(client)
        old = client.cookies[SESSION_COOKIE]
        second = sign_in(client)
        assert first["user_id"] == second["user_id"]
        assert old != client.cookies[SESSION_COOKIE]
        assert (
            client.get(
                "/api/v1/auth/session", headers={"Cookie": f"{SESSION_COOKIE}={old}"}
            ).status_code
            == 401
        )
        response = client.post(
            "/api/v1/auth/logout",
            headers={"Origin": ORIGIN, "X-CSRF-Token": str(second["csrf_token"])},
        )
        assert response.status_code == 204
        assert client.get("/api/v1/auth/session").status_code == 401


def test_expired_and_disabled_accounts_lose_access(
    runtime_engine: Engine,
    admin_engine: Engine,
    runtime_database_url: str,
) -> None:
    provider = Provider()
    with client_for(runtime_engine, runtime_database_url, provider) as client:
        session = sign_in(client)
        token = client.cookies[SESSION_COOKIE]
        with transaction(admin_engine) as db:
            db.execute(
                update(AuthSession)
                .where(AuthSession.token_hash == token_digest(token))
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert client.get("/api/v1/auth/session").status_code == 401
        sign_in(client)
        with transaction(admin_engine) as db:
            db.execute(
                update(User).where(User.oidc_subject == provider.subject).values(active=False)
            )
        assert client.get("/api/v1/auth/session").status_code == 401
        with pytest.raises(AccountDisabledError):
            AuthStore(runtime_engine).sign_in(
                VerifiedIdentity(
                    "http://localhost:8081/test", provider.subject, "same@example.com", True
                ),
                600,
            )
        assert session["email"] == "same@example.com"


def test_expired_challenge_and_provider_failure_do_not_create_session(
    runtime_engine: Engine,
    admin_engine: Engine,
    runtime_database_url: str,
) -> None:
    provider = Provider(fail=True)
    with client_for(runtime_engine, runtime_database_url, provider) as client:
        state, _ = start_login(client)
        with transaction(admin_engine) as db:
            db.execute(
                update(OidcLoginAttempt)
                .where(OidcLoginAttempt.state_hash == token_digest(state))
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert (
            client.get(
                "/api/v1/auth/callback", params={"state": state, "code": "valid-code"}
            ).status_code
            == 400
        )
        state, _ = start_login(client)
        response = client.get(
            "/api/v1/auth/callback", params={"state": state, "code": "secret-provider-code"}
        )
        assert response.status_code == 400 and "secret-provider-code" not in response.text
        assert client.get("/api/v1/auth/session").status_code == 401


def test_concurrent_sign_in_creates_one_identity_and_personal_workspace(
    runtime_engine: Engine, admin_engine: Engine
) -> None:
    identity = VerifiedIdentity("http://localhost:8081/test", uuid4().hex, None, False)
    store = AuthStore(runtime_engine)
    with ThreadPoolExecutor(max_workers=4) as pool:
        principals = list(pool.map(lambda _: store.sign_in(identity, 600)[1], range(4)))
    assert len({principal.user_id for principal in principals}) == 1
    user_id = principals[0].user_id
    with transaction(admin_engine) as db:
        assert db.scalar(select(func.count()).select_from(User).where(User.id == user_id)) == 1
        assert (
            db.scalar(
                select(func.count())
                .select_from(Workspace)
                .where(Workspace.owner_user_id == user_id)
            )
            == 1
        )
        assert (
            db.scalar(
                select(func.count()).select_from(AuthSession).where(AuthSession.user_id == user_id)
            )
            == 4
        )
        assert (
            db.scalar(
                select(func.count()).select_from(Membership).where(Membership.user_id == user_id)
            )
            == 1
        )
    assert len(TenancyRepository(runtime_engine).list_workspaces(user_id)) == 1


def test_challenges_and_session_bearers_are_hashed_in_database(
    runtime_engine: Engine, admin_engine: Engine
) -> None:
    store = AuthStore(runtime_engine)
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    store.save_challenge(state, browser, LoginChallenge("nonce", "verifier"), 600)
    token, principal = store.sign_in(VerifiedIdentity("test-issuer", uuid4().hex, None, False), 600)
    with transaction(admin_engine) as db:
        assert db.get(OidcLoginAttempt, state) is None
        attempt = db.get(OidcLoginAttempt, token_digest(state))
        assert attempt is not None and attempt.browser_hash == token_digest(browser)
        assert db.get(AuthSession, token) is None
        stored = db.get(AuthSession, token_digest(token))
        assert stored is not None and stored.user_id == principal.user_id


def test_login_throttle_is_enforced(runtime_engine: Engine, runtime_database_url: str) -> None:
    with client_for(runtime_engine, runtime_database_url, Provider(), Limiter(False)) as client:
        assert client.get("/api/v1/auth/login").status_code == 429


def test_callback_throttle_precedes_state_consumption(
    runtime_engine: Engine, runtime_database_url: str
) -> None:
    limiter = Limiter()
    provider = Provider()
    with client_for(runtime_engine, runtime_database_url, provider, limiter) as client:
        state, _ = start_login(client)
        limiter.allowed = False
        assert (
            client.get(
                "/api/v1/auth/callback", params={"state": state, "code": "valid-code"}
            ).status_code
            == 429
        )
        assert provider.exchanges == 0
        limiter.allowed = True
        assert (
            client.get(
                "/api/v1/auth/callback",
                params={"state": state, "code": "valid-code"},
                follow_redirects=False,
            ).status_code
            == 303
        )


def test_session_survives_application_recreation(
    runtime_engine: Engine, runtime_database_url: str
) -> None:
    provider = Provider()
    with client_for(runtime_engine, runtime_database_url, provider) as first:
        user = sign_in(first)
        bearer = first.cookies[SESSION_COOKIE]
    with client_for(runtime_engine, runtime_database_url, provider) as restarted:
        session = restarted.get(
            "/api/v1/auth/session", headers={"Cookie": f"{SESSION_COOKIE}={bearer}"}
        )
        assert session.status_code == 200
        assert session.json()["user_id"] == user["user_id"]


def test_privileged_database_role_is_rejected_safely(
    admin_engine: Engine, runtime_database_url: str
) -> None:
    with client_for(admin_engine, runtime_database_url, Provider()) as client:
        response = client.get("/api/v1/auth/login", follow_redirects=False)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
        assert "password" not in response.text


def test_browser_login_returns_only_to_allowlisted_app(
    runtime_engine: Engine,
    runtime_database_url: str,
) -> None:
    with client_for(runtime_engine, runtime_database_url, Provider()) as client:
        response = client.get(
            "/api/v1/auth/login", params={"return_to": "/app"}, follow_redirects=False
        )
        assert response.status_code == 303
        state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
        finished = client.get(
            "/api/v1/auth/callback",
            params={"state": state, "code": "valid-code"},
            follow_redirects=False,
        )
        assert finished.status_code == 303 and finished.headers["location"] == "/app/"
        assert client.get("/api/v1/auth/session").status_code == 200


@pytest.mark.parametrize(
    "path", ["https://example.com", "//example.com", "/app/../private", "/docs"]
)
def test_browser_login_rejects_untrusted_return_targets(
    runtime_engine: Engine,
    runtime_database_url: str,
    path: str,
) -> None:
    with client_for(runtime_engine, runtime_database_url, Provider()) as client:
        response = client.get(
            "/api/v1/auth/login", params={"return_to": path}, follow_redirects=False
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "LOGIN_RETURN_INVALID"
