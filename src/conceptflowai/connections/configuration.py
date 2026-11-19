"""Explicit operator account policies; no user-selected endpoints or secrets."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings

from conceptflowai.connections.source_types import ImapSourcePolicy, SourceLimits
from conceptflowai.workflows.documents import canonical_hash


class ImapConnectionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=100)
    workspace_id: UUID
    owner_user_id: UUID
    source: ImapSourcePolicy = Field(repr=False)
    credential_version: int = Field(default=1, strict=True, ge=1, le=2_147_483_647)
    daily_request_limit: int = Field(default=5000, strict=True, ge=1, le=10_000)
    max_messages_per_import: int = Field(default=5, strict=True, ge=1, le=5)
    max_import_bytes: int = Field(default=26_214_400, strict=True, ge=1, le=26_214_400)
    grant_max_days: int = Field(default=30, strict=True, ge=1, le=90)

    def binding_hash(self) -> str:
        # Rotating a secret for the same account does not swap accounts/resources.
        # Credential versions still fence already issued parent-side leases.
        return canonical_hash(
            {
                "provider": "imap",
                "id": self.id,
                "workspace_id": str(self.workspace_id),
                "owner_user_id": str(self.owner_user_id),
                "source": self.source.model_dump(mode="json", exclude={"credential"}),
                "daily_request_limit": self.daily_request_limit,
                "max_messages_per_import": self.max_messages_per_import,
                "max_import_bytes": self.max_import_bytes,
                "grant_max_days": self.grant_max_days,
            }
        )

    def source_limits(self) -> SourceLimits:
        return SourceLimits(
            max_attachment_bytes=self.max_import_bytes,
            max_total_attachment_bytes=self.max_import_bytes,
        )


class ConnectionConfiguration(BaseSettings):
    connections_enabled: bool = False
    connection_providers: tuple[ImapConnectionPolicy, ...] = ()
    connection_lease_seconds: int = Field(default=60, ge=10, le=60)
    connection_max_active_imports: int = Field(default=1, ge=1, le=5)

    @field_validator("connection_providers")
    @classmethod
    def unique_profiles(
        cls, policies: tuple[ImapConnectionPolicy, ...]
    ) -> tuple[ImapConnectionPolicy, ...]:
        if len(policies) > 100 or len({policy.id for policy in policies}) != len(policies):
            raise ValueError("Use at most100 distinct operator connection policy IDs")
        return policies
