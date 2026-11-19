import base64
import hashlib
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey

from conceptflowai.auth.oidc import MAX_PROVIDER_BYTES, OIDCError, OIDCProvider, VerifiedIdentity

ISSUER = "https://identity.example/realms/conceptflowai"
CLIENT_ID = "conceptflowai-local"
CALLBACK = "https://localhost:8000/api/v1/auth/callback"
STATE = "s" * 43
NONCE = "n" * 43
VERIFIER = "v" * 64
ACCESS_TOKEN = "private-access-token"


@pytest.fixture(scope="module")
def signing_key() -> RSAKey:
    return RSAKey.generate_key(2048, {"kid": "test-key", "use": "sig", "alg": "RS256"})


def identity_claims(**changes: Any) -> dict[str, Any]:
    return {
        "iss": ISSUER,
        "sub": "stable-user-subject",
        "aud": CLIENT_ID,
        "iat": int(time.time()) - 2,
        "exp": int(time.time()) + 300,
        "nonce": NONCE,
        "email": "owner@example.com",
        "email_verified": True,
        **changes,
    }


def metadata(**changes: Any) -> dict[str, Any]:
    return {
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "/protocol/openid-connect/auth",
        "token_endpoint": ISSUER + "/protocol/openid-connect/token",
        "jwks_uri": ISSUER + "/protocol/openid-connect/certs",
        "id_token_signing_alg_values_supported": ["RS256"],
        "code_challenge_methods_supported": ["S256"],
        **changes,
    }


def provider(
    signing_key: RSAKey,
    *,
    claims: dict[str, Any] | None = None,
    metadata_value: dict[str, Any] | None = None,
    token: str | None = None,
    jwks: object | None = None,
    token_response: object | None = None,
    client_secret: str | None = None,
    handle: Callable[[httpx.Request], httpx.Response | None] | None = None,
) -> tuple[OIDCProvider, list[httpx.Request]]:
    signed = token or jwt.encode(
        {"alg": "RS256", "kid": "test-key"},
        claims if claims is not None else identity_claims(),
        signing_key,
    )
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if handle is not None and (response := handle(request)) is not None:
            return response
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json=metadata_value or metadata())
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200,
                json=token_response
                if token_response is not None
                else {"id_token": signed, "access_token": ACCESS_TOKEN, "token_type": "Bearer"},
            )
        if request.url.path.endswith("/certs"):
            return httpx.Response(
                200,
                json=jwks if jwks is not None else {"keys": [signing_key.as_dict(private=False)]},
            )
        raise AssertionError("Unexpected provider request")

    return (
        OIDCProvider(
            ISSUER,
            CLIENT_ID,
            CALLBACK,
            client_secret=client_secret,
            transport=httpx.MockTransport(respond),
        ),
        requests,
    )


def test_authorization_uses_code_pkce_nonce_and_pinned_callback(signing_key: RSAKey) -> None:
    oidc, requests = provider(signing_key)
    url = oidc.authorization_url(STATE, NONCE, VERIFIER)
    query = parse_qs(urlsplit(url).query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [CALLBACK]
    assert query["state"] == [STATE]
    assert query["nonce"] == [NONCE]
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [
        base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
    ]
    assert VERIFIER not in url
    assert len(requests) == 1


def test_exchange_validates_signed_identity_and_discards_tokens(signing_key: RSAKey) -> None:
    oidc, requests = provider(signing_key)
    result = oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert result == VerifiedIdentity(ISSUER, "stable-user-subject", "owner@example.com", True)
    assert ACCESS_TOKEN not in repr(result)
    form = parse_qs(requests[1].content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code_verifier"] == [VERIFIER]
    assert form["redirect_uri"] == [CALLBACK]
    assert form["client_id"] == [CLIENT_ID]
    assert [request.method for request in requests] == ["GET", "POST", "GET"]


def test_confidential_client_uses_basic_auth(signing_key: RSAKey) -> None:
    oidc, requests = provider(signing_key, client_secret="private-client-secret")
    oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert requests[1].headers["authorization"].startswith("Basic ")
    assert b"private-client-secret" not in requests[1].content
    assert b"client_secret" not in requests[1].content


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://another-issuer.example"},
        {"aud": "another-client"},
        {"aud": [CLIENT_ID, "another-client"]},
        {"aud": [CLIENT_ID, "another-client"], "azp": "another-client"},
        {"azp": "another-client"},
        {"azp": ""},
        {"azp": None},
        {"nonce": "a-different-nonce"},
        {"sub": ""},
        {"sub": 123},
        {"exp": int(time.time()) - 120},
        {"iat": int(time.time()) + 120},
        {"iat": True},
        {"exp": "2030-01-01"},
        {"email_verified": "true"},
        {"email": ["owner@example.com"]},
        {"email": "owner@example.com\r\nInjected: value"},
        {"at_hash": "wrong-access-token-hash"},
        {"at_hash": ""},
    ],
)
def test_rejects_invalid_signed_claims(signing_key: RSAKey, changes: dict[str, Any]) -> None:
    oidc, _ = provider(signing_key, claims=identity_claims(**changes))
    with pytest.raises(OIDCError, match="Identity provider sign-in failed"):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)


@pytest.mark.parametrize("missing", ["iss", "sub", "aud", "exp", "iat", "nonce"])
def test_rejects_missing_required_claims(signing_key: RSAKey, missing: str) -> None:
    claims = identity_claims()
    del claims[missing]
    oidc, _ = provider(signing_key, claims=claims)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)


def test_multiple_audiences_require_matching_authorized_party(signing_key: RSAKey) -> None:
    oidc, _ = provider(
        signing_key, claims=identity_claims(aud=[CLIENT_ID, "another-client"], azp=CLIENT_ID)
    )
    assert oidc.exchange_code("one-time-code", NONCE, VERIFIER).subject == "stable-user-subject"


def test_unverified_email_is_not_returned_as_contact_metadata(signing_key: RSAKey) -> None:
    oidc, _ = provider(signing_key, claims=identity_claims(email_verified=False))
    result = oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert result.subject == "stable-user-subject"
    assert result.email is None
    assert not result.email_verified


def test_accepts_valid_optional_access_token_hash(signing_key: RSAKey) -> None:
    digest = hashlib.sha256(ACCESS_TOKEN.encode()).digest()[:16]
    at_hash = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    oidc, _ = provider(signing_key, claims=identity_claims(at_hash=at_hash))
    assert oidc.exchange_code("one-time-code", NONCE, VERIFIER).email_verified


def test_rejects_invalid_signature(signing_key: RSAKey) -> None:
    wrong_key = RSAKey.generate_key(2048, {"kid": "test-key"})
    encoded = jwt.encode({"alg": "RS256", "kid": "test-key"}, identity_claims(), wrong_key)
    oidc, _ = provider(signing_key, token=encoded)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)


def test_rejects_symmetric_algorithm_confusion(signing_key: RSAKey) -> None:
    key = OctKey.generate_key(256)
    encoded = jwt.encode({"alg": "HS256", "kid": "test-key"}, identity_claims(), key)
    oidc, _ = provider(signing_key, token=encoded)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)


@pytest.mark.parametrize("field", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
def test_discovery_cannot_redirect_provider_requests_to_another_origin(
    signing_key: RSAKey, field: str
) -> None:
    oidc, requests = provider(signing_key, metadata_value=metadata(**{field: "https://evil.test/"}))
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"issuer": ISSUER + "/different"},
        {"code_challenge_methods_supported": ["plain"]},
        {"id_token_signing_alg_values_supported": ["HS256"]},
    ],
)
def test_rejects_incompatible_discovery(signing_key: RSAKey, changes: dict[str, Any]) -> None:
    oidc, _ = provider(signing_key, metadata_value=metadata(**changes))
    with pytest.raises(OIDCError):
        oidc.authorization_url(STATE, NONCE, VERIFIER)


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"access_token": ACCESS_TOKEN, "token_type": "Bearer"},
        {"id_token": "unsigned-payload", "access_token": ACCESS_TOKEN, "token_type": "Bearer"},
        {"id_token": [], "access_token": ACCESS_TOKEN, "token_type": "Bearer"},
        {"error": "invalid_grant", "error_description": "private-client-secret"},
    ],
)
def test_provider_errors_do_not_expose_sensitive_responses(
    signing_key: RSAKey, response: dict[str, Any]
) -> None:
    oidc, _ = provider(signing_key, token_response=response)
    with pytest.raises(OIDCError) as error:
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert "private-client-secret" not in str(error.value)
    assert ACCESS_TOKEN not in str(error.value)


@pytest.mark.parametrize(
    "jwks", [{"keys": []}, {"keys": [{"kty": "oct", "k": "c2VjcmV0"}]}, {"keys": [None]}]
)
def test_rejects_missing_or_unusable_signing_keys(signing_key: RSAKey, jwks: object) -> None:
    oidc, _ = provider(signing_key, jwks=jwks)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)


@pytest.mark.parametrize("mode", ["timeout", "redirect", "oversized", "invalid_json", "not_object"])
def test_provider_transport_failures_are_bounded_and_safe(signing_key: RSAKey, mode: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ReadTimeout("private-client-secret", request=request)
        if mode == "redirect":
            return httpx.Response(302, headers={"Location": "https://evil.test"})
        if mode == "oversized":
            return httpx.Response(200, content=b" " * (MAX_PROVIDER_BYTES + 1))
        if mode == "invalid_json":
            return httpx.Response(200, content=b"private-client-secret")
        return httpx.Response(200, json=[])

    oidc, requests = provider(signing_key, handle=handle)
    with pytest.raises(OIDCError) as error:
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert "private-client-secret" not in str(error.value)
    assert len(requests) == 1


def test_total_response_deadline_rejects_slow_stream(
    signing_key: RSAKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = iter([0.0, 6.0])
    monkeypatch.setattr("conceptflowai.auth.oidc.monotonic", lambda: next(ticks))
    oidc, requests = provider(signing_key)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert len(requests) == 1


def test_provider_compression_is_not_accepted(signing_key: RSAKey) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Encoding": "br"}, content=b"private-data")

    oidc, requests = provider(signing_key, handle=handle)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", NONCE, VERIFIER)
    assert len(requests) == 1


@pytest.mark.parametrize(
    "issuer",
    [
        "http://remote.example/realm",
        "https://user:password@identity.example/realm",
        "https://identity.example/realm?token=private",
        "https://identity.example/realm#fragment",
        "https://identity.example:99999/realm",
    ],
)
def test_invalid_issuer_configuration_fails_early(issuer: str) -> None:
    with pytest.raises(ValueError):
        OIDCProvider(issuer, CLIENT_ID, CALLBACK)


def test_loopback_development_issuer_is_supported() -> None:
    OIDCProvider("http://localhost:8081/realms/conceptflowai", CLIENT_ID, CALLBACK)


def test_malformed_local_parameters_are_rejected_before_http(signing_key: RSAKey) -> None:
    oidc, requests = provider(signing_key)
    with pytest.raises(OIDCError):
        oidc.authorization_url("", NONCE, VERIFIER)
    with pytest.raises(OIDCError):
        oidc.exchange_code("one-time-code", "", VERIFIER)
    assert not requests


def test_request_body_is_form_encoded(signing_key: RSAKey) -> None:
    oidc, requests = provider(signing_key)
    oidc.exchange_code("code+with&symbols=", NONCE, VERIFIER)
    assert parse_qs(requests[1].content.decode())["code"] == ["code+with&symbols="]
    assert requests[1].headers["content-type"] == "application/x-www-form-urlencoded"
