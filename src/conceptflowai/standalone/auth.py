"""Single-owner local sign-in, retaining normal opaque sessions and CSRF guards."""

from __future__ import annotations

import hashlib
import hmac
import html
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import LOGIN_COOKIE, is_opaque
from conceptflowai.auth.oidc import OIDCError, VerifiedIdentity
from conceptflowai.auth.rate_limit import LoginLimiter
from conceptflowai.standalone.defaults import DEFAULT_PASSWORD, DEFAULT_USERNAME


@dataclass(frozen=True)
class _Challenge:
    nonce: str = field(repr=False)
    verifier_hash: str = field(repr=False)
    expires: float


class LocalLoginLimiter:
    """Bounded process-local throttle for the single local API process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, tuple[int, int]] = {}

    def allow(self, origin: str) -> bool:
        minute = int(time.monotonic() // 60)
        key = hashlib.sha256(origin.encode()).hexdigest()
        with self._lock:
            self._counts = {k: v for k, v in self._counts.items() if v[0] == minute}
            if key not in self._counts and len(self._counts) >= 1024:
                return False
            count = self._counts.get(key, (minute, 0))[1] + 1
            self._counts[key] = (minute, count)
            return count <= 20


class LocalIdentityProvider:
    """Password proves the local installation owner; email is never verified here.

    This provider is injected only by the native launcher. It does not add a
    password bypass to the existing server/OIDC factory or change session rules.
    """

    def __init__(
        self,
        origin: str,
        installation_id: UUID,
        password: str | None = None,
        *,
        password_hash: bytes | None = None,
    ) -> None:
        try:
            parsed = urlsplit(origin)
            port = parsed.port
            canonical = "http://localhost" + (f":{port}" if port is not None else "")
            if origin != canonical or port is not None and not 1 <= port <= 65535:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError(
                "The local identity provider requires a canonical localhost origin"
            ) from None
        if not isinstance(installation_id, UUID):
            raise ValueError("Use the local installation identity")
        if (password is None) == (password_hash is None):
            raise ValueError("Supply one local-owner credential verifier")
        if password is not None:
            if password != DEFAULT_PASSWORD and not is_opaque(password):
                raise ValueError("Use the default or a generated local-owner credential")
            password_hash = hashlib.sha256(password.encode()).digest()
        if not isinstance(password_hash, bytes) or len(password_hash) != 32:
            raise ValueError("Use a SHA-256 local-owner credential verifier")
        self.origin, self.installation_id = origin, installation_id
        self._password_hash = password_hash
        self._states: dict[str, _Challenge] = {}
        self._codes: dict[str, _Challenge] = {}
        self._lock = threading.Lock()

    def _prune(self) -> None:
        now = time.monotonic()
        self._states = {k: v for k, v in self._states.items() if v.expires > now}
        self._codes = {k: v for k, v in self._codes.items() if v.expires > now}

    def authorization_url(self, state: str, nonce: str, code_verifier: str) -> str:
        if (
            not isinstance(state, str)
            or not is_opaque(state)
            or not isinstance(nonce, str)
            or not is_opaque(nonce)
            or not self._verifier(code_verifier)
        ):
            raise OIDCError()
        with self._lock:
            self._prune()
            if state in self._states or len(self._states) >= 100:
                raise OIDCError()
            self._states[state] = _Challenge(
                nonce, hashlib.sha256(code_verifier.encode()).hexdigest(), time.monotonic() + 600
            )
        return self.origin + "/api/v1/local-auth/login?" + urlencode({"state": state})

    @staticmethod
    def _verifier(value: object) -> bool:
        return (
            isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", value) is not None
        )

    def pending_state(self, state: str) -> bool:
        with self._lock:
            self._prune()
            return state in self._states

    def issue_code(self, state: str, password: str, *, username: str = DEFAULT_USERNAME) -> str:
        if (
            not isinstance(state, str)
            or not is_opaque(state)
            or not isinstance(password, str)
            or not 1 <= len(password) <= 128
            or not isinstance(username, str)
            or not 1 <= len(username) <= 128
        ):
            raise OIDCError()
        try:
            supplied = hashlib.sha256(password.encode()).digest()
            supplied_username = username.encode()
        except UnicodeError:
            raise OIDCError() from None
        with self._lock:
            self._prune()
            challenge = self._states.get(state)
            if (
                challenge is None
                or not hmac.compare_digest(supplied_username, DEFAULT_USERNAME.encode())
                or not hmac.compare_digest(supplied, self._password_hash)
            ):
                raise OIDCError()
            if len(self._codes) >= 100:
                raise OIDCError()
            del self._states[state]
            code = secrets.token_urlsafe(32)
            self._codes[hashlib.sha256(code.encode()).hexdigest()] = _Challenge(
                challenge.nonce, challenge.verifier_hash, time.monotonic() + 60
            )
        return self.origin + "/api/v1/auth/callback?" + urlencode({"state": state, "code": code})

    def exchange_code(self, code: str, nonce: str, code_verifier: str) -> VerifiedIdentity:
        if not isinstance(code, str) or not is_opaque(code):
            raise OIDCError()
        with self._lock:
            self._prune()
            challenge = self._codes.pop(hashlib.sha256(code.encode()).hexdigest(), None)
        if (
            challenge is None
            or not isinstance(nonce, str)
            or not is_opaque(nonce)
            or not self._verifier(code_verifier)
            or not hmac.compare_digest(nonce, challenge.nonce)
            or not hmac.compare_digest(
                hashlib.sha256(code_verifier.encode()).hexdigest(), challenge.verifier_hash
            )
        ):
            raise OIDCError()
        return VerifiedIdentity(
            "urn:conceptflowai:local:" + str(self.installation_id), "owner", None, False
        )


def local_auth_router(provider: LocalIdentityProvider, limiter: LoginLimiter) -> APIRouter:
    router = APIRouter(prefix="/api/v1/local-auth", tags=["local sign-in"])

    @router.get("/login", response_class=HTMLResponse)
    def form(request: Request) -> HTMLResponse:
        state = request.query_params.get("state", "")
        if (
            set(request.query_params) != {"state"}
            or len(request.query_params.getlist("state")) != 1
            or not is_opaque(state)
            or not is_opaque(request.cookies.get(LOGIN_COOKIE))
            or not provider.pending_state(state)
        ):
            raise APIError(400, "LOCAL_LOGIN_EXPIRED", "Start sign-in again from the application.")
        nonce = secrets.token_urlsafe(18)
        body = (
            _LOGIN_HTML.replace("STATE", html.escape(state, quote=True))
            .replace("NONCE", nonce)
            .replace("USERNAME", html.escape(DEFAULT_USERNAME, quote=True))
        )
        return HTMLResponse(
            body,
            headers={
                "Cache-Control": "no-store",
                # Browser form POSTs need a non-null Origin for the exact-origin
                # check. Send only the origin, never the state-bearing form URL.
                "Referrer-Policy": "strict-origin",
                "Content-Security-Policy": "default-src 'none'; form-action 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; font-src 'self'; style-src 'nonce-"
                + nonce
                + "'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/login")
    async def authenticate(request: Request) -> RedirectResponse:
        if request.headers.get("Origin") != provider.origin or not is_opaque(
            request.cookies.get(LOGIN_COOKIE)
        ):
            raise APIError(
                403, "LOCAL_LOGIN_ORIGIN_INVALID", "Start sign-in from the local application."
            )
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(provider.origin + ":" + client):
            raise APIError(429, "LOGIN_RATE_LIMITED", "Wait a minute before trying again.")
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/x-www-form-urlencoded"
        ):
            raise APIError(415, "LOCAL_LOGIN_FORM_REQUIRED", "Use the local sign-in form.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 2048:
                raise APIError(413, "LOCAL_LOGIN_INVALID", "Use the local sign-in form.")
            body.extend(chunk)
        from urllib.parse import parse_qs

        try:
            values = parse_qs(body.decode("utf-8"), strict_parsing=True, max_num_fields=3)
            if set(values) != {"state", "username", "password"} or any(
                len(v) != 1 for v in values.values()
            ):
                raise ValueError
            state, username, password = (
                values["state"][0],
                values["username"][0],
                values["password"][0],
            )
            if not is_opaque(state) or len(password) > 128 or len(username) > 128:
                raise ValueError
            target = provider.issue_code(state, password, username=username)
        except (ValueError, UnicodeError, OIDCError):
            raise APIError(
                400,
                "LOCAL_LOGIN_FAILED",
                "Sign-in failed. Start again and use the local username and password.",
            ) from None
        return RedirectResponse(
            target,
            status_code=303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    return router


_LOGIN_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ConceptFlowAI local sign-in</title>
<style nonce="NONCE">
@font-face{font-family:"Space Grotesk Variable";font-style:normal;font-weight:300 700;
font-display:swap;src:url("/app/assets/space-grotesk-latin-wght-normal.woff2") format("woff2")}
*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#19343c;
font:14px/1.5 "Space Grotesk Variable",system-ui,sans-serif;display:grid;min-height:100vh;
place-items:center}
main{width:min(390px,92vw);padding:24px;border:1px solid #d7e0e3;
border-radius:12px;background:white}h1{font-size:24px;font-weight:550;letter-spacing:-.03em;
margin:0 0 8px}h1 span{font-weight:700}
p{margin:8px 0 16px}label{display:block;font-weight:600}
input,button{font:inherit;border-radius:6px;width:100%;padding:9px 10px;
-webkit-tap-highlight-color:rgb(0 0 0 / 8%)}
input{border:1px solid #9bb0b6;margin:6px 0 12px}button{border:0;
background:#137c74;color:white;font-weight:600;cursor:pointer}
:where(input,button):focus:not(:focus-visible){outline:none}
:where(input,button):focus-visible{outline:2px solid #19343c;outline-offset:2px}
@media (forced-colors:none){input:focus-visible{outline:none;box-shadow:inset 0 -2px #19343c}}
</style></head><body><main><h1>Concept<span>Flow</span>AI</h1>
<p>Sign in as the owner of this local installation.</p>
<form method="post" action="/api/v1/local-auth/login">
<input type="hidden" name="state" value="STATE">
<label>Username<input name="username" type="text" value="USERNAME" required
 autocomplete="username" maxlength="128" autofocus></label>
<label>Local password<input name="password" type="password" required
 autocomplete="current-password" maxlength="128"></label>
<button type="submit">Sign in</button></form>
</main></body></html>"""
