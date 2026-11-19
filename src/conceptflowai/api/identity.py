"""OIDC relying-party endpoints and authenticated personal workspace inspection."""

import secrets
from datetime import datetime
from typing import Annotated, Protocol
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import LOGIN_COOKIE as LOGIN_COOKIE
from conceptflowai.api.security import SESSION_COOKIE as SESSION_COOKIE
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.security import is_opaque as _opaque
from conceptflowai.auth.models import LoginChallenge, Principal
from conceptflowai.auth.oidc import OIDCError, VerifiedIdentity
from conceptflowai.auth.rate_limit import LoginLimiter
from conceptflowai.auth.store import AccountDisabledError
from conceptflowai.config import Settings
from conceptflowai.tenancy.repository import TenancyRepository

RETURN_COOKIE = "__Host-conceptflowai_return"


class IdentityProvider(Protocol):
    def authorization_url(self, state: str, nonce: str, code_verifier: str) -> str: ...

    def exchange_code(self, code: str, nonce: str, code_verifier: str) -> VerifiedIdentity: ...


class SessionStore(Protocol):
    def save_challenge(
        self, state: str, browser_token: str, challenge: LoginChallenge, ttl_seconds: int
    ) -> None: ...

    def consume_challenge(self, state: str, browser_token: str) -> LoginChallenge | None: ...

    def sign_in(
        self, identity: VerifiedIdentity, ttl_seconds: int, previous_token: str | None = None
    ) -> tuple[str, Principal]: ...

    def principal(self, token: str) -> Principal | None: ...

    def revoke(self, token: str) -> None: ...


class SessionView(BaseModel):
    user_id: UUID
    email: str | None
    csrf_token: str
    expires_at: datetime


class WorkspaceView(BaseModel):
    id: UUID
    name: str
    role: str
    created_at: datetime
    lifecycle_state: str = "ACTIVE"
    lifecycle_version: int = 1


def identity_router(
    settings: Settings,
    store: SessionStore,
    tenancy: TenancyRepository,
    provider: IdentityProvider | None,
    limiter: LoginLimiter,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["identity"])
    security = SessionSecurity(settings, store)
    current_principal = security.current_principal

    def check_login_limit(request: Request) -> None:
        client_address = request.client.host if request.client else "unknown"
        if not limiter.allow(settings.app_public_origin + ":" + client_address):
            raise APIError(
                429, "LOGIN_RATE_LIMITED", "Wait a minute before trying to sign in again."
            )

    @router.get("/auth/login")
    def login(request: Request, return_to: str | None = None) -> RedirectResponse:
        if return_to not in {None, "/app"}:
            raise APIError(
                422, "LOGIN_RETURN_INVALID", "Choose the supported application return path."
            )
        if provider is None:
            raise APIError(503, "AUTH_UNAVAILABLE", "Sign-in is not configured.")
        check_login_limit(request)
        state, browser_token, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = LoginChallenge(nonce=nonce, code_verifier=secrets.token_urlsafe(64))
        try:
            url = provider.authorization_url(state, nonce, challenge.code_verifier)
        except OIDCError:
            raise APIError(
                503, "AUTH_UNAVAILABLE", "The sign-in provider is unavailable.", retryable=True
            ) from None
        store.save_challenge(state, browser_token, challenge, settings.auth_login_ttl_seconds)
        response = RedirectResponse(url, status_code=303)
        response.set_cookie(
            LOGIN_COOKIE,
            browser_token,
            max_age=settings.auth_login_ttl_seconds,
            secure=True,
            httponly=True,
            samesite="lax",
            path="/",
        )
        if return_to == "/app":
            response.set_cookie(
                RETURN_COOKIE,
                "app",
                max_age=settings.auth_login_ttl_seconds,
                secure=True,
                httponly=True,
                samesite="lax",
                path="/",
            )
        else:
            response.delete_cookie(RETURN_COOKIE, secure=True, httponly=True, samesite="lax")
        return response

    @router.get("/auth/callback")
    def callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        browser_token = request.cookies.get(LOGIN_COOKIE)
        if provider is None:
            raise APIError(503, "AUTH_UNAVAILABLE", "Sign-in is not configured.")
        if not _opaque(state) or not _opaque(browser_token):
            raise APIError(
                400, "LOGIN_STATE_INVALID", "Sign-in expired or could not be verified. Start again."
            )
        check_login_limit(request)
        assert state is not None and browser_token is not None
        challenge = store.consume_challenge(state, browser_token)
        if challenge is None:
            raise APIError(
                400, "LOGIN_STATE_INVALID", "Sign-in expired or could not be verified. Start again."
            )
        if error is not None or not code or len(code) > 4096:
            raise APIError(400, "LOGIN_FAILED", "Sign-in was not completed. Start again.")
        try:
            identity = provider.exchange_code(code, challenge.nonce, challenge.code_verifier)
        except OIDCError:
            raise APIError(
                400, "LOGIN_FAILED", "Sign-in could not be verified. Start again."
            ) from None
        previous = request.cookies.get(SESSION_COOKIE)
        try:
            token, _ = store.sign_in(
                identity,
                settings.auth_session_ttl_seconds,
                previous if _opaque(previous) else None,
            )
        except AccountDisabledError:
            raise APIError(403, "ACCOUNT_UNAVAILABLE", "This account is unavailable.") from None
        destination = (
            "/app/" if request.cookies.get(RETURN_COOKIE) == "app" else "/api/v1/auth/session"
        )
        response = RedirectResponse(destination, status_code=303)
        response.delete_cookie(RETURN_COOKIE, secure=True, httponly=True, samesite="lax")
        response.delete_cookie(LOGIN_COOKIE, secure=True, httponly=True, samesite="lax")
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=settings.auth_session_ttl_seconds,
            secure=True,
            httponly=True,
            samesite="lax",
            path="/",
        )
        return response

    @router.get("/auth/session", response_model=SessionView)
    def session(user: Annotated[Principal, Depends(current_principal)]) -> SessionView:
        return SessionView(
            user_id=user.user_id,
            email=user.email,
            csrf_token=user.csrf_token,
            expires_at=user.expires_at,
        )

    @router.post("/auth/logout", status_code=204)
    def logout(
        request: Request, user: Annotated[Principal, Depends(current_principal)]
    ) -> Response:
        security.check_csrf(request, user)
        store.revoke(request.cookies[SESSION_COOKIE])
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax")
        return response

    @router.get("/workspaces", response_model=list[WorkspaceView])
    def workspaces(user: Annotated[Principal, Depends(current_principal)]) -> list[WorkspaceView]:
        return [
            WorkspaceView(
                id=item.id,
                name=item.name,
                role=item.role,
                created_at=item.created_at,
                lifecycle_state=getattr(item, "lifecycle_state", "ACTIVE"),
                lifecycle_version=getattr(item, "lifecycle_version", 1),
            )
            for item in tenancy.list_workspaces(user.user_id)
        ]

    @router.get("/workspaces/{workspace_id}", response_model=WorkspaceView)
    def workspace(
        workspace_id: UUID, user: Annotated[Principal, Depends(current_principal)]
    ) -> WorkspaceView:
        item = tenancy.get_workspace(user.user_id, workspace_id)
        if item is None:
            raise APIError(404, "WORKSPACE_NOT_FOUND", "Workspace not found.")
        return WorkspaceView(
            id=item.id,
            name=item.name,
            role=item.role,
            created_at=item.created_at,
            lifecycle_state=getattr(item, "lifecycle_state", "ACTIVE"),
            lifecycle_version=getattr(item, "lifecycle_version", 1),
        )

    return router
