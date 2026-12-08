from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator

from conceptflowai.workflows import validate_workflow, workflow_definition_hash
from conceptflowai.workflows.validation import (
    node_manifests,
    workflow_schema,
)

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/workflow-schema/fixtures/sales-report.valid.json"
)


@pytest.fixture
def document() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(FIXTURE.read_text()))


def codes(document: Any) -> set[str]:
    return {issue.code for issue in validate_workflow(document).issues}


@pytest.mark.parametrize("case", json.loads(FIXTURE.with_name("rejection-cases.json").read_text()))
def test_shared_frontend_backend_rejection_corpus(
    document: dict[str, Any], case: dict[str, Any]
) -> None:
    parent = document
    for key in case["path"][:-1]:
        parent = parent[key]
    parent[case["path"][-1]] = case["value"]
    assert not validate_workflow(document).valid


def test_golden_workflow_and_registered_schemas_are_valid(document: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(workflow_schema())
    for manifest in node_manifests().values():
        for field in ("input_schema", "output_schema", "config_schema"):
            Draft202012Validator.check_schema(manifest[field])
        assert manifest["enabled_for_execution"] is True
        assert manifest["status"] == "implemented"
        assert manifest["implementation_digest_source"] == "server_registry"
        assert manifest["implementation_digest"] is None
    assert validate_workflow(document).valid


@pytest.mark.parametrize("field,value", [("graph_schema_version", "2.0"), ("unknown", True)])
def test_rejects_wrong_document_contract(document: dict[str, Any], field: str, value: Any) -> None:
    document[field] = value
    assert "INVALID_DOCUMENT" in codes(document)


def test_rejects_unsupported_node_and_version(document: dict[str, Any]) -> None:
    document["nodes"][0]["type_version"] = "9.0.0"
    assert "UNSUPPORTED_NODE" in codes(document)
    document["nodes"][0]["type"] = "python.custom"
    assert "UNSUPPORTED_NODE" in codes(document)


def test_rejects_duplicate_node_ids(document: dict[str, Any]) -> None:
    document["nodes"][1]["id"] = "parse"
    assert "DUPLICATE_NODE" in codes(document)


def test_rejects_unknown_entry_and_edge(document: dict[str, Any]) -> None:
    document["entry_node_id"] = "missing"
    document["edges"][0]["to"] = "missing"
    assert {"UNKNOWN_ENTRY", "UNKNOWN_EDGE_NODE"} <= codes(document)


def test_rejects_cycle(document: dict[str, Any]) -> None:
    document["edges"].append({"from": "download", "port": "success", "to": "parse"})
    assert "CYCLIC_GRAPH" in codes(document)


def test_rejects_unreachable_nodes(document: dict[str, Any]) -> None:
    document["edges"].pop()
    assert "UNREACHABLE_NODE" in codes(document)


def test_rejects_forks_and_joins(document: dict[str, Any]) -> None:
    document["edges"].append({"from": "parse", "port": "success", "to": "pdf"})
    assert "UNSUPPORTED_CONTROL_FLOW" in codes(document)


def test_parallel_join_requires_profile_and_distinct_upstream_steps() -> None:
    dag = json.loads(FIXTURE.with_name("parallel-join.valid.json").read_text())
    assert validate_workflow(dag).valid
    upstream = dag["edges"].pop()
    assert "INVALID_JOIN" in codes(dag)
    dag["edges"].extend([upstream, upstream])
    assert "INVALID_DOCUMENT" in codes(dag)
    dag["edges"].pop()
    dag["policy"]["max_parallel_steps"] = 1
    del dag["policy"]["execution_profile"]
    assert "UNSUPPORTED_CONTROL_FLOW" in codes(dag)


def test_rejects_unknown_control_port(document: dict[str, Any]) -> None:
    document["edges"][0]["port"] = "failure"
    assert "UNKNOWN_PORT" in codes(document)


def test_rejects_missing_and_invalid_node_configuration(document: dict[str, Any]) -> None:
    document["nodes"][0]["config"] = {"max_rows": 10001}
    assert "INVALID_NODE_CONFIG" in codes(document)


def test_accepts_distinct_metric_output_names(document: dict[str, Any]) -> None:
    document["nodes"][1]["config"]["metrics"].append(
        {"column": "revenue", "operation": "average", "output": "revenue_average"}
    )
    assert validate_workflow(document).valid


@pytest.mark.parametrize("value", [{}, {"unexpected": {"source": "literal", "value": "artifact"}}])
def test_rejects_missing_and_unknown_node_inputs(
    document: dict[str, Any], value: dict[str, Any]
) -> None:
    document["nodes"][0]["inputs"] = value
    assert "INVALID_NODE_INPUTS" in codes(document)


def test_rejects_forward_node_reference(document: dict[str, Any]) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = {
        "source": "node",
        "node_id": "pdf",
        "pointer": "/artifact_id",
    }
    assert "BINDING_NOT_AVAILABLE" in codes(document)


def test_rejects_unknown_binding_producer(document: dict[str, Any]) -> None:
    document["nodes"][1]["inputs"]["table_artifact"]["node_id"] = "missing"
    assert "UNKNOWN_BINDING_NODE" in codes(document)


@pytest.mark.parametrize("pointer", ["/missing", "/sales_file/missing"])
def test_rejects_unknown_input_pointer(document: dict[str, Any], pointer: str) -> None:
    document["nodes"][0]["inputs"]["artifact_id"]["pointer"] = pointer
    assert "UNRESOLVED_BINDING" in codes(document)


def test_rejects_optional_required_binding(document: dict[str, Any]) -> None:
    document["input_schema"]["required"] = []
    assert "UNRESOLVED_BINDING" in codes(document)


def test_resolves_escaped_json_pointer(document: dict[str, Any]) -> None:
    document["input_schema"]["properties"]["sales/file~id"] = document["input_schema"][
        "properties"
    ].pop("sales_file")
    document["input_schema"]["required"] = ["sales/file~id"]
    document["nodes"][0]["inputs"]["artifact_id"]["pointer"] = "/sales~1file~0id"
    assert validate_workflow(document).valid


def test_rejects_binding_type_mismatch(document: dict[str, Any]) -> None:
    document["nodes"][2]["inputs"]["metrics"] = {
        "source": "node",
        "node_id": "parse",
        "pointer": "/table_artifact",
    }
    assert "BINDING_TYPE_MISMATCH" in codes(document)


def test_rejects_statically_known_array_item_type_mismatch(document: dict[str, Any]) -> None:
    document["input_schema"]["properties"]["metrics"] = {
        "type": "array",
        "items": {"type": "string"},
    }
    document["input_schema"]["required"].append("metrics")
    document["nodes"][2]["inputs"]["metrics"] = {"source": "input", "pointer": "/metrics"}
    assert "BINDING_TYPE_MISMATCH" in codes(document)


@pytest.mark.parametrize("literal", [None, 0, False, "", ["artifact"]])
def test_literal_preserves_types_and_constraints(document: dict[str, Any], literal: Any) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = {"source": "literal", "value": literal}
    assert "BINDING_TYPE_MISMATCH" in codes(document)


def test_valid_literal_binding(document: dict[str, Any]) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = {
        "source": "literal",
        "value": "artifact_owned_at_runtime",
    }
    assert validate_workflow(document).valid


@pytest.mark.parametrize(
    "binding",
    [
        {"source": "system", "key": "api_key"},
        {"source": "expression", "code": "__import__('os')"},
        {"source": "input", "pointer": "/bad~2token"},
    ],
)
def test_rejects_executable_and_secret_bindings(
    document: dict[str, Any], binding: dict[str, Any]
) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = binding
    assert "INVALID_DOCUMENT" in codes(document)


@pytest.mark.parametrize(
    "binding",
    [
        {"source": "iteration", "pointer": ""},
        {"source": "system", "key": "scheduled_occurrence_time"},
    ],
)
def test_rejects_unavailable_binding_context(
    document: dict[str, Any], binding: dict[str, Any]
) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = binding
    assert "UNSUPPORTED_BINDING" in codes(document)


def test_rejects_remote_schema_reference_without_fetching(document: dict[str, Any]) -> None:
    document["input_schema"]["properties"]["sales_file"] = {
        "$ref": "http://169.254.169.254/private"
    }
    assert "UNSUPPORTED_INPUT_SCHEMA" in codes(document)


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object"},
        {"type": ["string", "null"]},
        {"type": "object", "properties": {"file": True}, "additionalProperties": False},
        {"type": "array", "items": True},
    ],
)
def test_rejects_unsupported_input_schema_features(document: dict[str, Any], schema: Any) -> None:
    document["input_schema"] = schema
    assert "UNSUPPORTED_INPUT_SCHEMA" in codes(document)


def test_rejects_missing_required_schema_property(document: dict[str, Any]) -> None:
    document["input_schema"]["required"].append("missing")
    assert "INVALID_INPUT_SCHEMA" in codes(document)


def test_rejects_external_connections_in_manual_profile(document: dict[str, Any]) -> None:
    document["connection_bindings"]["email"] = "conn_other_workspace"
    assert "UNSUPPORTED_CONNECTIONS" in codes(document)


@pytest.mark.parametrize(
    "field,value",
    [
        ("run_timeout_seconds", 1801),
        ("max_attempts", 4),
        ("max_external_actions", -1),
        ("max_external_actions", 101),
        ("max_parallel_steps", 2),
    ],
)
def test_enforces_profile_limits(document: dict[str, Any], field: str, value: int) -> None:
    document["policy"][field] = value
    assert "INVALID_DOCUMENT" in codes(document)


@pytest.mark.parametrize("budget", [0, 1, 100])
def test_accepts_bounded_external_action_budgets_in_the_document_contract(
    document: dict[str, Any], budget: int
) -> None:
    document["policy"]["max_external_actions"] = budget
    assert Draft202012Validator(workflow_schema()).is_valid(document)
    assert validate_workflow(document).valid


def test_rejects_nonfinite_json_and_oversized_document(document: dict[str, Any]) -> None:
    document["ui"]["bad"] = float("nan")
    assert codes(document) == {"DOCUMENT_LIMIT_EXCEEDED"}
    document["ui"]["bad"] = "a" * 1_048_576
    assert codes(document) == {"DOCUMENT_LIMIT_EXCEEDED"}


@pytest.mark.parametrize("value", [{1: "numeric-key"}, {True: "boolean-key"}, ("tuple",), {"set"}])
def test_rejects_non_json_python_values(document: dict[str, Any], value: Any) -> None:
    document["ui"]["invalid"] = value
    assert codes(document) == {"DOCUMENT_LIMIT_EXCEEDED"}


def test_rejects_deeply_nested_json(document: dict[str, Any]) -> None:
    current = document["ui"]
    for _ in range(33):
        current["child"] = {}
        current = current["child"]
    assert codes(document) == {"DOCUMENT_LIMIT_EXCEEDED"}


def test_hash_excludes_display_and_identity_fields(document: dict[str, Any]) -> None:
    original = workflow_definition_hash(document)
    document["ui"] = {"positions": {}}
    document["name"] = "Renamed"
    document["description"] = "Display change"
    document["workflow_id"] = "wf_copied"
    document["revision"] = 2
    document["nodes"][0]["label"] = "New display label"
    assert workflow_definition_hash(document) == original


def test_hash_changes_for_behavior_and_is_order_independent(document: dict[str, Any]) -> None:
    original = workflow_definition_hash(document)
    reordered = dict(reversed(list(document.items())))
    assert workflow_definition_hash(reordered) == original
    changed = copy.deepcopy(document)
    changed["nodes"][0]["config"]["max_rows"] = 100
    assert workflow_definition_hash(changed) != original


def test_invalid_document_cannot_be_fingerprinted(document: dict[str, Any]) -> None:
    document["graph_schema_version"] = "2.0"
    with pytest.raises(ValueError, match="invalid"):
        workflow_definition_hash(document)


@pytest.mark.parametrize("case", json.loads(FIXTURE.with_name("advanced-cases.json").read_text()))
def test_shared_structured_branch_and_binding_cases(case: dict[str, Any]) -> None:
    result = validate_workflow(case["document"])
    assert result.valid is case["valid"], case["name"]
    assert set(case.get("codes", [])) <= {issue.code for issue in result.issues}, case["name"]


@pytest.mark.parametrize("case", json.loads(FIXTURE.with_name("xlsx-cases.json").read_text()))
def test_shared_xlsx_source_contract(case: dict[str, Any]) -> None:
    result = validate_workflow(case["document"])
    assert result.valid is case["valid"], case["name"]
    assert set(case["codes"]) <= {issue.code for issue in result.issues}


@pytest.mark.parametrize(
    "case", json.loads(FIXTURE.with_name("aggregation-cases.json").read_text())
)
def test_shared_versioned_aggregation_contract(
    document: dict[str, Any], case: dict[str, Any]
) -> None:
    for update in case["updates"]:
        parent = document
        for key in update["path"][:-1]:
            parent = parent[key]
        parent[update["path"][-1]] = copy.deepcopy(update["value"])
    result = validate_workflow(document)
    assert result.valid is case["valid"], case["name"]
    assert set(case["codes"]) <= {issue.code for issue in result.issues}, case["name"]
