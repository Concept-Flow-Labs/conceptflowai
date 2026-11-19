"""Safe values returned by session persistence; opaque bearer values stay in cookies."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    email: str | None
    csrf_token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class LoginChallenge:
    nonce: str
    code_verifier: str = field(repr=False)
