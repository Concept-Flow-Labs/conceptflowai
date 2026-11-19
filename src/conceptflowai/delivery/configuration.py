"""Explicit operator sender/account policies; no user-controlled mail endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings

from conceptflowai.delivery.domain import TEMPLATE_VERSION, normalize_mailbox
from conceptflowai.delivery.mail_types import MailProfile, MailTransport
from conceptflowai.workflows.documents import canonical_hash


class DeliveryProviderPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=100)
    profile: MailProfile
    sender: str = Field(max_length=254)
    account_identity: str = Field(min_length=1, max_length=200, repr=False)
    sender_verified: bool = False
    policy_version: str = Field(default="operator-mail-v1", min_length=1, max_length=100)
    endpoint: str | None = Field(default=None, repr=False)
    allowed_origins: tuple[str, ...] = ()
    api_key: SecretStr | None = Field(default=None, repr=False)
    aws_access_key: SecretStr | None = Field(default=None, repr=False)
    aws_secret_key: SecretStr | None = Field(default=None, repr=False)
    aws_session_token: SecretStr | None = Field(default=None, repr=False)
    aws_region: str | None = None
    smtp_host: str | None = Field(default=None, repr=False)
    smtp_port: int = Field(default=587, ge=1, le=65_535)
    smtp_allowed_servers: tuple[tuple[str, int], ...] = ()
    smtp_security: Literal["tls", "starttls"] = "starttls"
    smtp_auth: Literal["none", "plain", "xoauth2"] = "none"
    smtp_username: str | None = Field(default=None, max_length=254, repr=False)
    smtp_credential: SecretStr | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def validated(self) -> DeliveryProviderPolicy:
        if normalize_mailbox(self.sender) != self.sender:
            raise ValueError("Use a canonical sender with lower-case domain")
        if self.profile == MailProfile.SMTP:
            if (
                not self.smtp_host
                or (self.smtp_host, self.smtp_port) not in self.smtp_allowed_servers
            ):
                raise ValueError("Choose an explicitly approved SMTP server")
            if self.endpoint is not None or self.allowed_origins:
                raise ValueError("SMTP uses a server policy, not an HTTP endpoint")
            if self.smtp_auth != "none" and not (self.smtp_username and self.smtp_credential):
                raise ValueError(
                    "SMTP authentication requires the configured identity and credential"
                )
        elif not self.endpoint or not self.allowed_origins:
            raise ValueError("Choose an explicitly approved provider endpoint")
        transport_from_policy(self)
        return self

    @property
    def sender_identity_hash(self) -> str:
        return canonical_hash(
            {
                "id": self.id,
                "profile": self.profile.value,
                "sender": self.sender,
                "account_identity": self.account_identity,
                "policy_version": self.policy_version,
                "endpoint": self.endpoint,
                "allowed_origins": self.allowed_origins,
                "aws_region": self.aws_region,
                "smtp_host": self.smtp_host,
                "smtp_port": self.smtp_port,
                "smtp_security": self.smtp_security,
                "smtp_auth": self.smtp_auth,
                "smtp_username": self.smtp_username,
                "template_version": TEMPLATE_VERSION,
            }
        )


class DeliveryConfiguration(BaseSettings):
    delivery_enabled: bool = False
    delivery_providers: tuple[DeliveryProviderPolicy, ...] = ()
    delivery_daily_workspace_limit: int = Field(default=20, ge=1, le=100)
    delivery_daily_actor_limit: int = Field(default=10, ge=1, le=50)
    delivery_approval_ttl_seconds: int = Field(default=3600, ge=60, le=86_400)
    delivery_lifetime_seconds: int = Field(default=86_400, ge=120, le=86_400)
    delivery_timeout_seconds: int = Field(default=60, ge=1, le=60)
    delivery_max_attempts: int = Field(default=3, ge=1, le=3)

    @model_validator(mode="after")
    def distinct_providers(self) -> DeliveryConfiguration:
        if len(self.delivery_providers) > 20 or len({p.id for p in self.delivery_providers}) != len(
            self.delivery_providers
        ):
            raise ValueError("Use at most 20 distinct delivery providers")
        if self.delivery_daily_actor_limit > self.delivery_daily_workspace_limit:
            raise ValueError("Actor send allowance cannot exceed the workspace allowance")
        if self.delivery_approval_ttl_seconds >= self.delivery_lifetime_seconds:
            raise ValueError("Approval must expire before the delivery lifetime")
        return self

    def delivery_policies(self) -> tuple[DeliveryProviderPolicy, ...]:
        return self.delivery_providers if self.delivery_enabled else ()


def transport_from_policy(policy: DeliveryProviderPolicy) -> MailTransport:
    from conceptflowai.delivery.transports import HttpMailTransport, SmtpMailTransport

    if policy.profile == MailProfile.SMTP:
        assert policy.smtp_host is not None
        return SmtpMailTransport(
            host=policy.smtp_host,
            port=policy.smtp_port,
            sender=policy.sender,
            allowed_servers=policy.smtp_allowed_servers,
            security=policy.smtp_security,
            auth=policy.smtp_auth,
            username=policy.smtp_username,
            credential=policy.smtp_credential.get_secret_value()
            if policy.smtp_credential
            else None,
        )
    assert policy.endpoint is not None
    return HttpMailTransport(
        policy.profile,
        endpoint=policy.endpoint,
        sender=policy.sender,
        allowed_origins=policy.allowed_origins,
        api_key=policy.api_key.get_secret_value() if policy.api_key else None,
        aws_access_key=policy.aws_access_key.get_secret_value() if policy.aws_access_key else None,
        aws_secret_key=policy.aws_secret_key.get_secret_value() if policy.aws_secret_key else None,
        aws_session_token=policy.aws_session_token.get_secret_value()
        if policy.aws_session_token
        else None,
        aws_region=policy.aws_region,
    )
