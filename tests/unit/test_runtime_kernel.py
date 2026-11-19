"""Bounded runtime bindings, exact installed-code pins and handler isolation."""

import copy
import json
import pickle
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.runtime.kernel import (
    ExecutableNode,
    ExecutionKernel,
    KernelError,
    NodeContext,
    resolve_pointer,
)
from conceptflowai.workflows.documents import (
    InstalledImplementation,
    PublicationSnapshot,
    admit_draft,
    publication_snapshot,
)
from conceptflowai.workflows.validation import node_manifests

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/sales-report.valid.json"


def parse(inputs: dict[str, Any], config: dict[str, Any], context: NodeContext) -> dict[str, Any]:
    return {"table_artifact": "fixture-table"}


def aggregate(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    return {"table_artifact": "fixture-aggregate", "metrics": [{"revenue_total": "12.30"}]}


def render(inputs: dict[str, Any], config: dict[str, Any], context: NodeContext) -> dict[str, Any]:
    return {"artifact_id": "fixture-pdf"}


def output(inputs: dict[str, Any], config: dict[str, Any], context: NodeContext) -> dict[str, Any]:
    return {"artifact_id": inputs["artifact_id"]}


def context() -> NodeContext:
    return NodeContext(uuid4(), uuid4(), uuid4(), uuid4())


@pytest.fixture
def document() -> dict[str, Any]:
    return admit_draft(json.loads(FIXTURE.read_text()), uuid4())


@pytest.fixture
def registry() -> dict[tuple[str, str], ExecutableNode]:
    handlers = {
        "file.read_csv": parse,
        "table.aggregate": aggregate,
        "report.render_pdf": render,
        "artifact.output": output,
    }
    return {
        key: ExecutableNode(
            InstalledImplementation(
                "1" * 64,
                {"template:sales_digest_v1": "2" * 64} if key[0] == "report.render_pdf" else {},
            ),
            handlers[key[0]],
        )
        for key in node_manifests()
        if key[0] in handlers
    }


@pytest.fixture
def kernel(registry: dict[tuple[str, str], ExecutableNode]) -> ExecutionKernel:
    return ExecutionKernel(registry)


@pytest.fixture
def snapshot(document: dict[str, Any], kernel: ExecutionKernel) -> PublicationSnapshot:
    return publication_snapshot(document, 1, kernel.installed_implementations())


def verify(kernel: ExecutionKernel, snapshot: PublicationSnapshot) -> tuple[str, ...]:
    return kernel.verify_snapshot(
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    )


def test_empty_registry_never_runs_contract_only_nodes(
    document: dict[str, Any], snapshot: PublicationSnapshot
) -> None:
    kernel = ExecutionKernel()
    assert kernel.installed_implementations() == {}
    with pytest.raises(KernelError, match="execute safely") as error:
        verify(kernel, snapshot)
    assert error.value.code == "NODE_IMPLEMENTATION_UNAVAILABLE"
    with pytest.raises(KernelError) as error:
        kernel.execute_node(document, "parse", {"artifact_id": "fixture"}, context())
    assert error.value.code == "NODE_IMPLEMENTATION_UNAVAILABLE"


def test_snapshot_order_pinned_hashes_and_linear_fixture_execution(
    kernel: ExecutionKernel, snapshot: PublicationSnapshot
) -> None:
    assert verify(kernel, snapshot) == ("parse", "aggregate", "pdf", "download")
    inputs = kernel.validate_inputs(snapshot.definition, {"sales_file": "fixture-csv"})
    outputs: dict[str, dict[str, Any]] = {}
    ctx = context()
    for node_id in verify(kernel, snapshot):
        resolved = kernel.resolve_node_inputs(
            snapshot.definition, node_id, inputs, outputs, ctx.run_id
        )
        outputs[node_id] = kernel.execute_node(snapshot.definition, node_id, resolved, ctx)
    assert kernel.resolve_outputs(snapshot.definition, inputs, outputs, ctx.run_id) == {
        "report": "fixture-pdf"
    }
    assert outputs["aggregate"]["metrics"] == [{"revenue_total": "12.30"}]


@pytest.mark.parametrize(
    "field",
    [
        "definition_hash",
        "execution_hash",
        "implementation_digest",
        "manifest_digest",
        "asset_digests",
    ],
)
def test_snapshot_pin_tampering_is_rejected(
    kernel: ExecutionKernel, snapshot: PublicationSnapshot, field: str
) -> None:
    definition_hash, execution_hash = snapshot.definition_hash, snapshot.execution_hash
    dependencies = copy.deepcopy(snapshot.pinned_dependencies)
    if field == "definition_hash":
        definition_hash = "0" * 64
    elif field == "execution_hash":
        execution_hash = "0" * 64
    else:
        dependencies[0][field] = (
            {"template:other": "0" * 64} if field == "asset_digests" else "0" * 64
        )
    with pytest.raises(KernelError) as error:
        kernel.verify_snapshot(snapshot.definition, definition_hash, execution_hash, dependencies)
    assert error.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"


def test_changed_code_cannot_execute_an_old_snapshot(
    registry: dict[tuple[str, str], ExecutableNode], snapshot: PublicationSnapshot
) -> None:
    registry["file.read_csv", "1.0.0"] = ExecutableNode(InstalledImplementation("3" * 64), parse)
    with pytest.raises(KernelError) as error:
        verify(ExecutionKernel(registry), snapshot)
    assert error.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"


def test_snapshot_rejects_operational_changes_and_unpublished_revision(
    kernel: ExecutionKernel, snapshot: PublicationSnapshot
) -> None:
    snapshot.definition["policy"]["max_attempts"] = 1
    with pytest.raises(KernelError) as error:
        verify(kernel, snapshot)
    assert error.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"
    snapshot.definition["revision"] = 0
    with pytest.raises(KernelError) as error:
        verify(kernel, snapshot)
    assert error.value.code == "NODE_IMPLEMENTATION_UNAVAILABLE"


def test_registry_and_exported_dependency_values_are_detached(
    kernel: ExecutionKernel,
    registry: dict[tuple[str, str], ExecutableNode],
    snapshot: PublicationSnapshot,
) -> None:
    registry["report.render_pdf", "1.0.0"].implementation.asset_digests.clear()
    registry.clear()
    detached = kernel.installed_implementations()
    detached["report.render_pdf", "1.0.0"].asset_digests.clear()
    detached.clear()
    assert verify(kernel, snapshot) == ("parse", "aggregate", "pdf", "download")


@pytest.mark.parametrize("pointer,expected", [("", {"a/b~c": {"": None}}), ("/a~1b~0c/", None)])
def test_pointers_support_root_escaped_keys_and_null(pointer: str, expected: Any) -> None:
    assert resolve_pointer({"a/b~c": {"": None}}, pointer) == expected


@pytest.mark.parametrize(
    "pointer", ["plain", "/bad~2", "/bad~", "/missing", "/items/0", "/__class__"]
)
def test_pointer_failures_do_not_use_arrays_attributes_or_invalid_escapes(pointer: str) -> None:
    with pytest.raises(KernelError) as error:
        resolve_pointer({"items": ["first"]}, pointer)
    assert error.value.code == "BINDING_UNRESOLVED"


def test_pointer_results_are_detached() -> None:
    value = {"payload": {"items": [1]}}
    resolved = resolve_pointer(value, "/payload")
    resolved["items"].append(2)
    assert value == {"payload": {"items": [1]}}


def test_runtime_resolves_system_and_literal_without_coercion(
    kernel: ExecutionKernel, document: dict[str, Any]
) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = {"source": "system", "key": "run_id"}
    run_id = uuid4()
    assert kernel.resolve_node_inputs(document, "parse", {"sales_file": "fixture"}, {}, run_id) == {
        "artifact_id": str(run_id)
    }
    document["nodes"][0]["inputs"]["artifact_id"] = {"source": "literal", "value": "literal-file"}
    assert kernel.resolve_node_inputs(document, "parse", {"sales_file": "fixture"}, {}, run_id) == {
        "artifact_id": "literal-file"
    }


def test_runtime_rejects_missing_producer_and_bad_runtime_output_values(
    kernel: ExecutionKernel, document: dict[str, Any]
) -> None:
    for outputs in ({}, {"parse": {"table_artifact": None}}, {"parse": {"table_artifact": False}}):
        with pytest.raises(KernelError) as error:
            kernel.resolve_node_inputs(
                document, "aggregate", {"sales_file": "fixture"}, outputs, uuid4()
            )
        assert error.value.code in {"BINDING_UNRESOLVED", "NODE_INPUT_INVALID"}
    with pytest.raises(KernelError) as error:
        kernel.resolve_outputs(document, {"sales_file": "fixture"}, {}, uuid4())
    assert error.value.code == "BINDING_UNRESOLVED"


@pytest.mark.parametrize(
    "value", [{}, {"sales_file": None}, {"sales_file": 0}, {"sales_file": "fixture", "extra": True}]
)
def test_workflow_input_schema_is_enforced(
    kernel: ExecutionKernel, document: dict[str, Any], value: Any
) -> None:
    with pytest.raises(KernelError) as error:
        kernel.validate_inputs(document, value)
    assert error.value.code == "WORKFLOW_INPUT_INVALID"


@pytest.mark.parametrize("value", [float("inf"), float("nan"), "bad\x00text", "\ud800", {1: "bad"}])
def test_runtime_rejects_nonfinite_and_invalid_json_text(
    kernel: ExecutionKernel, document: dict[str, Any], value: Any
) -> None:
    document["input_schema"] = {
        "type": "object",
        "properties": {"payload": {"type": "object", "additionalProperties": False}},
        "required": ["payload"],
        "additionalProperties": False,
    }
    # The graph's required file input would become unresolved; retain it as well.
    document["input_schema"]["properties"]["sales_file"] = {"type": "string"}
    document["input_schema"]["required"].append("sales_file")
    with pytest.raises(KernelError):
        kernel.validate_inputs(document, {"sales_file": "fixture", "payload": value})


def test_inline_json_size_and_depth_limits(
    kernel: ExecutionKernel, document: dict[str, Any]
) -> None:
    document["input_schema"]["properties"]["payload"] = {"type": "string"}
    with pytest.raises(KernelError) as error:
        kernel.validate_inputs(document, {"sales_file": "fixture", "payload": "x" * 262144})
    assert error.value.code == "INPUT_LIMIT_EXCEEDED"
    nested: Any = "leaf"
    for _ in range(34):
        nested = {"child": nested}
    with pytest.raises(KernelError):
        kernel.validate_inputs(document, {"sales_file": "fixture", "payload": nested})


@pytest.mark.parametrize("limit", [0, -1, 262145, True])
def test_platform_limit_cannot_be_bypassed(limit: int) -> None:
    with pytest.raises(ValueError):
        ExecutionKernel(max_inline_bytes=limit)


def test_handler_arguments_and_return_values_are_detached(
    registry: dict[tuple[str, str], ExecutableNode], document: dict[str, Any]
) -> None:
    captured = {"table_artifact": "fixture"}

    def mutate(
        inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
    ) -> dict[str, Any]:
        inputs["artifact_id"] = "mutated"
        config["required_columns"].clear()
        return captured

    registry["file.read_csv", "1.0.0"] = ExecutableNode(InstalledImplementation("1" * 64), mutate)
    original = {"artifact_id": "original"}
    result = ExecutionKernel(registry).execute_node(document, "parse", original, context())
    result["table_artifact"] = "changed"
    assert original == {"artifact_id": "original"}
    assert document["nodes"][0]["config"]["required_columns"]
    assert captured == {"table_artifact": "fixture"}


@pytest.mark.parametrize(
    "bad_output,code",
    [
        ({}, "NODE_OUTPUT_INVALID"),
        ({"table_artifact": 3}, "NODE_OUTPUT_INVALID"),
        ({"table_artifact": "x" * 262144}, "OUTPUT_LIMIT_EXCEEDED"),
    ],
)
def test_output_schema_and_limits_are_enforced(
    registry: dict[tuple[str, str], ExecutableNode],
    document: dict[str, Any],
    bad_output: dict[str, Any],
    code: str,
) -> None:
    registry["file.read_csv", "1.0.0"] = ExecutableNode(
        InstalledImplementation("1" * 64), lambda inputs, config, context: bad_output
    )
    with pytest.raises(KernelError) as error:
        ExecutionKernel(registry).execute_node(
            document, "parse", {"artifact_id": "fixture"}, context()
        )
    assert error.value.code == code


def test_errors_do_not_disclose_handler_exceptions_and_retry_is_explicit(
    registry: dict[tuple[str, str], ExecutableNode], document: dict[str, Any]
) -> None:
    def fail(
        inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
    ) -> dict[str, Any]:
        raise RuntimeError("private-token https://secret-host")

    registry["file.read_csv", "1.0.0"] = ExecutableNode(InstalledImplementation("1" * 64), fail)
    with pytest.raises(KernelError) as error:
        ExecutionKernel(registry).execute_node(
            document, "parse", {"artifact_id": "fixture"}, context()
        )
    assert error.value.code == "NODE_EXECUTION_FAILED" and not error.value.retryable
    assert "private" not in str(error.value)

    def transient(
        inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
    ) -> dict[str, Any]:
        raise KernelError("DEPENDENCY_UNAVAILABLE", retryable=True)

    registry["file.read_csv", "1.0.0"] = ExecutableNode(
        InstalledImplementation("1" * 64), transient
    )
    with pytest.raises(KernelError) as error:
        ExecutionKernel(registry).execute_node(
            document, "parse", {"artifact_id": "fixture"}, context()
        )
    assert error.value.retryable


def test_context_checks_cancel_and_lease_before_and_after_execution(
    registry: dict[tuple[str, str], ExecutableNode], document: dict[str, Any]
) -> None:
    ctx = NodeContext(uuid4(), uuid4(), uuid4(), uuid4(), cancelled=lambda: True)
    with pytest.raises(KernelError) as error:
        ExecutionKernel(registry).execute_node(document, "parse", {"artifact_id": "fixture"}, ctx)
    assert error.value.code == "EXECUTION_CANCELLED"
    ctx = NodeContext(uuid4(), uuid4(), uuid4(), uuid4(), heartbeat=lambda: False)
    with pytest.raises(KernelError) as error:
        ExecutionKernel(registry).execute_node(document, "parse", {"artifact_id": "fixture"}, ctx)
    assert error.value.code == "LEASE_LOST"
    checks = iter([False, True])
    ctx = NodeContext(uuid4(), uuid4(), uuid4(), uuid4(), cancelled=lambda: next(checks))
    with pytest.raises(KernelError) as error:
        ExecutionKernel(registry).execute_node(document, "parse", {"artifact_id": "fixture"}, ctx)
    assert error.value.code == "EXECUTION_CANCELLED"


def test_kernel_and_default_context_support_spawn_serialization(kernel: ExecutionKernel) -> None:
    assert (
        pickle.loads(pickle.dumps(kernel)).installed_implementations()
        == kernel.installed_implementations()
    )
    original = context()
    assert pickle.loads(pickle.dumps(original)) == original


@pytest.mark.parametrize("value", [0, False, "", None, [], {}])
def test_workflow_literal_outputs_preserve_falsy_values_without_defaults(
    kernel: ExecutionKernel, document: dict[str, Any], value: Any
) -> None:
    document["outputs"] = {"result": {"source": "literal", "value": value}}
    completed: dict[str, dict[str, Any]] = {node["id"]: {} for node in document["nodes"]}
    assert kernel.resolve_outputs(document, {"sales_file": "fixture"}, completed, uuid4()) == {
        "result": value
    }


@pytest.mark.parametrize(
    "binding",
    [
        {"source": "iteration", "pointer": "/value"},
        {"source": "system", "key": "scheduled_occurrence_time"},
        {"source": "node", "node_id": "pdf", "pointer": "/artifact_id"},
    ],
)
def test_unavailable_scope_system_values_and_forward_sources_are_rejected(
    kernel: ExecutionKernel, document: dict[str, Any], binding: dict[str, Any]
) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = binding
    with pytest.raises(KernelError) as error:
        kernel.resolve_node_inputs(document, "parse", {"sales_file": "fixture"}, {}, uuid4())
    assert error.value.code == "WORKFLOW_SNAPSHOT_INVALID"


def test_unknown_node_cannot_select_a_handler(
    kernel: ExecutionKernel, document: dict[str, Any]
) -> None:
    with pytest.raises(KernelError) as error:
        kernel.execute_node(document, "missing", {"artifact_id": "fixture"}, context())
    assert error.value.code == "UNKNOWN_NODE"


def test_final_outputs_and_configured_lower_limits_remain_bounded(
    registry: dict[tuple[str, str], ExecutableNode], document: dict[str, Any]
) -> None:
    kernel = ExecutionKernel(registry, max_inline_bytes=64)
    assert kernel.validate_inputs(document, {"sales_file": "fixture"}) == {"sales_file": "fixture"}
    with pytest.raises(KernelError) as error:
        kernel.validate_inputs(document, {"sales_file": "x" * 100})
    assert error.value.code == "INPUT_LIMIT_EXCEEDED"
    document["outputs"] = {"result": {"source": "literal", "value": "x" * 100}}
    completed: dict[str, dict[str, Any]] = {node["id"]: {} for node in document["nodes"]}
    with pytest.raises(KernelError) as error:
        kernel.resolve_outputs(document, {"sales_file": "fixture"}, completed, uuid4())
    assert error.value.code == "OUTPUT_LIMIT_EXCEEDED"


def test_malformed_dependency_values_fail_with_safe_snapshot_errors(
    kernel: ExecutionKernel, snapshot: PublicationSnapshot
) -> None:
    with pytest.raises(KernelError) as error:
        kernel.verify_snapshot(
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            [{"private": float("nan")}],
        )
    assert error.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"


def test_registry_does_not_silently_use_a_new_manifest_for_old_executor_schemas(
    monkeypatch: pytest.MonkeyPatch,
    kernel: ExecutionKernel,
    snapshot: PublicationSnapshot,
) -> None:
    changed = copy.deepcopy(node_manifests())
    changed["file.read_csv", "1.0.0"]["default_timeout_seconds"] += 1
    monkeypatch.setattr("conceptflowai.workflows.documents.node_manifests", lambda: changed)
    fresh = publication_snapshot(snapshot.definition, 1, kernel.installed_implementations())
    with pytest.raises(KernelError) as error:
        verify(kernel, fresh)
    assert error.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"
