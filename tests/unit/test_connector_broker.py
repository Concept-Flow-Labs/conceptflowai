"""Credential boundary, immutable intents, dispatch ledger and local socket tests."""

import base64
import copy
import importlib.metadata
import json
import socket
import ssl
import stat
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from conceptflowai.connectors import broker as module
from conceptflowai.connectors.broker import (
    BrokerSettings,
    ConnectorBroker,
    ConnectorServer,
    _effect_hash,
)
from conceptflowai.connectors.catalog import OperationDefinition, catalog_hash, get_operation
from conceptflowai.connectors.client import ConnectorClient
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError, RequestPlan, Response
from conceptflowai.connectors.repository import effect_request_hash
from tests.unit.test_connector_vault import SESSION

DIGEST = "d" * 64


class Authority:
    def __init__(self, context: dict[str, Any]) -> None:
        self.context = context
        self.events: list[str] = []
        self.settled: dict[str, Any] | None = None
        self.dispatched = False

    def authorize_effect(
        self, effect_id: UUID, attempt_id: UUID, lease_token: UUID
    ) -> dict[str, Any]:
        self.events.append("authorize")
        if self.dispatched:
            raise ConnectorError("CONNECTOR_EFFECT_NOT_REPLAYABLE")
        return copy.deepcopy(self.context)

    def mark_dispatch(
        self, effect_id: UUID, attempt_id: UUID, lease_token: UUID, dispatch_token: UUID
    ) -> dict[str, Any]:
        self.events.append("dispatch")
        if self.dispatched:
            raise ConnectorError("CONNECTOR_EFFECT_NOT_REPLAYABLE")
        self.dispatched = True
        return copy.deepcopy(self.context)

    def settle_effect(
        self,
        effect_id: UUID,
        attempt_id: UUID,
        lease_token: UUID,
        dispatch_token: UUID,
        state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"],
        result: Any = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        self.events.append("settle:" + state)
        self.settled = {"state": state, "result": result, "error_code": error_code}
        return self.settled

    def authorize_connection(self, connection_id: UUID, **kwargs: Any) -> dict[str, Any]:
        self.events.append("connection")
        assert kwargs.get("session_hash") == SESSION
        return copy.deepcopy(self.context["connection"])

    def oauth_state_context(
        self, state_hash: str, session_hash: str, owner_user_id: UUID
    ) -> dict[str, Any]:
        assert session_hash == SESSION
        connection = self.context["connection"]
        return {"id": connection["id"], "workspace_id": connection["workspace_id"]}

    @contextmanager
    def credential_lock(self, connection_id: Any) -> Iterator[None]:
        yield


class Transport:
    def __init__(self, authority: Authority, response: Any) -> None:
        self.authority, self.response = authority, response
        self.calls: list[dict[str, Any]] = []

    def execute(self, plan: RequestPlan, policy: ConnectorPolicy, **kwargs: Any) -> Response:
        assert self.authority.dispatched
        self.authority.events.append("external")
        self.calls.append({"plan": plan, "policy": policy, **kwargs})
        if isinstance(self.response, Exception):
            raise self.response
        return Response(self.response, status_code=201)


def installed(
    operation_id: str, version: int = 1, *, require_implemented: bool = False
) -> OperationDefinition:
    return get_operation(operation_id, version).model_copy(
        update={"implementation_state": "implemented"}
    )


def setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    write: bool = False,
    response: Any = None,
    auth_mode: str = "bearer",
    provider: str = "http",
) -> tuple[ConnectorBroker, Authority, Transport, tuple[UUID, UUID, UUID]]:
    monkeypatch.setattr(module, "get_operation", installed)
    policy = ConnectorPolicy(
        id="synthetic",
        label="Synthetic",
        provider=provider,
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        base_url="https://api.example.com",
        allowed_operations=(
            "webhook.send_json"
            if provider == "webhook"
            else "http.post_json"
            if write
            else "http.get_json",
        ),
        allowed_resource_ids={"path": ("/approved",)},
        allowed_fields={"body": ("title",)},
        auth_mode=auth_mode,
        token_kind="service",
        credential_ref="SYNTHETIC_TOKEN",
    )
    operation = installed(policy.allowed_operations[0])
    arguments = {"path": "/approved", **({"body_json": '{"title":"hello"}'} if write else {})}
    connection_id, effect_id, attempt, lease = uuid4(), uuid4(), uuid4(), uuid4()
    connection = {
        "id": str(connection_id),
        "workspace_id": str(policy.workspace_id),
        "owner_user_id": str(policy.owner_user_id),
        "provider": policy.provider,
        "policy_id": policy.id,
        "policy_hash": policy.binding_hash(),
        "scope_hash": "a" * 64,
        "credential_version": 1,
        "state_version": 1,
        "revocation_generation": 1,
        "credential_source": "operator",
    }
    effect = {
        "id": str(effect_id),
        "connection_id": str(connection_id),
        "workspace_id": str(policy.workspace_id),
        "owner_user_id": str(policy.owner_user_id),
        "operation_id": operation.operation_id,
        "effect_kind": operation.effect,
        "arguments": arguments,
        "output_schema": operation.output_schema,
        "result_pointer": "",
        "connection_version": 1,
        "grant_generation": 1,
        "scope_hash": "a" * 64,
        "policy_hash": policy.binding_hash(),
        "catalog_hash": catalog_hash(),
        "broker_digest": DIGEST,
    }
    effect["request_hash"] = _effect_hash(effect)
    node: dict[str, Any] = {
        "type": "connector.operation",
        "type_version": "1.0.0",
        "inputs": {"value": {"source": "literal", "value": arguments}},
        "config": {
            "operation_id": operation.operation_id,
            "input_schema": operation.default_input_schema,
            "output_schema": operation.output_schema,
            "result_pointer": "",
        },
    }
    context = {
        "effect": effect,
        "connection": connection,
        "node": node,
        "binding_value": arguments,
        "binding": node["inputs"]["value"],
        "input_schema": node["config"]["input_schema"],
        "attempt_id": str(attempt),
        "lease_token": str(lease),
    }
    authority = Authority(context)
    transport = Transport(authority, {} if response is None else response)
    broker = ConnectorBroker(
        authority,
        (policy,),
        credentials={"SYNTHETIC_TOKEN": SecretStr("synthetic-private-token")},
        transport=transport,
        digest=lambda: DIGEST,
    )
    return broker, authority, transport, (effect_id, attempt, lease)


def test_read_executes_once_with_bound_credential_and_status_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, transport, refs = setup(monkeypatch, response={"ignored": "provider data"})
    assert broker.execute(*refs) == {"status_code": 201}
    assert authority.events == ["authorize", "dispatch", "external", "settle:SUCCEEDED"]
    assert transport.calls[0]["auth_headers"] == {"Authorization": "Bearer synthetic-private-token"}
    assert transport.calls[0]["write"] is False
    assert authority.settled and authority.settled["result"] == {"status_code": 201}
    with pytest.raises(ConnectorError) as error:
        broker.execute(*refs)
    assert error.value.code == "CONNECTOR_EFFECT_NOT_REPLAYABLE" and len(transport.calls) == 1


def test_webhook_dispatches_one_approved_post_and_returns_only_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, transport, refs = setup(
        monkeypatch, write=True, provider="webhook", response="plain-text acknowledgement"
    )
    assert broker.execute(*refs) == {"status_code": 201}
    assert authority.events == ["authorize", "dispatch", "external", "settle:SUCCEEDED"]
    request = transport.calls[0]
    assert request["write"] is True
    assert request["plan"] == RequestPlan(
        "POST", "/approved", json_body={"title": "hello"}, response_kind="status"
    )
    assert request["auth_headers"] == {"Authorization": "Bearer synthetic-private-token"}
    with pytest.raises(ConnectorError, match="could not complete"):
        broker.execute(*refs)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "area,field,value",
    [
        ("effect", "broker_digest", "e" * 64),
        ("effect", "catalog_hash", "e" * 64),
        ("effect", "arguments", {"path": "/other"}),
        ("effect", "effect_kind", "write"),
        ("effect", "request_hash", "0" * 64),
        ("effect", "scope_hash", "0" * 64),
        ("effect", "connection_version", 2),
        ("effect", "grant_generation", 2),
        ("connection", "policy_hash", "0" * 64),
        ("connection", "credential_version", 2),
        ("connection", "workspace_id", "00000000-0000-0000-0000-000000000000"),
    ],
)
def test_tampered_authority_never_dispatches(
    monkeypatch: pytest.MonkeyPatch, area: str, field: str, value: Any
) -> None:
    broker, authority, transport, refs = setup(monkeypatch)
    authority.context[area][field] = value
    with pytest.raises(ConnectorError):
        broker.execute(*refs)
    assert not authority.dispatched and not transport.calls


def test_changed_installed_implementation_fails_before_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, transport, refs = setup(monkeypatch)
    broker._digest = lambda: "a" * 64
    with pytest.raises(ConnectorError) as error:
        broker.execute(*refs)
    assert error.value.code == "CONNECTOR_IMPLEMENTATION_CHANGED"
    assert not authority.events and not transport.calls


def test_guided_https_read_projects_sanitized_json_from_any_json_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = [{"value": 0, "active": False, "password": "private"}, None, "plain"]
    broker, authority, _transport, refs = setup(monkeypatch, response=response)
    effect = authority.context["effect"]
    effect["output_schema"] = {"type": "string"}
    effect["result_pointer"] = "/body_json"
    effect["request_hash"] = _effect_hash(effect)
    authority.context["node"]["config"].update(
        output_schema=effect["output_schema"], result_pointer=effect["result_pointer"]
    )
    result = broker.execute(*refs)
    assert json.loads(result) == [{"value": 0, "active": False}, None, "plain"]


def test_write_dispatch_is_durable_before_request_and_timeout_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, transport, refs = setup(
        monkeypatch, write=True, response=ConnectorError("CONNECTOR_TIMEOUT", outcome_unknown=True)
    )
    with pytest.raises(ConnectorError) as error:
        broker.execute(*refs)
    assert error.value.outcome_unknown and len(transport.calls) == 1
    assert authority.events == ["authorize", "dispatch", "external", "settle:UNKNOWN"]
    assert authority.settled and authority.settled["state"] == "UNKNOWN"
    with pytest.raises(ConnectorError):
        broker.execute(*refs)
    assert len(transport.calls) == 1


def test_definite_provider_rejection_is_failed_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, transport, refs = setup(
        monkeypatch, write=True, response=ConnectorError("CONNECTOR_PERMISSION_DENIED")
    )
    with pytest.raises(ConnectorError):
        broker.execute(*refs)
    assert authority.settled and authority.settled["state"] == "FAILED"
    assert len(transport.calls) == 1


def test_actual_token_echo_and_secret_fields_are_removed_before_custom_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, _, refs = setup(
        monkeypatch,
        response={
            "echo": "prefix synthetic-private-token suffix",
            "access_token": "another-private-value",
        },
    )
    schema = {
        "type": "object",
        "properties": {"echo": {"type": "string"}},
        "required": ["echo"],
        "additionalProperties": False,
    }
    authority.context["effect"].update(output_schema=schema, result_pointer="/body")
    authority.context["node"]["config"].update(output_schema=schema, result_pointer="/body")
    authority.context["effect"]["request_hash"] = _effect_hash(authority.context["effect"])
    assert broker.execute(*refs) == {"echo": "prefix [redacted] suffix"}
    assert "synthetic-private-token" not in json.dumps(authority.settled)
    assert "another-private-value" not in json.dumps(authority.settled)


def test_basic_authorization_header_and_bare_token_echoes_are_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoded = base64.b64encode(b"synthetic-user:synthetic-password").decode("ascii")
    broker, authority, transport, refs = setup(
        monkeypatch,
        auth_mode="basic",
        response={
            "header_echo": "Basic " + encoded,
            "bare_echo": encoded,
            "password_echo": "prefix synthetic-password suffix",
        },
    )
    broker._credentials["SYNTHETIC_TOKEN"] = SecretStr(
        json.dumps(
            {
                "username": "synthetic-user",
                "password": "synthetic-password",
            }
        )
    )
    schema = {
        "type": "object",
        "properties": {
            "header_echo": {"type": "string"},
            "bare_echo": {"type": "string"},
            "password_echo": {"type": "string"},
        },
        "required": ["header_echo", "bare_echo", "password_echo"],
        "additionalProperties": False,
    }
    authority.context["effect"].update(output_schema=schema, result_pointer="/body")
    authority.context["node"]["config"].update(output_schema=schema, result_pointer="/body")
    authority.context["effect"]["request_hash"] = _effect_hash(authority.context["effect"])
    assert broker.execute(*refs) == {
        "header_echo": "[redacted]",
        "bare_echo": "[redacted]",
        "password_echo": "prefix [redacted] suffix",
    }
    assert transport.calls[0]["auth_headers"] == {"Authorization": "Basic " + encoded}
    assert encoded not in json.dumps(authority.settled)
    assert "synthetic-password" not in json.dumps(authority.settled)


def test_successful_write_with_invalid_projection_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, _, refs = setup(monkeypatch, write=True)
    schema = {
        "type": "object",
        "properties": {"missing": {"type": "string"}},
        "required": ["missing"],
        "additionalProperties": False,
    }
    authority.context["effect"].update(output_schema=schema, result_pointer="/body")
    authority.context["node"]["config"].update(output_schema=schema, result_pointer="/body")
    authority.context["effect"]["request_hash"] = _effect_hash(authority.context["effect"])
    with pytest.raises(ConnectorError) as error:
        broker.execute(*refs)
    assert error.value.outcome_unknown
    assert authority.settled and authority.settled["state"] == "UNKNOWN"


def test_cancelled_before_dispatch_has_no_external_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    broker, authority, transport, refs = setup(monkeypatch)
    with pytest.raises(ConnectorError):
        broker.execute(*refs, cancelled=lambda: True)
    assert not authority.dispatched and not transport.calls


def test_effect_hash_matches_repository_canonical_format(monkeypatch: pytest.MonkeyPatch) -> None:
    _, authority, _, _ = setup(monkeypatch)
    effect = authority.context["effect"]
    values = {
        key: value
        for key, value in effect.items()
        if key
        in {
            "operation_id",
            "connection_id",
            "connection_version",
            "grant_generation",
            "scope_hash",
            "policy_hash",
            "arguments",
            "output_schema",
            "result_pointer",
            "broker_digest",
        }
    }
    assert _effect_hash(effect) == effect_request_hash(
        **values, catalog_digest=effect["catalog_hash"]
    )


def test_policies_filtered_by_owner_and_workspace_and_no_credential_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _, _, _ = setup(monkeypatch)
    policy = broker.policies["synthetic"]
    assert broker.public_policies(uuid4(), policy.workspace_id) == []
    assert broker.public_policies(policy.owner_user_id, uuid4()) == []
    policies = broker.public_policies(policy.owner_user_id, policy.workspace_id)
    assert len(policies) == 1 and "credential_ref" not in policies[0]
    assert "synthetic-private-token" not in json.dumps(policies)


def test_settings_and_describe_do_not_reveal_secret_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = BrokerSettings(
        _env_file=None, connector_secrets={"TEST": SecretStr("private-test-value")}
    )
    assert "private-test-value" not in repr(settings)
    monkeypatch.setattr(module, "implementation_digest", lambda: DIGEST)
    assert module.main(["--describe", "--env-file", "/does/not/exist"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["implementation_digest"] == DIGEST
    assert "private-test-value" not in json.dumps(output)


def digest_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    package = tmp_path / "package"
    connectors = package / "connectors"
    connectors.mkdir(parents=True)
    (connectors / "adapter.py").write_text("# synthetic adapter\n")
    (connectors / "catalog.json").write_text('{"operations": []}')
    for relative in module._TRUSTED_HELPER_FILES:
        helper = package / relative
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text("# synthetic trusted helper\n")
    monkeypatch.setattr(
        module, "files", lambda name: connectors if name == "conceptflowai.connectors" else package
    )
    monkeypatch.setattr(module, "dependency_versions", lambda: {"python": "synthetic"})
    return package


@pytest.mark.parametrize(
    "relative",
    [
        "workflows/documents.py",
        "workflows/validation.py",
        "workflows/schema_compatibility.py",
        "sandbox/__init__.py",
        "sandbox/client.py",
        "sandbox/contract.py",
        "sandbox/errors.py",
        "process_safety.py",
        "db.py",
    ],
)
def test_digest_detects_changed_imported_boundary_helper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    relative: str,
) -> None:
    package = digest_fixture(monkeypatch, tmp_path)
    before = module.implementation_digest()
    (package / relative).write_text("# changed synthetic boundary behavior\n")
    assert module.implementation_digest() != before


def test_digest_ignores_private_configuration_and_detects_assets_or_versions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    package = digest_fixture(monkeypatch, tmp_path)
    before = module.implementation_digest()
    (package / ".env.connectors").write_text("SYNTHETIC_PRIVATE_VALUE=one\n")
    (package / "unrelated.py").write_text("# unrelated application code\n")
    assert module.implementation_digest() == before
    (package / "connectors/catalog.json").write_text('{"operations": ["changed"]}')
    after_asset = module.implementation_digest()
    assert after_asset != before
    monkeypatch.setattr(module, "dependency_versions", lambda: {"python": "changed"})
    assert module.implementation_digest() != after_asset


def test_dependency_metadata_pins_boundary_libraries_and_native_driver_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []

    def version(name: str) -> str:
        requested.append(name)
        if name.startswith("mssql-"):
            raise importlib.metadata.PackageNotFoundError(name)
        return "synthetic-version"

    monkeypatch.setattr(importlib.metadata, "version", version)
    versions = module.dependency_versions()
    assert {
        "authlib",
        "cryptography",
        "httpx",
        "sqlalchemy",
        "pydantic",
        "pydantic-core",
        "pydantic-settings",
        "jsonschema",
        "psutil",
        "psycopg",
        "psycopg-binary",
        "mysql-connector-python",
        "pymysql",
        "mssql-python",
        "mssql-python-rs",
        "mssql-python-odbc",
        "oracledb",
        "pymongo",
        "dnspython",
        "redis",
    } == set(requested)
    assert versions["openssl"] == ssl.OPENSSL_VERSION
    assert versions["mssql-python-rs"] is None and versions["mssql-python-odbc"] is None
    assert versions["jsonschema"] == "synthetic-version"


def test_callback_resolves_connection_server_side_and_rejects_bad_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, authority, _, _ = setup(monkeypatch)
    connection = authority.context["connection"]
    called: list[tuple[Any, ...]] = []

    def finish(*args: Any) -> dict[str, Any]:
        called.append(args)
        return {"authenticated": True}

    monkeypatch.setattr(broker, "oauth_finish", finish)
    assert broker.oauth_finish_callback(
        "s" * 43, "code", UUID(connection["owner_user_id"]), SESSION
    ) == {"authenticated": True}
    assert called == [
        (
            UUID(connection["id"]),
            UUID(connection["owner_user_id"]),
            UUID(connection["workspace_id"]),
            SESSION,
            "s" * 43,
            "code",
        )
    ]
    with pytest.raises(ConnectorError):
        broker.oauth_finish_callback(
            "s" * 43, "code", UUID(connection["owner_user_id"]), "raw-cookie"
        )


@pytest.fixture
def socket_directory() -> Iterator[Path]:
    # Darwin sockaddr_un paths are limited to 104 bytes; pytest names are longer.
    with tempfile.TemporaryDirectory(prefix="cfc-", dir="/tmp") as directory:
        yield Path(directory)


def test_real_private_socket_client_pins_readiness_and_executes(
    monkeypatch: pytest.MonkeyPatch, socket_directory: Path
) -> None:
    broker, authority, _, refs = setup(monkeypatch)
    path = socket_directory / "broker.sock"
    with ConnectorServer(path, broker) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            client = ConnectorClient(path, expected_broker_digest=DIGEST)
            assert client.readiness()["catalog_hash"] == catalog_hash()
            assert client.execute(*refs) == {"status_code": 201}
            policy = broker.policies["synthetic"]
            assert len(client.policies(policy.owner_user_id, policy.workspace_id)) == 1
            assert (
                client.connection_status(
                    UUID(authority.context["connection"]["id"]),
                    policy.owner_user_id,
                    policy.workspace_id,
                    SESSION,
                )["authenticated"]
                is True
            )
            with pytest.raises(ConnectorError):
                ConnectorClient(path, expected_broker_digest="e" * 64).readiness()
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert not path.exists() and not path.with_name(path.name + ".capability").exists()


def test_socket_requires_private_parent_and_rejects_unregistered_request(
    monkeypatch: pytest.MonkeyPatch, socket_directory: Path
) -> None:
    broker, _, _, _ = setup(monkeypatch)
    socket_directory.chmod(0o755)
    with pytest.raises(ConnectorError):
        ConnectorServer(socket_directory / "broker.sock", broker)
    socket_directory.chmod(0o700)
    peer, remote = socket.socketpair()
    with (
        ConnectorServer(socket_directory / "broker.sock", broker) as server,
        peer,
        remote,
    ):
        for request in (
            {},
            {"version": 1, "capability": "wrong", "operation": "readiness"},
            {
                "version": 1,
                "capability": server.capability,
                "operation": "arbitrary_url",
                "expected_broker_digest": DIGEST,
            },
        ):
            with pytest.raises(ConnectorError):
                server.dispatch(request, peer)
