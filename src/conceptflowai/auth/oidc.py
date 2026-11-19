"""Bounded OIDC authorization-code relying party for a configured issuer.

Authlib constructs OAuth/PKCE requests and validates OIDC claims; joserfc verifies
the issuer's RS256 signatures. Provider tokens never leave this adapter.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from time import monotonic
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from authlib.oauth2.client import OAuth2Client
from authlib.oauth2.rfc6749.parameters import prepare_token_request
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.jwk import KeySet

MAX_PROVIDER_BYTES = 262_144
MAX_TOKEN_LENGTH = 65_536
_RANDOM_PARAMETER = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
_VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


class OIDCError(RuntimeError):
    """A safe error which deliberately excludes provider responses and tokens."""

    def __init__(self) -> None:
        super().__init__("Identity provider sign-in failed.")


@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool


@dataclass(frozen=True)
class _Metadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


def _url_origin(value: str) -> tuple[str, str, int]:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or len(value) > 2048
        or any(ord(character) < 33 for character in value)
    ):
        raise ValueError("Invalid provider URL")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Plain HTTP is available only for a loopback issuer")
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


class OIDCProvider:
    def __init__(
        self,
        issuer_url: str,
        client_id: str,
        redirect_uri: str,
        client_secret: str | None = None,
        timeout_seconds: float = 5,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._origin = _url_origin(issuer_url)
        _url_origin(redirect_uri)
        if issuer_url.endswith("/") or not client_id or len(client_id) > 255:
            raise ValueError("Use an exact issuer and a configured OIDC client ID")
        if not 0 < timeout_seconds <= 30:
            raise ValueError("Provider timeout must be between zero and 30 seconds")
        self.issuer_url = issuer_url
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self._client_secret = client_secret
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        )

    def _request_json(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        content: str | None = None,
        auth: httpx.Auth | None = None,
    ) -> dict[str, Any]:
        if _url_origin(url) != self._origin:
            raise OIDCError()
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if content is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        started = monotonic()
        with client.stream(method, url, content=content, auth=auth, headers=headers) as response:
            if response.status_code != 200 or response.headers.get(
                "Content-Encoding", "identity"
            ) not in {"", "identity"}:
                raise OIDCError()
            chunks = bytearray()
            for chunk in response.iter_bytes():
                if (
                    len(chunks) + len(chunk) > MAX_PROVIDER_BYTES
                    or monotonic() - started > self._timeout_seconds
                ):
                    raise OIDCError()
                chunks.extend(chunk)
        result = json.loads(chunks)
        if not isinstance(result, dict):
            raise OIDCError()
        return cast(dict[str, Any], result)

    def _metadata(self, client: httpx.Client) -> _Metadata:
        document = self._request_json(
            client, "GET", self.issuer_url + "/.well-known/openid-configuration"
        )
        if document.get("issuer") != self.issuer_url:
            raise OIDCError()
        endpoints: list[str] = []
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = document.get(name)
            if not isinstance(value, str) or _url_origin(value) != self._origin:
                raise OIDCError()
            endpoints.append(value)
        if "RS256" not in document.get("id_token_signing_alg_values_supported", []):
            raise OIDCError()
        if "S256" not in document.get("code_challenge_methods_supported", []):
            raise OIDCError()
        return _Metadata(*endpoints)

    @staticmethod
    def _parameters(nonce: str, code_verifier: str, state: str | None = None) -> None:
        if not _RANDOM_PARAMETER.fullmatch(nonce) or not _VERIFIER.fullmatch(code_verifier):
            raise OIDCError()
        if state is not None and not _RANDOM_PARAMETER.fullmatch(state):
            raise OIDCError()

    def authorization_url(self, state: str, nonce: str, code_verifier: str) -> str:
        try:
            self._parameters(nonce, code_verifier, state)
            with self._client() as client:
                metadata = self._metadata(client)
            oauth = OAuth2Client(
                session=None,
                client_id=self.client_id,
                redirect_uri=self.redirect_uri,
                scope="openid email",
                code_challenge_method="S256",
            )
            url, _ = oauth.create_authorization_url(
                metadata.authorization_endpoint,
                state=state,
                nonce=nonce,
                code_verifier=code_verifier,
                response_type="code",
            )
            return url
        except Exception:
            raise OIDCError() from None

    def exchange_code(self, code: str, nonce: str, code_verifier: str) -> VerifiedIdentity:
        try:
            self._parameters(nonce, code_verifier)
            if not code or len(code) > 4096 or any(ord(character) < 32 for character in code):
                raise OIDCError()
            with self._client() as client:
                metadata = self._metadata(client)
                body = prepare_token_request(
                    "authorization_code",
                    code=code,
                    redirect_uri=self.redirect_uri,
                    code_verifier=code_verifier,
                    client_id=self.client_id if self._client_secret is None else None,
                )
                auth = (
                    httpx.BasicAuth(self.client_id, self._client_secret)
                    if self._client_secret is not None
                    else None
                )
                response = self._request_json(
                    client, "POST", metadata.token_endpoint, content=body, auth=auth
                )
                encoded = response.get("id_token")
                access_token = response.get("access_token")
                if (
                    "error" in response
                    or not isinstance(encoded, str)
                    or not 0 < len(encoded) <= MAX_TOKEN_LENGTH
                    or not isinstance(access_token, str)
                    or not 0 < len(access_token) <= MAX_TOKEN_LENGTH
                    or not isinstance(response.get("token_type"), str)
                    or response["token_type"].lower() != "bearer"
                ):
                    raise OIDCError()
                keys = self._request_json(client, "GET", metadata.jwks_uri)
            token = jwt.decode(encoded, self._keys(keys), algorithms=["RS256"])
            if any(name in token.header for name in ("jku", "jwk", "x5u", "crit")):
                raise OIDCError()
            return self._identity(token, nonce, access_token)
        except Exception:
            raise OIDCError() from None

    @staticmethod
    def _keys(document: dict[str, Any]) -> KeySet:
        keys = document.get("keys")
        if not isinstance(keys, list) or not 0 < len(keys) <= 20:
            raise OIDCError()
        allowed = [
            key
            for key in keys
            if isinstance(key, dict)
            and key.get("kty") == "RSA"
            and key.get("use", "sig") == "sig"
            and key.get("alg", "RS256") == "RS256"
            and "verify" in key.get("key_ops", ["verify"])
            and not {"d", "p", "q", "dp", "dq", "qi"}.intersection(key)
        ]
        if not allowed:
            raise OIDCError()
        return KeySet.import_key_set({"keys": allowed})

    def _identity(self, token: jwt.Token, nonce: str, access_token: str) -> VerifiedIdentity:
        claims = token.claims
        subject = claims.get("sub")
        if (
            not isinstance(subject, str)
            or not 0 < len(subject) <= 255
            or any(ord(character) < 32 for character in subject)
        ):
            raise OIDCError()
        for name in ("iat", "exp"):
            if type(claims.get(name)) is not int:
                raise OIDCError()
        if claims["exp"] <= claims["iat"]:
            raise OIDCError()
        if "azp" in claims and claims["azp"] != self.client_id:
            raise OIDCError()
        if "at_hash" in claims and (
            not isinstance(claims["at_hash"], str) or not claims["at_hash"]
        ):
            raise OIDCError()
        validated = CodeIDToken(
            claims,
            token.header,
            options={
                "iss": {"essential": True, "value": self.issuer_url},
                "nonce": {"essential": True, "value": nonce},
            },
            params={"client_id": self.client_id, "nonce": nonce, "access_token": access_token},
        )
        validated.validate(leeway=30)
        verified = claims.get("email_verified", False)
        email = claims.get("email")
        if type(verified) is not bool or (email is not None and not isinstance(email, str)):
            raise OIDCError()
        if email is not None and (
            not 0 < len(email) <= 320
            or email.count("@") != 1
            or any(character.isspace() or ord(character) < 32 for character in email)
            or not all(email.split("@"))
        ):
            raise OIDCError()
        # Unverified contact data is never used to identify or provision a user.
        return VerifiedIdentity(
            issuer=self.issuer_url,
            subject=subject,
            email=email if verified else None,
            email_verified=verified and email is not None,
        )
