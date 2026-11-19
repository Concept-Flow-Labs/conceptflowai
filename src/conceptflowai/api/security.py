"""Shared session and CSRF guards for private API routes."""

import re
import secrets
from typing import Annotated, Protocol

from fastapi import Request, Security
from fastapi.security import APIKeyCookie

from conceptflowai.api.errors import APIError
from conceptflowai.auth.models import Principal
from conceptflowai.config import Settings

SESSION_COOKIE = "__Host-conceptflowai_session"
LOGIN_COOKIE = "__Host-conceptflowai_login"
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_AUTH = APIKeyCookie(name=SESSION_COOKIE, auto_error=False, scheme_name="SessionCookie")


def is_opaque(value: str | None) -> bool:
    return value is not None and TOKEN_PATTERN.fullmatch(value) is not None


class SessionReader(Protocol):
    def principal(self, token: str) -> Principal | None: ...


class SessionSecurity:
    def __init__(self, settings: Settings, store: SessionReader) -> None:
        self.settings = settings
        self.store = store

    def current_principal(self, token: Annotated[str | None, Security(SESSION_AUTH)]) -> Principal:
        principal = self.store.principal(token) if token is not None and is_opaque(token) else None
        if principal is None:
            raise APIError(401, "AUTHENTICATION_REQUIRED", "Sign in to continue.")
        return principal

    def check_csrf(self, request: Request, principal: Principal) -> None:
        csrf = request.headers.get("X-CSRF-Token", "")
        if (
            request.headers.get("Origin") != self.settings.app_public_origin.rstrip("/")
            or not is_opaque(csrf)
            or not secrets.compare_digest(csrf, principal.csrf_token)
        ):
            raise APIError(403, "CSRF_VALIDATION_FAILED", "Refresh the page and try again.")
