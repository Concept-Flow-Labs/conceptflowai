"""Pure grant snapshots and effect preparation; no database/provider IO."""

import copy
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from conceptflowai.connectors import repository
from conceptflowai.connectors.catalog import catalog_hash, get_operation
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.models import ConnectorConnection, ConnectorEffect
from conceptflowai.connectors.repository import (
    ConnectionSpec,
    ConnectorRepository,
    ConnectorRepositoryError,
    OAuthStateRecord,
    VaultRecord,
    capture_bindings,
    connection_scope,
    effect_request_hash,
    prepare_connector_step,
    validate_arguments,
)
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.models import Run, RunStep
from conceptflowai.workflows.documents import canonical_hash

NOW = datetime(2026, 11, 20, tzinfo=UTC)


def connection() -> ConnectorConnection:
    workspace, owner = uuid4(), uuid4()
    policy = ConnectorPolicy(
        id="slack_test",
        label="Slack",
        provider="slack",
        workspace_id=workspace,
        owner_user_id=owner,
        base_url="https://slack.com",
        allowed_operations=("slack.messages.create", "slack.conversations.info"),
        allowed_resource_ids={"channels": ("C12345",)},
        scopes=("chat:write", "channels:read"),
        token_kind="bot",
    )
    row = ConnectorConnection(
        id=uuid4(),
        workspace_id=workspace,
        owner_user_id=owner,
        name="Slack",
        provider=policy.provider,
        policy_id=policy.id,
        policy_hash=policy.binding_hash(),
        permissions=policy.model_dump(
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
        ),
        credential_source="operator",
        credential_version=1,
        state="ACTIVE",
        state_version=2,
        revocation_generation=2,
        daily_request_limit=5000,
        max_requests=2,
        grant_max_days=30,
        expires_at=NOW + timedelta(days=1),
        created_at=NOW,
        updated_at=NOW,
    )
    row.scope_hash = canonical_hash(connection_scope(row))
    return row


class FakeSession:
    def __init__(self, row: ConnectorConnection, effect: ConnectorEffect | None = None):
        self.row, self.effect = row, effect
        self.added: list[Any] = []

    def scalar(self, query: Any) -> Any:
        entity = query.column_descriptions[0]["entity"]
        return self.row if entity is ConnectorConnection else self.effect

    def scalars(self, query: Any) -> list[Any]:
        return []

    def add(self, row: Any) -> None:
        self.added.append(row)

    def flush(self) -> None:
        pass


class FakeKernel:
    def resolve_node_inputs(self, *args: Any) -> dict[str, Any]:
        return {"value": {"channel_id": "C12345", "text": "Approved text"}}


@pytest.fixture
def grant(monkeypatch: pytest.MonkeyPatch) -> ConnectorConnection:
    monkeypatch.setattr(repository, "_builder", lambda *args, **kwargs: None)
    monkeypatch.setattr(repository, "_now", lambda session: NOW)
    monkeypatch.setattr("conceptflowai.runtime.repository._event", lambda *args, **kwargs: None)
    return connection()


def state(grant: ConnectorConnection) -> tuple[Run, RunStep]:
    operation = get_operation("slack.messages.create")
    node = {
        "id": "send",
        "type": "connector.operation",
        "type_version": "1.0.0",
        "config": {
            "operation_id": operation.id,
            "connection_alias": "slack",
            "input_schema": operation.default_input_schema,
            "output_schema": operation.output_schema,
            "result_pointer": "",
        },
        "inputs": {
            "value": {
                "source": "literal",
                "value": {"channel_id": "C12345", "text": "Approved text"},
            }
        },
    }
    snapshot = {
        "alias": "slack",
        "connection_id": str(grant.id),
        "connection_version": grant.state_version,
        "grant_generation": grant.revocation_generation,
        "scope_hash": grant.scope_hash,
        "policy_hash": grant.policy_hash,
    }
    run = Run(
        id=uuid4(),
        workspace_id=grant.workspace_id,
        initiator_user_id=grant.owner_user_id,
        definition={"nodes": [node], "connection_bindings": {"slack": str(grant.id)}},
        inputs={},
        pinned_dependencies=[
            {
                "type": "connector.operation",
                "asset_digests": {
                    "connector:broker": "b" * 64,
                    "connector:catalog": catalog_hash(),
                },
            }
        ],
        connector_snapshots=[snapshot],
        state="QUEUED",
        state_version=1,
        expires_at=NOW + timedelta(hours=1),
    )
    step = RunStep(
        id=uuid4(),
        workspace_id=grant.workspace_id,
        run_id=run.id,
        node_id="send",
        ordinal=0,
        state="READY",
        attempts=0,
        wake_version=1,
    )
    return run, step


def test_capture_only_used_aliases_and_no_credential_metadata(grant: ConnectorConnection) -> None:
    run, _ = state(grant)
    snapshots = capture_bindings(
        cast(Session, FakeSession(grant)), grant.owner_user_id, grant.workspace_id, run.definition
    )
    assert snapshots[0]["connection_id"] == str(grant.id)
    assert set(snapshots[0]) == {
        "alias",
        "connection_id",
        "provider",
        "connection_version",
        "grant_generation",
        "scope_hash",
        "policy_hash",
    }


@pytest.mark.parametrize("change", ["state", "expired", "scope", "operation"])
def test_capture_rejects_stale_or_unauthorized_grant(
    grant: ConnectorConnection, change: str
) -> None:
    run, _ = state(grant)
    if change == "state":
        grant.state = "PAUSED"
    elif change == "expired":
        grant.expires_at = NOW
    elif change == "scope":
        grant.scope_hash = "0" * 64
    else:
        grant.permissions["allowed_operations"] = []
        grant.scope_hash = canonical_hash(connection_scope(grant))
    with pytest.raises(ConnectorError):
        capture_bindings(
            cast(Session, FakeSession(grant)),
            grant.owner_user_id,
            grant.workspace_id,
            run.definition,
        )


def test_write_staged_before_attempt_with_exact_reviewed_payload(
    grant: ConnectorConnection,
) -> None:
    run, step = state(grant)
    session = FakeSession(grant)
    ready = prepare_connector_step(
        cast(Session, session), run, step, cast(ExecutionKernel, FakeKernel()), NOW
    )
    assert not ready and step.state == "WAITING_APPROVAL" and step.attempts == 0
    assert run.state == "RUNNING" and run.started_at == NOW
    effect = session.added[0]
    assert effect.arguments == {"channel_id": "C12345", "text": "Approved text"}
    assert effect.state == "WAITING_APPROVAL" and effect.approved_at is None
    assert effect.broker_digest == "b" * 64


def test_read_staged_approved_without_user_prompt(grant: ConnectorConnection) -> None:
    run, step = state(grant)
    operation = get_operation("slack.conversations.info")
    run.definition["nodes"][0]["config"]["operation_id"] = operation.id
    run.definition["nodes"][0]["config"]["output_schema"] = operation.output_schema

    class ReadKernel:
        def resolve_node_inputs(self, *args: Any) -> dict[str, Any]:
            return {"value": {"channel_id": "C12345"}}

    session = FakeSession(grant)
    assert prepare_connector_step(
        cast(Session, session), run, step, cast(ExecutionKernel, ReadKernel()), NOW
    )
    assert step.state == "READY" and step.attempts == 0
    assert session.added[0].state == "APPROVED"


@pytest.mark.parametrize(
    "change", ["version", "generation", "scope", "owner", "workspace", "paused"]
)
def test_prepare_fences_current_grant(grant: ConnectorConnection, change: str) -> None:
    run, step = state(grant)
    if change == "version":
        grant.state_version += 1
    elif change == "generation":
        grant.revocation_generation += 1
    elif change == "scope":
        grant.scope_hash = "0" * 64
    elif change == "owner":
        grant.owner_user_id = uuid4()
    elif change == "workspace":
        grant.workspace_id = uuid4()
    else:
        grant.state = "PAUSED"
    session = FakeSession(grant)
    with pytest.raises(ConnectorError):
        prepare_connector_step(
            cast(Session, session), run, step, cast(ExecutionKernel, FakeKernel()), NOW
        )
    assert step.attempts == 0 and not session.added


@pytest.mark.parametrize(
    "target", ["APPROVED", "DENIED", "DISPATCHED", "UNKNOWN", "WAITING_APPROVAL"]
)
def test_existing_effect_is_never_recreated_or_redispatched(
    grant: ConnectorConnection, target: str
) -> None:
    run, step = state(grant)
    original = FakeSession(grant)
    prepare_connector_step(
        cast(Session, original), run, step, cast(ExecutionKernel, FakeKernel()), NOW
    )
    effect = original.added[0]
    effect.state = target
    step.state = "READY"
    session = FakeSession(grant, effect)
    if target in {"APPROVED", "WAITING_APPROVAL"}:
        assert prepare_connector_step(
            cast(Session, session), run, step, cast(ExecutionKernel, FakeKernel()), NOW
        ) is (target == "APPROVED")
    else:
        with pytest.raises(ConnectorRepositoryError):
            prepare_connector_step(
                cast(Session, session), run, step, cast(ExecutionKernel, FakeKernel()), NOW
            )
    assert not session.added and step.attempts == 0


def test_adapter_rejects_unapproved_channel_before_prompt(grant: ConnectorConnection) -> None:
    with pytest.raises(ConnectorError):
        validate_arguments("slack.messages.create", {"channel_id": "C99999", "text": "no"}, grant)


def test_effect_hash_covers_projection_scope_payload_and_pins(grant: ConnectorConnection) -> None:
    values = {
        "operation_id": "slack.messages.create",
        "connection_id": grant.id,
        "connection_version": 2,
        "grant_generation": 2,
        "scope_hash": grant.scope_hash,
        "policy_hash": grant.policy_hash,
        "arguments": {"text": "one"},
        "output_schema": {"type": "string"},
        "result_pointer": "",
        "catalog_digest": "a" * 64,
        "broker_digest": "b" * 64,
    }
    baseline = effect_request_hash(**values)  # type: ignore[arg-type]
    for key, value in {
        "arguments": {"text": "two"},
        "connection_version": 3,
        "grant_generation": 3,
        "output_schema": {"type": "integer"},
        "result_pointer": "/id",
        "catalog_digest": "c" * 64,
        "broker_digest": "d" * 64,
    }.items():
        changed = copy.deepcopy(values)
        changed[key] = value
        assert effect_request_hash(**changed) != baseline  # type: ignore[arg-type]


def test_vault_dto_repr_hides_ciphertext_and_state_hash() -> None:
    scope = {
        "connection_id": uuid4(),
        "workspace_id": uuid4(),
        "owner_user_id": uuid4(),
        "provider": "slack",
        "ciphertext": b"private-value",
        "nonce": b"private-nonce",
        "key_id": "primary",
        "expires_at": NOW,
    }
    vault = VaultRecord(**scope, version=1)  # type: ignore[arg-type]
    state_row = OAuthStateRecord(**scope, state_hash="hidden-state", session_hash="hidden-session")  # type: ignore[arg-type]
    assert "private" not in repr(vault) and "hidden" not in repr(state_row)


def test_empty_workflow_does_not_require_connector_authority() -> None:
    assert capture_bindings(cast(Session, None), uuid4(), uuid4(), {"nodes": []}) == []


def test_unknown_policy_is_rejected_before_database_access() -> None:
    repo = ConnectorRepository(cast(Any, None))
    with pytest.raises(ConnectorRepositoryError) as error:
        repo.create_connection(uuid4(), uuid4(), ConnectionSpec("name", "missing"), "create")
    assert error.value.code == "CONNECTOR_POLICY_UNAVAILABLE"


@pytest.mark.parametrize("key", ["", "secret\nkey", "a" * 129, "key with spaces"])
def test_invalid_command_key_is_rejected_before_database_access(key: str) -> None:
    repo = ConnectorRepository(cast(Any, None))
    with pytest.raises(ConnectorRepositoryError) as error:
        repo.create_connection(UUID(int=1), UUID(int=2), ConnectionSpec("name", "missing"), key)
    assert error.value.code == "CONNECTOR_KEY_INVALID"
