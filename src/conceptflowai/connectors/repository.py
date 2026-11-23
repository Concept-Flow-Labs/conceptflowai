"""Owned connector grants and durable, approval-bound outbound effects.

The runtime can stage intents but cannot approve writes or access credentials.
The restricted broker sees only the selected node and its required binding.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from conceptflowai.connectors.catalog import catalog_hash, get_operation
from conceptflowai.connectors.configuration import DATABASE_PROVIDERS, ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.models import ConnectorConnection, ConnectorEffect
from conceptflowai.db import transaction
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.models import Run, RunStep
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded, canonical_hash

JsonObject = dict[str, Any]


class ConnectorRepositoryError(ConnectorError):
    def __init__(
        self, code: str, message: str = "Review the connector request.", status: int = 422
    ):
        super().__init__(code)
        self.message, self.status = message, status


@dataclass(frozen=True)
class ConnectionSpec:
    name: str
    policy_id: str
    credential_source: Literal["operator", "oauth"] = "operator"
    expires_at: datetime | None = None


@dataclass(frozen=True)
class ConnectionRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str
    provider: str
    policy_id: str
    policy_hash: str
    permissions: JsonObject
    scope_hash: str
    credential_source: str
    credential_version: int
    subject_hash: str | None
    state: str
    state_version: int
    revocation_generation: int
    daily_request_limit: int
    max_requests: int
    grant_max_days: int
    expires_at: datetime
    authorized_at: datetime | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class EffectRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    connection_id: UUID
    run_id: UUID
    step_id: UUID
    node_id: str
    operation_id: str
    operation_version: int
    effect_kind: str
    arguments: JsonObject = field(repr=False)
    output_schema: JsonObject
    result_pointer: str
    connection_version: int
    grant_generation: int
    scope_hash: str
    policy_hash: str
    catalog_hash: str
    broker_digest: str
    request_hash: str
    state: str
    state_version: int
    approved_at: datetime | None
    expires_at: datetime
    attempt_id: UUID | None
    dispatch_token: UUID | None
    dispatched_at: datetime | None
    result: Any = field(repr=False)
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class VaultRecord:
    connection_id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    provider: str
    ciphertext: bytes = field(repr=False)
    nonce: bytes = field(repr=False)
    key_id: str
    version: int
    expires_at: datetime | None


@dataclass(frozen=True)
class OAuthStateRecord:
    state_hash: str = field(repr=False)
    session_hash: str = field(repr=False)
    connection_id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    provider: str
    ciphertext: bytes = field(repr=False)
    nonce: bytes = field(repr=False)
    key_id: str
    expires_at: datetime


def _record[RecordT](row: Any, kind: type[RecordT]) -> RecordT:
    from dataclasses import fields

    return kind(**{item.name: copy.deepcopy(getattr(row, item.name)) for item in fields(kind)})  # type: ignore[arg-type]


def _now(session: Session) -> datetime:
    now = session.scalar(select(func.clock_timestamp()))
    assert isinstance(now, datetime)
    return now


def _builder(session: Session, user_id: UUID, workspace_id: UUID, *, edit: bool = True) -> None:
    role = session.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == workspace_id, Membership.user_id == user_id, User.active)
    )
    if role is None or not workspace_active(session, workspace_id):
        raise ConnectorRepositoryError("CONNECTOR_NOT_FOUND", "Connector was not found.", 404)
    if edit and role not in {"owner", "admin", "builder"}:
        raise ConnectorRepositoryError("CONNECTOR_FORBIDDEN", "A builder role is required.", 403)


def _key(value: str) -> None:
    if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) is None:
        raise ConnectorRepositoryError("CONNECTOR_KEY_INVALID")


def _hash(value: JsonObject) -> str:
    try:
        _bounded(value)
        return canonical_hash(value)
    except (ValueError, TypeError, RecursionError, WorkflowDocumentError):
        raise ConnectorRepositoryError("CONNECTOR_INPUT_INVALID") from None


def connection_scope(row: ConnectorConnection) -> JsonObject:
    return {
        "format": "connector-grant-v1",
        "connection_id": str(row.id),
        "workspace_id": str(row.workspace_id),
        "owner_user_id": str(row.owner_user_id),
        "provider": row.provider,
        "policy_id": row.policy_id,
        "policy_hash": row.policy_hash,
        "permissions": row.permissions,
        "credential_source": row.credential_source,
        "credential_version": row.credential_version,
        "expires_at": row.expires_at.astimezone(UTC).isoformat(),
        "daily_request_limit": row.daily_request_limit,
        "max_requests": row.max_requests,
    }


def effect_request_hash(
    *,
    operation_id: str,
    connection_id: UUID | str,
    connection_version: int,
    grant_generation: int,
    scope_hash: str,
    policy_hash: str,
    arguments: JsonObject,
    output_schema: JsonObject,
    result_pointer: str,
    catalog_digest: str,
    broker_digest: str,
) -> str:
    return _hash(
        {
            "format": "connector-effect-v1",
            "operation_id": operation_id,
            "operation_version": 1,
            "connection_id": str(connection_id),
            "connection_version": connection_version,
            "grant_generation": grant_generation,
            "scope_hash": scope_hash,
            "policy_hash": policy_hash,
            "arguments": arguments,
            "output_schema": output_schema,
            "result_pointer": result_pointer,
            "catalog_hash": catalog_digest,
            "broker_digest": broker_digest,
        }
    )


def validate_arguments(
    operation_id: str, arguments: JsonObject, connection: ConnectorConnection
) -> None:
    """Run the provider's bounded pure planner before asking for approval."""
    from importlib import import_module

    module = {
        "google_drive": "adapters.google",
        "google_sheets": "adapters.google",
        "onedrive": "adapters.microsoft",
        "sharepoint": "adapters.microsoft",
        "teams": "adapters.microsoft",
        "webhook": "adapters.http",
    }.get(connection.provider, "adapters." + connection.provider)
    policy = ConnectorPolicy.model_validate(
        {
            **connection.permissions,
            "id": connection.policy_id,
            "label": connection.name,
            "provider": connection.provider,
            "workspace_id": connection.workspace_id,
            "owner_user_id": connection.owner_user_id,
            "credential_ref": None,
            "credential_version": connection.credential_version,
        }
    )
    if connection.provider in DATABASE_PROVIDERS:
        from conceptflowai.connectors.database import validate_arguments as validate_database

        validate_database(operation_id, arguments, policy)
    else:
        import_module("conceptflowai.connectors." + module).plan(operation_id, arguments, policy)


def capture_bindings(
    session: Session,
    user_id: UUID,
    workspace_id: UUID,
    definition: JsonObject,
) -> list[JsonObject]:
    nodes = [n for n in definition.get("nodes", []) if n.get("type") == "connector.operation"]
    if not nodes:
        return []
    _builder(session, user_id, workspace_id)
    bindings = definition.get("connection_bindings", {})
    snapshots: list[JsonObject] = []
    for alias in sorted({node["config"]["connection_alias"] for node in nodes}):
        try:
            identity = UUID(bindings[alias])
        except (ValueError, KeyError, TypeError):
            raise ConnectorRepositoryError("CONNECTOR_BINDING_INVALID") from None
        row = session.scalar(
            select(ConnectorConnection).where(
                ConnectorConnection.id == identity,
                ConnectorConnection.workspace_id == workspace_id,
                ConnectorConnection.owner_user_id == user_id,
            )
        )
        if row is None or row.state != "ACTIVE" or row.expires_at <= _now(session):
            raise ConnectorRepositoryError("CONNECTOR_GRANT_UNAVAILABLE")
        if canonical_hash(connection_scope(row)) != row.scope_hash:
            raise ConnectorRepositoryError("CONNECTOR_SCOPE_CHANGED")
        used = [
            node["config"]["operation_id"]
            for node in nodes
            if node["config"]["connection_alias"] == alias
        ]
        if any(op not in row.permissions.get("allowed_operations", []) for op in used):
            raise ConnectorRepositoryError("CONNECTOR_OPERATION_FORBIDDEN")
        snapshots.append(
            {
                "alias": alias,
                "connection_id": str(row.id),
                "provider": row.provider,
                "connection_version": row.state_version,
                "grant_generation": row.revocation_generation,
                "scope_hash": row.scope_hash,
                "policy_hash": row.policy_hash,
            }
        )
    return snapshots


def prepare_connector_step(
    session: Session,
    run: Run,
    step: RunStep,
    kernel: ExecutionKernel,
    now: datetime,
) -> bool:
    """Stage one immutable intent before the runtime charges an attempt.

    The caller already holds run→step locks. Never acquire the workspace lock here.
    """
    node = next(n for n in run.definition["nodes"] if n["id"] == step.node_id)
    if node["type"] != "connector.operation":
        return True
    config = node["config"]
    operation = get_operation(config["operation_id"])
    if run.revision == 0 and operation.effect != "read":
        raise ConnectorRepositoryError("WORKFLOW_PREVIEW_READ_ONLY")
    snapshot = next(
        (s for s in run.connector_snapshots if s["alias"] == config["connection_alias"]), None
    )
    if snapshot is None:
        raise ConnectorRepositoryError("CONNECTOR_BINDING_INVALID")
    connection = session.scalar(
        select(ConnectorConnection).where(
            ConnectorConnection.id == UUID(snapshot["connection_id"]),
        )
    )
    if connection is None or connection.state != "ACTIVE" or connection.expires_at <= now:
        raise ConnectorRepositoryError("CONNECTOR_GRANT_UNAVAILABLE")
    if (
        connection.owner_user_id != run.initiator_user_id
        or connection.workspace_id != run.workspace_id
        or connection.scope_hash != snapshot["scope_hash"]
        or connection.policy_hash != snapshot["policy_hash"]
        or connection.state_version != snapshot["connection_version"]
        or connection.revocation_generation != snapshot["grant_generation"]
    ):
        raise ConnectorRepositoryError("CONNECTOR_SCOPE_CHANGED")
    _builder(session, run.initiator_user_id, run.workspace_id)
    prior = {
        s.node_id: s.output
        for s in session.scalars(
            select(RunStep).where(
                RunStep.run_id == run.id,
                RunStep.state == "SUCCEEDED",
                RunStep.ordinal < step.ordinal,
            )
        )
        if s.output is not None
    }
    arguments = kernel.resolve_node_inputs(
        run.definition, step.node_id, run.inputs, prior, run.binding_run_id or run.id
    )["value"]
    if not isinstance(arguments, dict):
        raise ConnectorRepositoryError("CONNECTOR_INPUT_INVALID")
    validate_arguments(operation.operation_id, arguments, connection)
    dependency = next(p for p in run.pinned_dependencies if p["type"] == "connector.operation")
    if dependency["asset_digests"].get("connector:catalog") != catalog_hash():
        raise ConnectorRepositoryError("CONNECTOR_CATALOG_CHANGED")
    values = {
        "operation_id": operation.operation_id,
        "connection_id": connection.id,
        "connection_version": connection.state_version,
        "grant_generation": connection.revocation_generation,
        "scope_hash": connection.scope_hash,
        "policy_hash": connection.policy_hash,
        "arguments": arguments,
        "output_schema": config["output_schema"],
        "result_pointer": config["result_pointer"],
        "catalog_digest": catalog_hash(),
        "broker_digest": dependency["asset_digests"]["connector:broker"],
    }
    request_hash = effect_request_hash(**values)
    effect = session.scalar(select(ConnectorEffect).where(ConnectorEffect.step_id == step.id))
    if effect is not None:
        if effect.request_hash != request_hash:
            raise ConnectorRepositoryError("CONNECTOR_REQUEST_CHANGED")
        if effect.state == "APPROVED" and effect.expires_at > now:
            return True
        if effect.state == "WAITING_APPROVAL" and effect.expires_at > now:
            step.state = "WAITING_APPROVAL"
            return False
        raise ConnectorRepositoryError("CONNECTOR_EFFECT_NOT_REPLAYABLE")
    effect = ConnectorEffect(
        id=uuid4(),
        workspace_id=run.workspace_id,
        owner_user_id=run.initiator_user_id,
        connection_id=connection.id,
        run_id=run.id,
        step_id=step.id,
        node_id=step.node_id,
        operation_id=operation.operation_id,
        operation_version=1,
        effect_kind=operation.effect,
        arguments=copy.deepcopy(arguments),
        output_schema=copy.deepcopy(config["output_schema"]),
        result_pointer=config["result_pointer"],
        connection_version=connection.state_version,
        grant_generation=connection.revocation_generation,
        scope_hash=connection.scope_hash,
        policy_hash=connection.policy_hash,
        catalog_hash=values["catalog_digest"],
        broker_digest=values["broker_digest"],
        request_hash=request_hash,
        state="WAITING_APPROVAL" if operation.requires_approval else "APPROVED",
        state_version=1,
        approved_at=None if operation.requires_approval else now,
        expires_at=min(run.expires_at, connection.expires_at, now + timedelta(minutes=15)),
        created_at=now,
        updated_at=now,
    )
    session.add(effect)
    if operation.requires_approval:
        from conceptflowai.runtime.repository import _event

        step.state = "WAITING_APPROVAL"
        run.state, run.state_version = "RUNNING", run.state_version + 1
        run.started_at = run.started_at or now
        _event(session, run, "connector.approval_required", step)
    session.flush()
    return not operation.requires_approval


def retire_connector_effects(
    session: Session,
    run: Run,
    state: str,
    code: str | None,
    now: datetime,
) -> None:
    """Retire intent authority without treating a dispatched write as replayable."""
    if run.connector_snapshots:
        session.flush()
        session.execute(
            text("SELECT connector_retire_effects(:run,:state,:code,:now)"),
            {"run": run.id, "state": state, "code": code, "now": now},
        )


class ConnectorRepository:
    def __init__(
        self,
        engine: Engine,
        policies: tuple[ConnectorPolicy, ...] = (),
        *,
        policy_hashes: dict[str, str] | None = None,
    ) -> None:
        self.engine, self.policies = engine, {p.id: p for p in policies}
        self.policy_hashes = dict(policy_hashes or {})
        if any(
            re.fullmatch(r"[0-9a-f]{64}", value) is None for value in self.policy_hashes.values()
        ):
            raise ValueError("Connector policy hashes require trusted SHA-256 digests")

    def list_connections(self, user_id: UUID, workspace_id: UUID) -> list[ConnectionRecord]:
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            _builder(session, user_id, workspace_id, edit=False)
            return [
                _record(row, ConnectionRecord)
                for row in session.scalars(
                    select(ConnectorConnection)
                    .where(
                        ConnectorConnection.workspace_id == workspace_id,
                        ConnectorConnection.owner_user_id == user_id,
                    )
                    .order_by(ConnectorConnection.created_at, ConnectorConnection.id)
                )
            ]

    def get_connection(
        self, user_id: UUID, workspace_id: UUID, connection_id: UUID
    ) -> ConnectionRecord | None:
        return next(
            (c for c in self.list_connections(user_id, workspace_id) if c.id == connection_id), None
        )

    def create_connection(
        self, user_id: UUID, workspace_id: UUID, spec: ConnectionSpec, idempotency_key: str
    ) -> ConnectionRecord:
        _key(idempotency_key)
        policy = self.policies.get(spec.policy_id)
        if policy is None or policy.workspace_id != workspace_id or policy.owner_user_id != user_id:
            raise ConnectorRepositoryError("CONNECTOR_POLICY_UNAVAILABLE")
        policy_hash = self.policy_hashes.get(policy.id, policy.binding_hash())
        if not isinstance(spec.name, str) or not 1 <= len(spec.name.strip()) <= 100:
            raise ConnectorRepositoryError("CONNECTOR_NAME_INVALID")
        if spec.credential_source not in {"operator", "oauth"} or (
            spec.credential_source == "oauth" and policy.auth_mode != "oauth2"
        ):
            raise ConnectorRepositoryError("CONNECTOR_AUTH_MODE_UNSUPPORTED")
        requested = _hash(
            {
                "name": spec.name.strip(),
                "policy_id": policy.id,
                "policy_hash": policy_hash,
                "credential_source": spec.credential_source,
                "expires_at": spec.expires_at.isoformat() if spec.expires_at else None,
            }
        )
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"connector-create:{workspace_id}:{user_id}:{idempotency_key}"},
            )
            _builder(session, user_id, workspace_id)
            old = session.scalar(
                select(ConnectorConnection).where(
                    ConnectorConnection.workspace_id == workspace_id,
                    ConnectorConnection.owner_user_id == user_id,
                    ConnectorConnection.idempotency_key == idempotency_key,
                )
            )
            if old:
                if old.request_hash != requested:
                    raise ConnectorRepositoryError("CONNECTOR_IDEMPOTENCY_CONFLICT", status=409)
                return _record(old, ConnectionRecord)
            now = _now(session)
            expiry = spec.expires_at or now + timedelta(days=policy.grant_max_days)
            if (
                expiry.tzinfo is None
                or expiry <= now
                or expiry > now + timedelta(days=policy.grant_max_days)
            ):
                raise ConnectorRepositoryError("CONNECTOR_EXPIRY_INVALID")
            permissions = policy.model_dump(
                mode="json",
                exclude={
                    "id",
                    "label",
                    "provider",
                    "workspace_id",
                    "owner_user_id",
                    "credential_ref",
                    "credential_version",
                },
            )
            import json

            if len(json.dumps(permissions, ensure_ascii=False).encode()) > 65_536:
                raise ConnectorRepositoryError("CONNECTOR_POLICY_TOO_LARGE")
            row = ConnectorConnection(
                id=uuid4(),
                workspace_id=workspace_id,
                owner_user_id=user_id,
                name=spec.name.strip(),
                provider=policy.provider,
                policy_id=policy.id,
                policy_hash=policy_hash,
                permissions=permissions,
                scope_hash="0" * 64,
                credential_source=spec.credential_source,
                credential_version=policy.credential_version,
                state="DRAFT",
                state_version=1,
                revocation_generation=1,
                daily_request_limit=policy.daily_request_limit,
                max_requests=policy.max_requests,
                grant_max_days=policy.grant_max_days,
                expires_at=expiry,
                idempotency_key=idempotency_key,
                request_hash=requested,
                created_at=now,
                updated_at=now,
            )
            row.scope_hash = canonical_hash(connection_scope(row))
            session.add(row)
            session.flush()
            return _record(row, ConnectionRecord)

    def transition_connection(
        self,
        user_id: UUID,
        workspace_id: UUID,
        connection_id: UUID,
        action: str,
        expected_version: int,
        idempotency_key: str,
        scope_hash: str,
    ) -> ConnectionRecord:
        _key(idempotency_key)
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            session.execute(
                text("SELECT connector_transition(:id,:action,:version,:key,:hash)"),
                {
                    "id": connection_id,
                    "action": action,
                    "version": expected_version,
                    "key": idempotency_key,
                    "hash": scope_hash,
                },
            )
            row = session.get(ConnectorConnection, connection_id)
            if row is None:
                raise ConnectorRepositoryError("CONNECTOR_NOT_FOUND", status=404)
            return _record(row, ConnectionRecord)

    def list_effects(
        self, user_id: UUID, workspace_id: UUID, run_id: UUID | None = None
    ) -> list[EffectRecord]:
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            _builder(session, user_id, workspace_id, edit=False)
            query = select(ConnectorEffect).where(
                ConnectorEffect.workspace_id == workspace_id,
                ConnectorEffect.owner_user_id == user_id,
            )
            if run_id:
                query = query.where(ConnectorEffect.run_id == run_id)
            return [
                _record(row, EffectRecord)
                for row in session.scalars(
                    query.order_by(ConnectorEffect.created_at, ConnectorEffect.id)
                )
            ]

    def decide_effect(
        self,
        user_id: UUID,
        workspace_id: UUID,
        effect_id: UUID,
        *,
        approve: bool,
        expected_version: int,
        request_hash: str,
        idempotency_key: str,
    ) -> EffectRecord:
        _key(idempotency_key)
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            session.execute(
                text("SELECT connector_decide(:id,:approve,:version,:hash,:key)"),
                {
                    "id": effect_id,
                    "approve": approve,
                    "version": expected_version,
                    "hash": request_hash,
                    "key": idempotency_key,
                },
            )
            row = session.get(ConnectorEffect, effect_id)
            if row is None:
                raise ConnectorRepositoryError("CONNECTOR_NOT_FOUND", status=404)
            return _record(row, EffectRecord)

    capture_bindings = staticmethod(capture_bindings)
    prepare_connector_step = staticmethod(prepare_connector_step)


def _json_call(session: Session, name: str, values: dict[str, Any]) -> JsonObject:
    if not re.fullmatch(r"connector_[a-z_]+", name):
        raise ValueError("Invalid connector function")
    placeholders = ",".join(
        "CAST(:result AS jsonb)" if key == "result" else ":" + key for key in values
    )
    result = session.scalar(text(f"SELECT {name}({placeholders})"), values)
    if not isinstance(result, dict):
        raise ConnectorRepositoryError("CONNECTOR_AUTHORITY_UNAVAILABLE")
    return result


class ConnectorBrokerRepository:
    """Only this repository is constructed with the restricted broker login."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def authorize_effect(self, effect_id: UUID, attempt_id: UUID, lease_token: UUID) -> JsonObject:
        with transaction(self.engine) as session:
            return _json_call(
                session,
                "connector_broker_context",
                {"effect": effect_id, "attempt": attempt_id, "lease": lease_token},
            )

    def mark_dispatch(
        self, effect_id: UUID, attempt_id: UUID, lease_token: UUID, dispatch_token: UUID
    ) -> JsonObject:
        with transaction(self.engine) as session:
            return _json_call(
                session,
                "connector_broker_dispatch",
                {
                    "effect": effect_id,
                    "attempt": attempt_id,
                    "lease": lease_token,
                    "dispatch": dispatch_token,
                },
            )

    def settle_effect(
        self,
        effect_id: UUID,
        attempt_id: UUID,
        lease_token: UUID,
        dispatch_token: UUID,
        state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"],
        result: Any = None,
        error_code: str | None = None,
    ) -> JsonObject:
        import json

        _bounded(result)
        with transaction(self.engine) as session:
            return _json_call(
                session,
                "connector_broker_settle",
                {
                    "effect": effect_id,
                    "attempt": attempt_id,
                    "lease": lease_token,
                    "dispatch": dispatch_token,
                    "state": state,
                    "result": json.dumps(result, allow_nan=False),
                    "error": error_code,
                },
            )

    def authorize_connection(
        self,
        connection_id: UUID,
        *,
        owner_user_id: UUID | None = None,
        workspace_id: UUID | None = None,
        session_hash: str | None = None,
        allow_draft: bool = False,
    ) -> JsonObject:
        with transaction(self.engine) as session:
            return _json_call(
                session,
                "connector_broker_connection",
                {
                    "connection": connection_id,
                    "owner": owner_user_id,
                    "workspace": workspace_id,
                    "session": session_hash,
                    "draft": allow_draft,
                },
            )

    @contextmanager
    def credential_lock(self, connection_id: UUID) -> Iterator[None]:
        with self.engine.connect() as connection:
            key = f"connector-credential:{connection_id}"
            connection.execute(
                text("SELECT pg_advisory_lock(hashtextextended(:key,0))"), {"key": key}
            )
            connection.commit()
            try:
                yield
            finally:
                connection.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), {"key": key}
                )
                connection.commit()

    def load_credential(self, connection_id: UUID) -> VaultRecord | None:
        with transaction(self.engine) as session:
            row = session.scalar(text("SELECT connector_vault_load(:id)"), {"id": connection_id})
            return _vault_record(row) if row is not None else None

    def save_credential(
        self,
        connection_id: UUID,
        *,
        ciphertext: bytes,
        nonce: bytes,
        key_id: str,
        expected_version: int | None,
        expires_at: datetime | None = None,
    ) -> VaultRecord:
        with transaction(self.engine) as session:
            row = _json_call(
                session,
                "connector_vault_save",
                {
                    "id": connection_id,
                    "cipher": ciphertext,
                    "nonce": nonce,
                    "key": key_id,
                    "version": expected_version,
                    "expiry": expires_at,
                },
            )
            return _vault_record(row)

    def delete_credential(self, connection_id: UUID, expected_version: int | None = None) -> None:
        with transaction(self.engine) as session:
            session.execute(
                text("SELECT connector_vault_delete(:id,:version)"),
                {"id": connection_id, "version": expected_version},
            )

    def create_oauth_state(
        self,
        state_hash: str,
        session_hash: str,
        connection_id: UUID,
        *,
        ciphertext: bytes,
        nonce: bytes,
        key_id: str,
        expires_at: datetime,
    ) -> None:
        with transaction(self.engine) as session:
            session.execute(
                text(
                    "SELECT connector_oauth_create(:state,:session,:id,:cipher,:nonce,:key,:expiry)"
                ),
                {
                    "state": state_hash,
                    "session": session_hash,
                    "id": connection_id,
                    "cipher": ciphertext,
                    "nonce": nonce,
                    "key": key_id,
                    "expiry": expires_at,
                },
            )

    def consume_oauth_state(
        self, state_hash: str, session_hash: str, user_id: UUID, connection_id: UUID
    ) -> OAuthStateRecord:
        with transaction(self.engine) as session:
            row = _json_call(
                session,
                "connector_oauth_consume",
                {
                    "state": state_hash,
                    "session": session_hash,
                    "user": user_id,
                    "id": connection_id,
                },
            )
            return OAuthStateRecord(
                state_hash=row["state_hash"],
                session_hash=row["session_hash"],
                connection_id=UUID(row["connection_id"]),
                workspace_id=UUID(row["workspace_id"]),
                owner_user_id=UUID(row["owner_user_id"]),
                provider=row["provider"],
                ciphertext=bytes.fromhex(row["ciphertext"]),
                nonce=bytes.fromhex(row["nonce"]),
                key_id=row["key_id"],
                expires_at=datetime.fromisoformat(row["expires_at"]),
            )

    def oauth_state_context(
        self, state_hash: str, session_hash: str, owner_user_id: UUID
    ) -> JsonObject:
        with transaction(self.engine) as session:
            return _json_call(
                session,
                "connector_oauth_context",
                {
                    "state": state_hash,
                    "session": session_hash,
                    "owner": owner_user_id,
                },
            )


def _vault_record(row: JsonObject) -> VaultRecord:
    return VaultRecord(
        connection_id=UUID(row["connection_id"]),
        workspace_id=UUID(row["workspace_id"]),
        owner_user_id=UUID(row["owner_user_id"]),
        provider=row["provider"],
        ciphertext=bytes.fromhex(row["ciphertext"]),
        nonce=bytes.fromhex(row["nonce"]),
        key_id=row["key_id"],
        version=row["version"],
        expires_at=datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None,
    )
