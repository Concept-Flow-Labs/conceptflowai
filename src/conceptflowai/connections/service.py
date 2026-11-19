"""Translate bounded user intent into explicit operator-scoped source grants."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from conceptflowai.config import Settings
from conceptflowai.connections.configuration import ImapConnectionPolicy
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.repository import (
    ConnectionInputError,
    ConnectionNotFoundError,
    ConnectionRecord,
    ConnectionSpec,
    ConnectionsRepository,
    ImportJobRecord,
    ImportLimits,
    PolicyPin,
    _poll_cadence,
)
from conceptflowai.workflows.service import command_hash


class ConnectionServiceError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    name: str = Field(min_length=1, max_length=100)
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    collection_id: UUID = Field(strict=False)
    collection_policy_version: int = Field(ge=1, le=2_147_483_647)
    collection_policy_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_mode: Literal["new_only", "existing"] = "new_only"
    grant_days: int = Field(default=30, ge=1, le=90)
    replaces_connection_id: UUID | None = Field(default=None, strict=False)
    poll_every_minutes: int | None = Field(default=None, ge=5, le=1440)


class ConnectionActivation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    retry_of_job_id: UUID | None = Field(default=None, strict=False)


def policy_pin(policy: ImapConnectionPolicy) -> PolicyPin:
    return PolicyPin(
        policy.id,
        policy.binding_hash(),
        ImapSource(policy.source).source_identity,
        policy.credential_version,
        policy.daily_request_limit,
        policy.max_messages_per_import,
        policy.max_import_bytes,
        policy.grant_max_days,
        policy.source_limits().max_requests,
    )


class ConnectionsService:
    def __init__(self, settings: Settings, repository: ConnectionsRepository) -> None:
        self.settings, self.repository = settings, repository
        self.limits = ImportLimits(
            max_active_imports=settings.connection_max_active_imports,
            max_items_per_collection=min(settings.input_collection_max_items, 1000),
            upload_ttl_seconds=min(settings.artifact_upload_ttl_seconds, 300),
            artifact_retention_seconds=settings.artifact_retention_days * 86_400,
        )

    def enabled(self) -> None:
        if not self.settings.connections_enabled:
            raise ConnectionServiceError(
                "CONNECTIONS_DISABLED", "Connection imports are not configured.", 503
            )

    def policies(self, user_id: UUID, workspace_id: UUID) -> tuple[ImapConnectionPolicy, ...]:
        # A repository read establishes current membership and workspace lifecycle.
        self.repository.list(user_id, workspace_id, 1)
        if not self.settings.connections_enabled:
            return ()
        return tuple(
            policy
            for policy in self.settings.connection_providers
            if policy.owner_user_id == user_id and policy.workspace_id == workspace_id
        )

    def _policy(self, user_id: UUID, workspace_id: UUID, policy_id: str) -> ImapConnectionPolicy:
        self.enabled()
        for policy in self.settings.connection_providers:
            if (
                policy.id == policy_id
                and policy.owner_user_id == user_id
                and policy.workspace_id == workspace_id
            ):
                return policy
        raise ConnectionNotFoundError

    def create(
        self, user_id: UUID, workspace_id: UUID, request: ConnectionRequest, key: str
    ) -> ConnectionRecord:
        policy = self._policy(user_id, workspace_id, request.policy_id)
        if request.grant_days > policy.grant_max_days:
            raise ConnectionInputError
        pin = policy_pin(policy)
        _poll_cadence(pin, request.poll_every_minutes)
        hashed = request.model_dump(mode="json")
        if request.poll_every_minutes is None:
            hashed.pop("poll_every_minutes")
        return self.repository.create(
            user_id,
            workspace_id,
            ConnectionSpec(
                request.name,
                request.collection_id,
                request.collection_policy_version,
                request.collection_policy_hash,
                pin,
                request.start_mode,
                request.grant_days,
                request.replaces_connection_id,
                request.poll_every_minutes,
            ),
            key,
            command_hash(hashed),
            self.limits,
        )

    def activate(
        self, user_id: UUID, connection_id: UUID, version: int, request: ConnectionActivation
    ) -> ConnectionRecord:
        row = self.repository.get(user_id, connection_id)
        policy = self._policy(user_id, row.workspace_id, row.policy_id)
        return self.repository.activate(
            user_id, connection_id, version, request.scope_hash, policy_pin(policy)
        )

    def import_files(
        self, user_id: UUID, connection_id: UUID, version: int, request: ImportRequest, key: str
    ) -> ImportJobRecord:
        row = self.repository.get(user_id, connection_id)
        policy = self._policy(user_id, row.workspace_id, row.policy_id)
        if (
            row.policy_hash != policy.binding_hash()
            or row.credential_version != policy.credential_version
        ):
            raise ConnectionServiceError(
                "CONNECTION_POLICY_CHANGED",
                "Review a new grant for the current operator policy.",
                409,
            )
        return self.repository.queue_import(
            user_id,
            connection_id,
            version,
            key,
            command_hash({"connection_id": str(connection_id), **request.model_dump(mode="json")}),
            retry_of_job_id=request.retry_of_job_id,
            limits=self.limits,
        )
