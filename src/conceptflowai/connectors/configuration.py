"""Explicit operator account policy; credential values belong only to the broker."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings

from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.workflows.documents import canonical_hash

SQL_PROVIDERS = frozenset(
    {"postgresql", "mysql", "sqlserver", "mariadb", "cockroachdb", "oracle", "sqlite"}
)
DATABASE_PROVIDERS = SQL_PROVIDERS | {"mongodb", "redis"}
PROVIDERS = (
    frozenset(
        {
            "google_drive",
            "google_sheets",
            "onedrive",
            "sharepoint",
            "teams",
            "slack",
            "notion",
            "salesforce",
            "hubspot",
            "http",
            "webhook",
        }
    )
    | DATABASE_PROVIDERS
)
AuthMode = Literal["oauth2", "bearer", "api_key", "basic", "database", "none"]
TokenKind = Literal["delegated", "application", "bot", "user", "service", "api_key", "none"]


class ConnectorPolicy(BaseModel):
    """Immutable grant limits and secret references, never browser-supplied secrets."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=100)
    provider: str
    workspace_id: UUID
    owner_user_id: UUID
    base_url: str = Field(min_length=1, max_length=2048, repr=False)
    allowed_origins: tuple[str, ...] = Field(default=(), max_length=20, repr=False)
    allowed_operations: tuple[str, ...] = Field(min_length=1, max_length=100)
    allowed_resource_ids: dict[str, tuple[str, ...]] = Field(default_factory=dict, repr=False)
    allowed_fields: dict[str, tuple[str, ...]] = Field(default_factory=dict, repr=False)
    primary_keys: dict[str, str] = Field(default_factory=dict, repr=False)
    database_name: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)
    database_host: str | None = Field(default=None, min_length=1, max_length=253, repr=False)
    database_port: int | None = Field(default=None, strict=True, ge=1, le=65535, repr=False)
    database_schema: str | None = Field(default=None, min_length=1, max_length=128, repr=False)
    scopes: tuple[str, ...] = Field(default=(), max_length=100)
    auth_mode: AuthMode = "bearer"
    token_kind: TokenKind = "delegated"
    credential_ref: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,99}$", repr=False)
    credential_version: int = Field(default=1, strict=True, ge=1, le=2_147_483_647)
    policy_version: str = Field(default="connector-policy-v1", min_length=1, max_length=100)
    download_origins: tuple[str, ...] = Field(default=(), max_length=20, repr=False)
    private_networks: tuple[str, ...] = Field(default=(), max_length=20, repr=False)
    timeout_seconds: float = Field(default=30, gt=0, le=30)
    max_response_bytes: int = Field(default=262_144, strict=True, ge=1, le=262_144)
    max_requests: int = Field(default=2, strict=True, ge=1, le=3)
    daily_request_limit: int = Field(default=5000, strict=True, ge=1, le=10_000)
    grant_max_days: int = Field(default=30, strict=True, ge=1, le=90)

    @property
    def allowed_resources(self) -> dict[str, tuple[str, ...]]:
        """Compatibility spelling for provider adapters; policy serializes one field."""
        return self.allowed_resource_ids

    @field_validator("provider")
    @classmethod
    def known_provider(cls, value: str) -> str:
        if value not in PROVIDERS:
            raise ValueError("Choose an installed connector provider")
        return value

    @field_validator("private_networks")
    @classmethod
    def explicit_networks(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for value in values:
            network = ipaddress.ip_network(value, strict=True)
            if network.prefixlen == 0:
                raise ValueError("Private network approval must name a specific CIDR")
        return values

    @model_validator(mode="after")
    def explicit_policy(self) -> ConnectorPolicy:
        for operation in self.allowed_operations:
            if not operation.startswith(self.provider + ".") or len(operation) > 150:
                raise ValueError("Operations must belong to this connector provider")
        if len(set(self.allowed_operations)) != len(self.allowed_operations):
            raise ValueError("Choose distinct connector operations")
        for groups in (self.allowed_resource_ids, self.allowed_fields):
            if len(groups) > 100 or any(
                not key
                or len(key) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in key)
                or len(values) > 1000
                or len(set(values)) != len(values)
                or any(
                    not value
                    or value == "*"
                    or len(value) > 4096
                    or any(ord(char) < 32 or ord(char) == 127 for char in value)
                    for value in values
                )
                for key, values in groups.items()
            ):
                raise ValueError("Use exact bounded resource and field allowlists")
        if len(self.primary_keys) > 100 or any(
            not table
            or len(table) > 128
            or not column
            or len(column) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in table + column)
            for table, column in self.primary_keys.items()
        ):
            raise ValueError("Use bounded exact primary-key bindings")
        for value in (
            self.label,
            self.policy_version,
            *self.scopes,
            *(
                value
                for value in (self.database_name, self.database_host, self.database_schema)
                if value is not None
            ),
        ):
            if any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError("Use plain bounded connector policy metadata")
        if self.provider == "sqlite":
            if self.database_name is None or not Path(self.database_name).is_absolute():
                raise ValueError("Choose an absolute SQLite snapshot path")
        elif self.database_name is not None and len(self.database_name) > 128:
            raise ValueError("Use a database name of no more than 128 characters")
        parsed = urlsplit(self.base_url)
        allowed_schemes = {"https"} if self.provider == "webhook" else {"https", "http"}
        if self.provider in DATABASE_PROVIDERS:
            allowed_schemes = {self.provider}
        if (
            parsed.scheme not in allowed_schemes
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(ord(char) < 33 for char in self.base_url)
        ):
            raise ValueError("Use an exact connector origin without credentials or paths")
        return self

    def permits(self, resource_type: str, resource_id: str) -> bool:
        return resource_id in self.allowed_resource_ids.get(resource_type, ())

    def require_resource(self, resource_type: str, resource_id: str) -> None:
        if not self.permits(resource_type, resource_id):
            raise ConnectorError("CONNECTOR_RESOURCE_FORBIDDEN")

    def permits_field(self, resource_type: str, field: str) -> bool:
        return field in self.allowed_fields.get(resource_type, ())

    def require_operation(self, operation_id: str) -> None:
        if operation_id not in self.allowed_operations:
            raise ConnectorError("CONNECTOR_OPERATION_FORBIDDEN")

    def binding_hash(self) -> str:
        return canonical_hash(self.model_dump(mode="json", exclude={"label", "credential_version"}))


class ConnectorConfiguration(BaseSettings):
    connectors_enabled: bool = False
    connector_policies: tuple[ConnectorPolicy, ...] = ()

    @field_validator("connector_policies")
    @classmethod
    def unique_policies(cls, values: tuple[ConnectorPolicy, ...]) -> tuple[ConnectorPolicy, ...]:
        if len(values) > 100 or len({value.id for value in values}) != len(values):
            raise ValueError("Use at most 100 distinct connector policies")
        return values
