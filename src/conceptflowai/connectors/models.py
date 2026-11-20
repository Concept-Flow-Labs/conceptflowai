"""Credential-free account grants, immutable effect intents and private ciphertext."""

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from conceptflowai.tenancy.models import Base


class ConnectorConnection(Base):
    __tablename__ = "connector_connections"
    __table_args__ = (
        UniqueConstraint("workspace_id", "owner_user_id", "id", name="uq_connector_owner"),
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_connector_create"
        ),
        CheckConstraint(
            "state IN ('DRAFT','ACTIVE','PAUSED','REVOKED','NEEDS_AUTH') AND "
            "state_version>0 AND revocation_generation>0 AND credential_version>0",
            name="ck_connector_state",
        ),
        CheckConstraint(
            "policy_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND "
            "request_hash ~ '^[0-9a-f]{64}$' AND policy_id ~ '^[a-z][a-z0-9_-]{0,63}$'",
            name="ck_connector_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(permissions)='object' AND octet_length(permissions::text)<=65536 "
            "AND char_length(name) BETWEEN 1 AND 100 AND "
            "credential_source IN ('operator','oauth') AND "
            "(subject_hash IS NULL OR subject_hash ~ '^[0-9a-f]{64}$')",
            name="ck_connector_permissions",
        ),
        CheckConstraint(
            "grant_max_days BETWEEN 1 AND 90 AND daily_request_limit BETWEEN 1 AND 10000 "
            "AND max_requests BETWEEN 1 AND 3 AND expires_at>created_at AND "
            "expires_at<=created_at+grant_max_days*interval '24 hours' AND "
            "(state<>'ACTIVE' OR authorized_at IS NOT NULL)",
            name="ck_connector_limits",
        ),
        Index("ix_connector_owner_list", "workspace_id", "owner_user_id", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(32))
    policy_id: Mapped[str] = mapped_column(String(64))
    policy_hash: Mapped[str] = mapped_column(String(64))
    permissions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    scope_hash: Mapped[str] = mapped_column(String(64))
    credential_source: Mapped[str] = mapped_column(String(16))
    credential_version: Mapped[int] = mapped_column(Integer)
    subject_hash: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="DRAFT")
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    revocation_generation: Mapped[int] = mapped_column(Integer, default=1)
    daily_request_limit: Mapped[int] = mapped_column(Integer)
    max_requests: Mapped[int] = mapped_column(Integer)
    grant_max_days: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConnectorEffect(Base):
    __tablename__ = "connector_effects"
    __table_args__ = (
        UniqueConstraint("step_id", name="uq_connector_effect_step"),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id", "connection_id"],
            [
                "connector_connections.workspace_id",
                "connector_connections.owner_user_id",
                "connector_connections.id",
            ],
            name="fk_connector_effect_connection",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "run_id", "step_id"],
            ["run_steps.workspace_id", "run_steps.run_id", "run_steps.id"],
            name="fk_connector_effect_step",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "state IN ('WAITING_APPROVAL','APPROVED','DISPATCHED','SUCCEEDED','FAILED',"
            "'UNKNOWN','DENIED','CANCELLED','EXPIRED') AND state_version>0 AND "
            "connection_version>0 AND grant_generation>0 AND operation_version=1 AND "
            "effect_kind IN ('read','write')",
            name="ck_connector_effect_state",
        ),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$' AND scope_hash ~ '^[0-9a-f]{64}$' AND "
            "policy_hash ~ '^[0-9a-f]{64}$' AND catalog_hash ~ '^[0-9a-f]{64}$' AND "
            "broker_digest ~ '^[0-9a-f]{64}$' AND jsonb_typeof(arguments)='object' AND "
            "octet_length(arguments::text)<=262144 AND jsonb_typeof(output_schema)='object' "
            "AND octet_length(output_schema::text)<=65536 AND "
            "(result IS NULL OR octet_length(result::text)<=262144)",
            name="ck_connector_effect_payload",
        ),
        CheckConstraint(
            "expires_at>created_at AND (state NOT IN ('DISPATCHED','SUCCEEDED','UNKNOWN') "
            "OR (dispatch_token IS NOT NULL AND dispatched_at IS NOT NULL)) AND "
            "(state<>'APPROVED' OR approved_at IS NOT NULL)",
            name="ck_connector_effect_authority",
        ),
        Index("ix_connector_effect_owner", "workspace_id", "owner_user_id", "state", "id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    connection_id: Mapped[UUID] = mapped_column(Uuid)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    step_id: Mapped[UUID] = mapped_column(Uuid)
    node_id: Mapped[str] = mapped_column(String(100))
    operation_id: Mapped[str] = mapped_column(String(128))
    operation_version: Mapped[int] = mapped_column(Integer, default=1)
    effect_kind: Mapped[str] = mapped_column(String(8))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    output_schema: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result_pointer: Mapped[str] = mapped_column(String(4096))
    connection_version: Mapped[int] = mapped_column(Integer)
    grant_generation: Mapped[int] = mapped_column(Integer)
    scope_hash: Mapped[str] = mapped_column(String(64))
    policy_hash: Mapped[str] = mapped_column(String(64))
    catalog_hash: Mapped[str] = mapped_column(String(64))
    broker_digest: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(20))
    state_version: Mapped[int] = mapped_column(Integer, default=1)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempt_id: Mapped[UUID | None] = mapped_column(Uuid)
    dispatch_token: Mapped[UUID | None] = mapped_column(Uuid)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConnectorCommand(Base):
    __tablename__ = "connector_commands"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "owner_user_id", "idempotency_key", name="uq_connector_command"
        ),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$' AND jsonb_typeof(result)='object' AND "
            "octet_length(result::text)<=16384",
            name="ck_connector_command_result",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    owner_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    target_id: Mapped[UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(24))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConnectorQuota(Base):
    __tablename__ = "connector_quotas"
    __table_args__ = (CheckConstraint("requests BETWEEN 0 AND 10000", name="ck_connector_quota"),)
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("connector_connections.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    requests: Mapped[int] = mapped_column(Integer)


class ConnectorCredential(Base):
    __tablename__ = "connector_credentials"
    __table_args__ = (
        CheckConstraint(
            "octet_length(ciphertext) BETWEEN 16 AND 65536 AND octet_length(nonce)=12 "
            "AND key_id ~ '^[A-Za-z0-9._-]{1,64}$' AND version>0",
            name="ck_connector_credential_ciphertext",
        ),
    )
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("connector_connections.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    provider: Mapped[str] = mapped_column(String(32))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[bytes] = mapped_column(LargeBinary)
    key_id: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConnectorOAuthState(Base):
    __tablename__ = "connector_oauth_states"
    __table_args__ = (
        CheckConstraint(
            "state_hash ~ '^[0-9a-f]{64}$' AND octet_length(ciphertext) BETWEEN 16 AND 65536 "
            "AND octet_length(nonce)=12 AND key_id ~ '^[A-Za-z0-9._-]{1,64}$' AND "
            "expires_at>created_at AND expires_at<=created_at+interval '10 minutes'",
            name="ck_connector_oauth_state",
        ),
        Index("ix_connector_oauth_expiry", "expires_at"),
    )
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_hash: Mapped[str] = mapped_column(
        ForeignKey("auth_sessions.token_hash", ondelete="CASCADE")
    )
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("connector_connections.id", ondelete="CASCADE")
    )
    workspace_id: Mapped[UUID] = mapped_column(Uuid)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid)
    provider: Mapped[str] = mapped_column(String(32))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[bytes] = mapped_column(LargeBinary)
    key_id: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
