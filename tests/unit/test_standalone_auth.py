"""Local owner authentication retains one-shot challenges, sessions and CSRF."""

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import LOGIN_COOKIE
from conceptflowai.auth.oidc import OIDCError
from conceptflowai.standalone import auth
from conceptflowai.standalone.auth import (
    LocalIdentityProvider,
    LocalLoginLimiter,
    local_auth_router,
)
from conceptflowai.standalone.defaults import DEFAULT_PASSWORD, DEFAULT_USERNAME

ORIGIN = "http://localhost:8000"
PASSWORD, STATE, NONCE, VERIFIER, COOKIE = "p" * 43, "s" * 43, "n" * 43, "v" * 86, "c" * 43


def provider(**changes: Any) -> LocalIdentityProvider:
    values: dict[str, Any] = {
        "origin": ORIGIN,
        "installation_id": uuid4(),
        "password": PASSWORD,
    } | changes
    return LocalIdentityProvider(**values)


def code(target: str) -> str:
    return parse_qs(urlsplit(target).query)["code"][0]


def authorize(service: LocalIdentityProvider, state: str = STATE) -> str:
    url = service.authorization_url(state, NONCE, VERIFIER)
    assert url == ORIGIN + "/api/v1/local-auth/login?" + urlencode({"state": state})
    return code(service.issue_code(state, PASSWORD))


@pytest.mark.parametrize(
    "origin",
    [
        "https://localhost:8000",
        "http://127.0.0.1:8000",
        "http://example.com",
        "http://localhost:bad",
        "http://localhost:0",
        "http://localhost:65536",
        "http://localhost:8000/path",
        "http://localhost:8000?x=y",
        "http://localhost:8000#part",
        "http://user:private@localhost:8000",
        "http://LOCALHOST:8000",
        "http://localhost:",
        " http://localhost:8000",
    ],
)
def test_local_identity_requires_a_canonical_localhost_origin(origin: str) -> None:
    with pytest.raises(ValueError) as error:
        provider(origin=origin)
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"password": None},
        {"password": "weak"},
        {"password": PASSWORD, "password_hash": b"x" * 32},
        {"password": None, "password_hash": b"short"},
        {"installation_id": "wrong"},
    ],
)
def test_owner_credential_configuration_fails_closed(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        provider(**changes)


def test_hash_only_configuration_and_issuer_are_installation_bound() -> None:
    service = provider(password=None, password_hash=hashlib.sha256(PASSWORD.encode()).digest())
    challenge = authorize(service)
    identity = service.exchange_code(challenge, NONCE, VERIFIER)
    assert identity.issuer == "urn:conceptflowai:local:" + str(service.installation_id)
    assert (
        identity.subject == "owner" and identity.email is None and identity.email_verified is False
    )
    assert PASSWORD not in repr(service)
    with pytest.raises(OIDCError):
        service.exchange_code(challenge, NONCE, VERIFIER)


@pytest.mark.parametrize("hash_only", [False, True])
def test_admin_default_sign_in_uses_the_existing_owner_identity(hash_only: bool) -> None:
    service = provider(
        password=None if hash_only else DEFAULT_PASSWORD,
        **(
            {"password_hash": hashlib.sha256(DEFAULT_PASSWORD.encode()).digest()}
            if hash_only
            else {}
        ),
    )
    service.authorization_url(STATE, NONCE, VERIFIER)
    target = service.issue_code(STATE, DEFAULT_PASSWORD, username=DEFAULT_USERNAME)
    identity = service.exchange_code(code(target), NONCE, VERIFIER)
    assert identity.subject == "owner"
    assert identity.issuer == "urn:conceptflowai:local:" + str(service.installation_id)
    assert identity.email is None and identity.email_verified is False


@pytest.mark.parametrize("username", ["", "owner", "Admin", "admin ", "x" * 129, "\ud800"])
def test_wrong_username_never_consumes_the_challenge(username: str) -> None:
    service = provider(password=DEFAULT_PASSWORD)
    service.authorization_url(STATE, NONCE, VERIFIER)
    with pytest.raises(OIDCError):
        service.issue_code(STATE, DEFAULT_PASSWORD, username=username)
    assert service.pending_state(STATE)
    target = service.issue_code(STATE, DEFAULT_PASSWORD, username=DEFAULT_USERNAME)
    assert service.exchange_code(code(target), NONCE, VERIFIER).subject == "owner"


@pytest.mark.parametrize(
    "state,nonce,verifier",
    [
        ("wrong", NONCE, VERIFIER),
        (STATE, "wrong", VERIFIER),
        (STATE, NONCE, "short"),
        (STATE, NONCE, "v" * 129),
        (STATE, NONCE, "v" * 42 + " "),
        (STATE, NONCE, "v" * 42 + "\n"),
    ],
)
def test_challenge_values_must_be_bounded_opaque_and_pkce_valid(
    state: str, nonce: str, verifier: str
) -> None:
    with pytest.raises(OIDCError):
        provider().authorization_url(state, nonce, verifier)


def test_duplicate_state_cannot_replace_an_existing_nonce() -> None:
    service = provider()
    service.authorization_url(STATE, NONCE, VERIFIER)
    with pytest.raises(OIDCError):
        service.authorization_url(STATE, "x" * 43, "z" * 86)
    assert (
        service.exchange_code(code(service.issue_code(STATE, PASSWORD)), NONCE, VERIFIER).subject
        == "owner"
    )


@pytest.mark.parametrize(
    "nonce,verifier", [("x" * 43, VERIFIER), (NONCE, "z" * 86), ("bad", VERIFIER), (NONCE, "bad")]
)
def test_wrong_nonce_or_verifier_consumes_the_one_time_code(nonce: str, verifier: str) -> None:
    service = provider()
    challenge = authorize(service)
    with pytest.raises(OIDCError):
        service.exchange_code(challenge, nonce, verifier)
    with pytest.raises(OIDCError):
        service.exchange_code(challenge, NONCE, VERIFIER)


def test_wrong_password_unknown_state_and_cross_provider_code_cannot_sign_in() -> None:
    service = provider()
    service.authorization_url(STATE, NONCE, VERIFIER)
    with pytest.raises(OIDCError):
        service.issue_code(STATE, "wrong")
    with pytest.raises(OIDCError):
        service.issue_code("x" * 43, PASSWORD)
    challenge = code(service.issue_code(STATE, PASSWORD))
    with pytest.raises(OIDCError):
        service.issue_code(STATE, PASSWORD)
    with pytest.raises(OIDCError):
        provider().exchange_code(challenge, NONCE, VERIFIER)
    assert service.exchange_code(challenge, NONCE, VERIFIER).subject == "owner"


def test_expired_state_and_code_never_authorize(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now[0]))
    service = provider()
    service.authorization_url(STATE, NONCE, VERIFIER)
    now[0] = 1600.0
    assert not service.pending_state(STATE)
    with pytest.raises(OIDCError):
        service.issue_code(STATE, PASSWORD)
    challenge = authorize(service)
    now[0] = 1660.0
    with pytest.raises(OIDCError):
        service.exchange_code(challenge, NONCE, VERIFIER)


def test_pending_challenge_and_code_maps_are_bounded_and_pruned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now[0]))
    service = provider()
    for i in range(100):
        service.authorization_url(f"{i:043}", NONCE, VERIFIER)
    with pytest.raises(OIDCError):
        service.authorization_url(STATE, NONCE, VERIFIER)
    for i in range(100):
        service.issue_code(f"{i:043}", PASSWORD)
    service.authorization_url(STATE, NONCE, VERIFIER)
    with pytest.raises(OIDCError):
        service.issue_code(STATE, PASSWORD)
    now[0] += 60
    assert code(service.issue_code(STATE, PASSWORD))
    assert len(service._states) == 0 and len(service._codes) == 1


def test_login_limiter_is_atomic_bounded_and_recovers_next_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [6000.0]
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now[0]))
    limiter = LocalLoginLimiter()
    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(lambda _: limiter.allow(ORIGIN), range(100)))
    assert sum(outcomes) == 20
    for i in range(1023):
        assert limiter.allow(ORIGIN + str(i))
    assert not limiter.allow(ORIGIN + "new") and len(limiter._counts) == 1024
    assert all(ORIGIN not in key for key in limiter._counts)
    now[0] += 60
    assert limiter.allow(ORIGIN + "new") and len(limiter._counts) == 1


@pytest.fixture(params=[PASSWORD, DEFAULT_PASSWORD], ids=["legacy-password", "admin-default"])
def endpoint(request: pytest.FixtureRequest) -> Any:
    service = provider(password=request.param)
    service.authorization_url(STATE, NONCE, VERIFIER)
    limiter = LocalLoginLimiter()
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}},
            status_code=error.status,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    app.include_router(local_auth_router(service, limiter))
    with TestClient(app, base_url=ORIGIN) as client:
        client.cookies.set(LOGIN_COOKIE, COOKIE)
        yield SimpleNamespace(
            service=service, limiter=limiter, client=client, password=request.param
        )


def submit(
    endpoint: Any, content: bytes | str | None = None, headers: dict[str, str] | None = None
) -> Any:
    return endpoint.client.post(
        "/api/v1/local-auth/login",
        content=content
        if content is not None
        else urlencode(
            {"state": STATE, "username": DEFAULT_USERNAME, "password": endpoint.password}
        ),
        headers={"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"}
        | (headers or {}),
        follow_redirects=False,
    )


def test_form_is_private_and_uses_nonce_scoped_style_without_credential_echo(endpoint: Any) -> None:
    response = endpoint.client.get("/api/v1/local-auth/login", params={"state": STATE})
    assert response.status_code == 200 and 'type="password"' in response.text
    assert 'name="username"' in response.text and 'autocomplete="username"' in response.text
    assert 'value="admin"' in response.text and 'autocomplete="current-password"' in response.text
    assert "The default username is" not in response.text
    assert "conceptflowai login" not in response.text
    assert (
        response.headers["cache-control"] == "no-store"
        and response.headers["referrer-policy"] == "strict-origin"
    )
    nonce = re.search('style nonce="([A-Za-z0-9_-]+)"', response.text)
    assert (
        nonce
        and "style-src 'nonce-" + nonce[1] + "'" in response.headers["content-security-policy"]
    )
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "form-action 'self'" in response.headers["content-security-policy"]
    assert "font-src 'self';" in response.headers["content-security-policy"]
    assert 'url("/app/assets/space-grotesk-latin-wght-normal.woff2")' in response.text
    assert PASSWORD not in response.text and COOKIE not in response.text


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?state=private-value",
        "?state=" + STATE + "&state=" + STATE,
        "?state=" + STATE + "&next=private",
        "?state=" + "x" * 43,
    ],
)
def test_form_rejects_missing_unknown_duplicate_or_malformed_state_safely(
    endpoint: Any, query: str
) -> None:
    response = endpoint.client.get("/api/v1/local-auth/login" + query)
    assert response.status_code == 400 and "private-value" not in response.text


def test_form_requires_the_login_flow_cookie(endpoint: Any) -> None:
    endpoint.client.cookies.clear()
    assert (
        endpoint.client.get("/api/v1/local-auth/login", params={"state": STATE}).status_code == 400
    )
    assert submit(endpoint).status_code == 403


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:9000", "null", ""])
def test_cross_origin_login_is_rejected_before_consuming_state(endpoint: Any, origin: str) -> None:
    response = submit(endpoint, headers={"Origin": origin})
    assert response.status_code == 403 and endpoint.service.pending_state(STATE)


@pytest.mark.parametrize(
    "content,status",
    [
        (b"password=x&password=y", 400),
        (("state=" + STATE + "&password=" + PASSWORD).encode(), 400),
        (("state=" + STATE + "&username=admin&username=admin&password=" + PASSWORD).encode(), 400),
        (("state=" + STATE + "&username=" + "x" * 129 + "&password=" + PASSWORD).encode(), 400),
        (("state=" + STATE + "&username=admin&password=" + "x" * 129).encode(), 400),
        (("state=" + STATE + "&password=" + PASSWORD + "&extra=private").encode(), 400),
        (("state=" + STATE + "&password=" + PASSWORD + "&password=private").encode(), 400),
        (b"state=bad&password=private", 400),
        (b"\xff", 400),
        (b"x" * 2049, 413),
    ],
)
def test_form_shape_size_and_duplicate_keys_are_rejected_without_echo(
    endpoint: Any, content: bytes, status: int
) -> None:
    response = submit(endpoint, content=content)
    assert response.status_code == status and "private" not in response.text
    assert endpoint.service.pending_state(STATE)


def test_content_type_and_bad_password_fail_without_secret_messages(endpoint: Any) -> None:
    assert submit(endpoint, headers={"Content-Type": "application/json"}).status_code == 415
    response = submit(
        endpoint,
        content=urlencode(
            {"state": STATE, "username": DEFAULT_USERNAME, "password": "private-wrong-password"}
        ),
    )
    assert response.status_code == 400 and "private-wrong-password" not in response.text
    assert PASSWORD not in response.text


def test_wrong_username_is_rejected_without_echo_or_consuming_state(endpoint: Any) -> None:
    response = submit(
        endpoint,
        content=urlencode(
            {"state": STATE, "username": "private-wrong-user", "password": endpoint.password}
        ),
    )
    assert response.status_code == 400 and "private-wrong-user" not in response.text
    assert endpoint.service.pending_state(STATE)
    assert submit(endpoint).status_code == 303


def test_correct_password_returns_one_time_code_and_does_not_create_a_session(
    endpoint: Any,
) -> None:
    response = submit(endpoint)
    assert response.status_code == 303
    target = response.headers["location"]
    assert target.startswith(ORIGIN + "/api/v1/auth/callback?") and PASSWORD not in target
    assert (
        response.headers["cache-control"] == "no-store"
        and response.headers["referrer-policy"] == "no-referrer"
    )
    assert "set-cookie" not in response.headers
    assert endpoint.service.exchange_code(code(target), NONCE, VERIFIER).subject == "owner"
    assert submit(endpoint).status_code == 400


def test_password_endpoint_enforces_the_shared_local_rate_limit(endpoint: Any) -> None:
    for _ in range(20):
        response = submit(
            endpoint,
            content=urlencode({"state": STATE, "username": DEFAULT_USERNAME, "password": "wrong"}),
        )
        assert response.status_code == 400
    assert submit(endpoint).status_code == 429
    assert endpoint.service.pending_state(STATE)
