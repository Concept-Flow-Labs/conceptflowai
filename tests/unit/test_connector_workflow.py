"""Typed connector graphs, private bindings, immutable pins and broker dispatch."""

import copy
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.connectors.catalog import catalog_hash, get_operation
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.connector_policy import require_connector_broker
from conceptflowai.runtime.connectors import ConnectorExecutor
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.workflows.documents import (
    PatchRequest,
    WorkflowDocumentError,
    apply_operations,
    empty_definition,
    export_package,
    publication_issues,
    publication_snapshot,
)
from conceptflowai.workflows.validation import validate_workflow
from tests.unit.test_scheduling_service import settings as api_settings

DIGEST = "1" * 64


def definition(operation_id: str = "http.get_json") -> dict[str, Any]:
    document = empty_definition(uuid4(), "Connector contract")
    operation = get_operation(operation_id)
    document.update(
        input_schema=operation.default_input_schema,
        connection_bindings={"service": str(uuid4())},
        entry_node_id="request",
        nodes=[
            {
                "id": "request",
                "type": "connector.operation",
                "type_version": "1.0.0",
                "label": "Request",
                "config": {
                    "operation_id": operation_id,
                    "connection_alias": "service",
                    "input_schema": operation.default_input_schema,
                    "output_schema": operation.output_schema,
                    "result_pointer": operation.result_pointer,
                },
                "inputs": {"value": {"source": "input", "pointer": ""}},
            }
        ],
        outputs={"result": {"source": "node", "node_id": "request", "pointer": "/value"}},
    )
    document["policy"].update(max_attempts=1, max_external_actions=1)
    return document


def test_connector_has_dynamic_ports_and_can_publish_with_reviewed_broker() -> None:
    document = definition()
    kernel = installed_kernel(connector_broker_digest=DIGEST, include_reports=False)
    assert validate_workflow(document).valid
    assert publication_issues(document, kernel.installed_implementations()).valid
    snapshot = publication_snapshot(document, 1, kernel.installed_implementations())
    assert kernel.verify_snapshot(
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    ) == ("request",)
    assert snapshot.pinned_dependencies[0]["asset_digests"]["connector:catalog"] == catalog_hash()
    assert kernel.resolve_node_inputs(document, "request", {"path": "/status"}, {}, uuid4()) == {
        "value": {"path": "/status"}
    }


@pytest.mark.parametrize(
    "mutation,code",
    [
        (lambda d: d["connection_bindings"].clear(), "CONNECTOR_CONNECTION_REQUIRED"),
        (
            lambda d: d["connection_bindings"].update(unused=str(uuid4())),
            "UNUSED_CONNECTION_BINDING",
        ),
        (
            lambda d: d["nodes"][0]["config"].update(operation_id="http.unknown"),
            "CONNECTOR_OPERATION_UNKNOWN",
        ),
        (
            lambda d: d["nodes"][0]["config"]["input_schema"]["properties"].update(
                private={"type": "string"}
            ),
            "CONNECTOR_INPUT_SCHEMA_MISMATCH",
        ),
    ],
)
def test_invalid_connector_contracts_are_actionable(mutation: Any, code: str) -> None:
    document = definition()
    mutation(document)
    assert code in {issue.code for issue in validate_workflow(document).issues}


def test_write_budget_and_broker_availability_are_publication_requirements() -> None:
    document = definition("http.post_json")
    document["policy"]["max_external_actions"] = 0
    kernel = installed_kernel(connector_broker_digest=DIGEST, include_reports=False)
    assert "EXTERNAL_ACTION_BUDGET_EXCEEDED" in {
        i.code for i in publication_issues(document, kernel.installed_implementations()).issues
    }
    assert "NODE_IMPLEMENTATION_UNAVAILABLE" in {
        i.code for i in publication_issues(document, {}).issues
    }


def test_broker_replacement_and_binding_changes_invalidate_pins() -> None:
    kernel = installed_kernel(connector_broker_digest=DIGEST, include_reports=False)
    snapshot = publication_snapshot(definition(), 1, kernel.installed_implementations())
    replacement = installed_kernel(connector_broker_digest="2" * 64, include_reports=False)
    with pytest.raises(KernelError):
        replacement.verify_snapshot(
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )
    edited = copy.deepcopy(snapshot.definition)
    edited["connection_bindings"]["service"] = str(uuid4())
    with pytest.raises(KernelError):
        kernel.verify_snapshot(
            edited, snapshot.definition_hash, snapshot.execution_hash, snapshot.pinned_dependencies
        )


def test_connection_binding_patch_is_explicit_and_export_stays_private() -> None:
    document = definition()
    identity = uuid4()
    request = PatchRequest.model_validate(
        {
            "operations": [
                {"op": "set_connection_binding", "alias": "service", "connection_id": str(identity)}
            ]
        }
    )
    changed, _ = apply_operations(document, request.operations)
    assert changed["connection_bindings"]["service"] == str(identity)
    with pytest.raises(WorkflowDocumentError):
        export_package(changed)
    request = PatchRequest.model_validate(
        {"operations": [{"op": "remove_connection_binding", "alias": "service"}]}
    )
    changed, _ = apply_operations(changed, request.operations)
    assert not changed["connection_bindings"]


def runtime_settings() -> RuntimeWorkerSettings:
    return RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url="postgresql://conceptflowai_runtime_worker@localhost/test",
        redis_url="redis://localhost:6379/0",
        connectors_enabled=True,
        connector_socket_path=Path("/fixture/broker.sock"),
        connector_broker_digest=DIGEST,
    )


def test_executor_sends_only_durable_effect_and_lease_identifiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Mock()
    effect = uuid4()
    session.scalar.return_value = effect
    jobs = Mock()

    @contextmanager
    def transaction() -> Any:
        yield session

    jobs._transaction = transaction
    client = Mock()
    client.execute.return_value = {"status_code": 200}
    factory = Mock(return_value=client)
    monkeypatch.setattr("conceptflowai.runtime.connectors.ConnectorClient", factory)
    trusted = Mock()
    context = NodeContext(uuid4(), uuid4(), uuid4(), uuid4())
    lease = uuid4()
    kernel = installed_kernel(connector_broker_digest=DIGEST, include_reports=False)
    output = ConnectorExecutor(runtime_settings(), trusted, cast(RuntimeJobs, jobs)).run(
        kernel,
        definition(),
        "request",
        {"value": {"path": "/private"}},
        context,
        connector_lease_token=lease,
        heartbeat=lambda: True,
    )
    assert output == {"value": {"status_code": 200}}
    assert client.execute.call_args.args == (effect, context.attempt_id, lease)
    trusted.run.assert_not_called()
    client.execute.side_effect = ConnectorError("CONNECTOR_TIMEOUT", outcome_unknown=True)
    with pytest.raises(KernelError) as error:
        ConnectorExecutor(runtime_settings(), trusted, cast(RuntimeJobs, jobs)).run(
            kernel,
            definition(),
            "request",
            {},
            context,
            connector_lease_token=lease,
            heartbeat=lambda: True,
        )
    assert error.value.code == "CONNECTOR_OUTCOME_UNKNOWN" and not error.value.retryable


def test_readiness_fails_closed_on_catalog_or_broker_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configuration = api_settings().model_copy(
        update={
            "connectors_enabled": True,
            "connector_socket_path": Path("/fixture/broker.sock"),
            "connector_broker_digest": DIGEST,
        }
    )
    client = Mock()
    client.readiness.return_value = {"catalog_hash": catalog_hash()}
    monkeypatch.setattr(
        "conceptflowai.runtime.connector_policy.ConnectorClient", Mock(return_value=client)
    )
    require_connector_broker(configuration)
    client.readiness.return_value = {"catalog_hash": "2" * 64}
    with pytest.raises(KernelError):
        require_connector_broker(configuration)
