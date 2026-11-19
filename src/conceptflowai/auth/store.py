"""Short transactions for OIDC correlations, identities and opaque sessions."""

import hashlib
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from conceptflowai.auth.models import LoginChallenge, Principal
from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.tenancy.models import AuthSession, Membership, OidcLoginAttempt, User, Workspace


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AccountDisabledError(Exception):
    """A provider identity maps to a disabled local account."""


class AuthStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine) as session:
            yield session

    def save_challenge(
        self, state: str, browser_token: str, challenge: LoginChallenge, ttl_seconds: int
    ) -> None:
        now = datetime.now(UTC)
        with self._transaction() as session:
            session.execute(delete(OidcLoginAttempt).where(OidcLoginAttempt.expires_at <= now))
            session.add(
                OidcLoginAttempt(
                    state_hash=token_digest(state),
                    browser_hash=token_digest(browser_token),
                    nonce=challenge.nonce,
                    code_verifier=challenge.code_verifier,
                    expires_at=now + timedelta(seconds=ttl_seconds),
                )
            )

    def consume_challenge(self, state: str, browser_token: str) -> LoginChallenge | None:
        with self._transaction() as session:
            result = session.execute(
                delete(OidcLoginAttempt)
                .where(
                    OidcLoginAttempt.state_hash == token_digest(state),
                    OidcLoginAttempt.browser_hash == token_digest(browser_token),
                    OidcLoginAttempt.expires_at > datetime.now(UTC),
                )
                .returning(OidcLoginAttempt.nonce, OidcLoginAttempt.code_verifier)
            ).one_or_none()
            return (
                LoginChallenge(nonce=result.nonce, code_verifier=result.code_verifier)
                if result
                else None
            )

    def sign_in(
        self, identity: VerifiedIdentity, ttl_seconds: int, previous_token: str | None = None
    ) -> tuple[str, Principal]:
        now = datetime.now(UTC)
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        expires_at = now + timedelta(seconds=ttl_seconds)
        # Identity is keyed by issuer+subject. Email never links two identities.
        with self._transaction() as session:
            session.execute(
                pg_insert(User)
                .values(
                    id=uuid4(),
                    oidc_issuer=identity.issuer,
                    oidc_subject=identity.subject,
                    email=identity.email if identity.email_verified else None,
                    email_verified=identity.email_verified,
                    active=True,
                )
                .on_conflict_do_nothing(index_elements=[User.oidc_issuer, User.oidc_subject])
            )
            user = session.scalar(
                select(User)
                .where(User.oidc_issuer == identity.issuer, User.oidc_subject == identity.subject)
                .with_for_update()
            )
            assert user is not None
            if not user.active:
                raise AccountDisabledError
            user.email = identity.email if identity.email_verified else None
            user.email_verified = identity.email_verified
            user_id = user.id
            email = user.email
            # Tenant context is transaction-local and set only after verified identity mapping.
            session.execute(
                text("SELECT set_config('app.user_id', :user_id, true)"),
                {"user_id": str(user_id)},
            )
            workspace = session.scalar(select(Workspace).where(Workspace.owner_user_id == user_id))
            if workspace is None:
                workspace_id = uuid4()
                session.execute(
                    insert(Workspace)
                    .inline()
                    .values(id=workspace_id, owner_user_id=user_id, name="Personal workspace")
                )
                session.execute(
                    insert(Membership).values(
                        workspace_id=workspace_id, user_id=user_id, role="owner"
                    )
                )
            if previous_token:
                session.execute(
                    delete(AuthSession).where(
                        AuthSession.token_hash == token_digest(previous_token)
                    )
                )
            session.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
            session.add(
                AuthSession(
                    token_hash=token_digest(token),
                    user_id=user_id,
                    csrf_token=csrf_token,
                    expires_at=expires_at,
                )
            )
        return token, Principal(
            user_id=user_id, email=email, csrf_token=csrf_token, expires_at=expires_at
        )

    def principal(self, token: str) -> Principal | None:
        with self._transaction() as session:
            row = session.execute(
                select(User.id, User.email, AuthSession.csrf_token, AuthSession.expires_at)
                .join(AuthSession, AuthSession.user_id == User.id)
                .where(
                    AuthSession.token_hash == token_digest(token),
                    AuthSession.expires_at > datetime.now(UTC),
                    User.active.is_(True),
                )
            ).one_or_none()
            if row is None:
                return None
            return Principal(
                user_id=row.id,
                email=row.email,
                csrf_token=row.csrf_token,
                expires_at=row.expires_at,
            )

    def revoke(self, token: str) -> None:
        with self._transaction() as session:
            session.execute(
                delete(AuthSession).where(AuthSession.token_hash == token_digest(token))
            )
