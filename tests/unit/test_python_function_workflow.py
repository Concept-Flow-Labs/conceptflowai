"""Generic function contracts, review, immutable pins and parent-side output checks."""

import copy
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.api.functions import input_issues, sandbox_readiness
from conceptflowai.config import RuntimeWorkerSettings, Settings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.functions import FunctionExecutor
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.sandbox import source_hash
from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    empty_definition,
    export_package,
    publication_issues,
    publication_snapshot,
)
from conceptflowai.workflows.validation import validate_workflow

IMAGE = "sha256:" + "1" * 64
SOURCE = 'def main(inputs):\n    return {"result": inputs["value"] * 2}\n'


def definition() -> dict[str, Any]:
    document = empty_definition(uuid4(), "Typed transformation")
    schema = {
        "type": "object",
        "properties": {"value": {"type": "integer", "minimum": 0}},
        "required": ["value"],
        "additionalProperties": False,
    }
    output = {
        "type": "object",
        "properties": {"result": {"type": "integer", "minimum": 0}},
        "required": ["result"],
        "additionalProperties": False,
    }
    document.update(
        input_schema=schema,
        entry_node_id="transform",
        nodes=[
            {
                "id": "transform",
                "type": "python.function",
                "type_version": "1.0.0",
                "label": "Transform",
                "config": {
                    "source": SOURCE,
                    "input_schema": schema,
                    "output_schema": output,
                    "approved_source_hash": source_hash(SOURCE),
                },
                "inputs": {"value": {"source": "input", "pointer": ""}},
            }
        ],
        outputs={"result": {"source": "node", "node_id": "transform", "pointer": "/value"}},
    )
    return document


def settings(**changes: Any) -> RuntimeWorkerSettings:
    return RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url="postgresql://fixture:fixture@localhost/fixture",
        redis_url="redis://localhost/0",
        python_nodes_enabled=True,
        sandbox_socket_path=Path("/fixture/sandbox.sock"),
        sandbox_image_digest=IMAGE,
        **changes,
    )


def test_typed_function_publishes_without_any_file_input() -> None:
    document = definition()
    kernel = installed_kernel(python_image_digest=IMAGE)
    assert validate_workflow(document).valid
    assert publication_issues(document, kernel.installed_implementations()).valid
    snapshot = publication_snapshot(document, 1, kernel.installed_implementations())
    assert kernel.verify_snapshot(
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    ) == ("transform",)
    assert snapshot.pinned_dependencies[0]["asset_digests"]["sandbox:image"] == IMAGE[7:]


def test_source_changes_invalidate_explicit_review() -> None:
    document = definition()
    document["nodes"][0]["config"]["source"] += "\n# edited\n"
    kernel = installed_kernel(python_image_digest=IMAGE)
    assert "PYTHON_REVIEW_REQUIRED" in {
        issue.code
        for issue in publication_issues(document, kernel.installed_implementations()).issues
    }


@pytest.mark.parametrize(
    "source", ["", "def main(inputs):\n return (\n", "def other(inputs): return inputs"]
)
def test_invalid_source_is_reported_before_publication(source: str) -> None:
    document = definition()
    document["nodes"][0]["config"]["source"] = source
    result = validate_workflow(document)
    assert not result.valid
    assert any(issue.path.startswith("/nodes/0/config/source") for issue in result.issues)


def test_user_input_schema_is_authoritative_at_runtime() -> None:
    document = definition()
    kernel = installed_kernel(python_image_digest=IMAGE)
    assert kernel.resolve_node_inputs(document, "transform", {"value": 4}, {}, uuid4()) == {
        "value": {"value": 4}
    }
    with pytest.raises(KernelError, match="safely") as error:
        kernel.resolve_node_inputs(document, "transform", {"value": -1}, {}, uuid4())
    assert error.value.code == "WORKFLOW_INPUT_INVALID"


def test_changed_input_output_schema_invalidates_a_publication() -> None:
    kernel = installed_kernel(python_image_digest=IMAGE)
    snapshot = publication_snapshot(definition(), 1, kernel.installed_implementations())
    edited = copy.deepcopy(snapshot.definition)
    edited["nodes"][0]["config"]["output_schema"]["properties"]["result"]["minimum"] = 1
    with pytest.raises(KernelError):
        kernel.verify_snapshot(
            edited, snapshot.definition_hash, snapshot.execution_hash, snapshot.pinned_dependencies
        )


def test_operator_image_identity_is_pinned() -> None:
    kernel = installed_kernel(python_image_digest=IMAGE)
    snapshot = publication_snapshot(definition(), 1, kernel.installed_implementations())
    replacement = installed_kernel(python_image_digest="sha256:" + "2" * 64)
    with pytest.raises(KernelError):
        replacement.verify_snapshot(
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )


def test_function_dispatch_uses_only_isolated_client(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    client.execute.return_value = {"result": 8}
    factory = Mock(return_value=client)
    monkeypatch.setattr("conceptflowai.runtime.functions.SandboxClient", factory)
    trusted = Mock()
    executor = FunctionExecutor(settings(), trusted)
    kernel = installed_kernel(python_image_digest=IMAGE)
    output = executor.run(
        kernel,
        definition(),
        "transform",
        {"value": {"value": 4}},
        NodeContext(uuid4(), uuid4(), uuid4(), uuid4()),
        timeout_seconds=10,
        heartbeat=lambda: True,
        heartbeat_seconds=5,
    )
    assert output == {"value": {"result": 8}}
    trusted.run.assert_not_called()
    client.execute.assert_called_once()
    assert factory.call_args.kwargs["expected_image_digest"] == IMAGE


@pytest.mark.parametrize("output", [{"result": -1}, {"result": "8"}, {}, {"result": 8, "extra": 1}])
def test_untrusted_output_must_satisfy_declared_schema_before_commit(
    monkeypatch: pytest.MonkeyPatch, output: Any
) -> None:
    client = Mock()
    client.execute.return_value = output
    monkeypatch.setattr("conceptflowai.runtime.functions.SandboxClient", Mock(return_value=client))
    executor = FunctionExecutor(settings(), Mock())
    kernel = installed_kernel(python_image_digest=IMAGE)
    with pytest.raises(KernelError) as error:
        executor.run(
            kernel,
            definition(),
            "transform",
            {"value": {"value": 4}},
            NodeContext(uuid4(), uuid4(), uuid4(), uuid4()),
            timeout_seconds=10,
            heartbeat=lambda: True,
        )
    assert error.value.code == "NODE_OUTPUT_INVALID"


def test_unapproved_code_never_reaches_runner_in_a_published_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Mock()
    monkeypatch.setattr("conceptflowai.runtime.functions.SandboxClient", factory)
    document = definition()
    document["nodes"][0]["config"]["approved_source_hash"] = ""
    with pytest.raises(KernelError) as error:
        FunctionExecutor(settings(), Mock()).run(
            installed_kernel(python_image_digest=IMAGE),
            document,
            "transform",
            {"value": {"value": 1}},
            NodeContext(uuid4(), uuid4(), uuid4(), uuid4()),
            timeout_seconds=10,
            heartbeat=lambda: True,
        )
    assert error.value.code == "PYTHON_REVIEW_REQUIRED"
    factory.assert_not_called()


def test_unapproved_code_can_only_execute_in_a_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    document = definition()
    node = document["nodes"][0]
    node["config"]["approved_source_hash"] = ""
    kernel = installed_kernel(python_image_digest=IMAGE)
    implementations = kernel.installed_implementations()
    with pytest.raises(WorkflowDocumentError, match="before publishing"):
        publication_snapshot(document, 1, implementations)
    snapshot = publication_snapshot(document, 1, implementations, preview=True)
    pins = (
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    )
    with pytest.raises(KernelError) as error:
        kernel.verify_snapshot(*pins)
    assert error.value.code == "NODE_IMPLEMENTATION_UNAVAILABLE"
    assert kernel.verify_snapshot(*pins, preview=True) == ("transform",)
    assert snapshot.definition["nodes"][0]["config"]["approved_source_hash"] == ""

    client = Mock()
    client.execute.return_value = {"result": 8}
    monkeypatch.setattr("conceptflowai.runtime.functions.SandboxClient", Mock(return_value=client))
    result = FunctionExecutor(settings(), Mock()).run(
        kernel,
        snapshot.definition,
        node["id"],
        {"value": {"value": 4}},
        NodeContext(uuid4(), uuid4(), uuid4(), uuid4(), preview=True),
        timeout_seconds=10,
        heartbeat=lambda: True,
    )
    assert result == {"value": {"result": 8}}
    client.execute.assert_called_once()


def test_custom_source_cannot_escape_through_portability() -> None:
    with pytest.raises(WorkflowDocumentError) as error:
        export_package(definition())
    assert error.value.code == "EXPORT_PRIVATE_CODE_UNSUPPORTED"


def test_input_diagnostics_never_echo_private_values() -> None:
    issues = input_issues(
        {
            "type": "object",
            "properties": {"age": {"type": "integer"}},
            "required": ["age"],
            "additionalProperties": False,
        },
        {"age": "private-sentinel"},
    )
    assert issues[0].path == "/inputs/age"
    assert "private-sentinel" not in repr(issues)


def test_unconfigured_sandbox_fails_preflight_without_execution() -> None:
    configuration = Settings(
        _env_file=None,
        database_url="postgresql://a:a@localhost/fixture",
        redis_url="redis://localhost/0",
    )
    assert sandbox_readiness(configuration)[0].code == "PYTHON_SANDBOX_UNAVAILABLE"
