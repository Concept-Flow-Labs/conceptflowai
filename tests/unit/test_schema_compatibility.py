import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from conceptflowai.workflows import validation as workflow_validation
from conceptflowai.workflows.schema_compatibility import is_schema_assignable
from conceptflowai.workflows.validation import _compatible_types

FIXTURES = Path(__file__).resolve().parents[2] / "packages/workflow-schema/fixtures"


@pytest.mark.parametrize(
    "case",
    json.loads((FIXTURES / "schema-compatibility.v1.cases.json").read_text()),
    ids=lambda case: case["name"],
)
def test_shared_schema_assignability(case: dict[str, Any]) -> None:
    assert is_schema_assignable(case["source"], case["target"]) is case["assignable"]


@pytest.mark.parametrize(
    "case",
    json.loads((FIXTURES / "python-function.v1.cases.json").read_text()),
    ids=lambda case: case["name"],
)
def test_shared_function_workflow_schemas(case: dict[str, Any]) -> None:
    result = workflow_validation.validate_workflow(case["document"])
    assert result.valid is case["valid"]
    assert set(case["codes"]) <= {issue.code for issue in result.issues}


def closed(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


@pytest.mark.parametrize("kind", ["string", "number", "integer", "boolean", "null"])
def test_identical_primitive_types_are_assignable(kind: str) -> None:
    assert is_schema_assignable({"type": kind}, {"type": kind})


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ({"type": "integer"}, {"type": "number"}, True),
        ({"type": "number"}, {"type": "integer"}, False),
        ({"type": "string"}, {"type": "number"}, False),
        ({"type": "boolean"}, {"type": "integer"}, False),
        ({}, {"type": "string"}, False),
        ({"type": "string"}, {}, True),
        ({}, {}, True),
    ],
)
def test_type_direction_and_unconstrained_ports(
    source: dict[str, Any], target: dict[str, Any], expected: bool
) -> None:
    assert is_schema_assignable(source, target) is expected


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ({"type": "integer", "minimum": 1}, {"type": "number", "minimum": 0}, True),
        ({"type": "integer"}, {"type": "integer", "minimum": 0}, False),
        ({"type": "number", "maximum": 10}, {"type": "number", "maximum": 9}, False),
        ({"type": "number", "minimum": 0}, {"type": "number", "minimum": 1}, False),
        ({"type": "integer", "minimum": 0.1}, {"type": "number", "minimum": 1}, True),
        ({"type": "integer", "maximum": 3.9}, {"type": "number", "maximum": 3}, True),
        ({"type": "integer", "minimum": 1, "maximum": 1}, {"type": "integer", "const": 1}, True),
        ({"type": "number", "minimum": 1, "maximum": 1}, {"type": "integer"}, True),
        ({"type": "number", "minimum": 1, "maximum": 0}, {"type": "string"}, True),
        ({"type": "integer", "minimum": 0.1, "maximum": 0.9}, {"type": "string"}, True),
    ],
)
def test_numeric_bounds_and_integer_domain(
    source: dict[str, Any], target: dict[str, Any], expected: bool
) -> None:
    assert is_schema_assignable(source, target) is expected


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ({"minLength": 2, "maxLength": 5}, {"minLength": 1, "maxLength": 6}, True),
        ({"minLength": 1}, {"minLength": 2}, False),
        ({"maxLength": 8}, {"maxLength": 7}, False),
        ({}, {"maxLength": 10}, False),
        ({}, {"minLength": 1}, False),
        ({"maxLength": 0}, {"const": ""}, True),
    ],
)
def test_string_constraints(source: dict[str, Any], target: dict[str, Any], expected: bool) -> None:
    assert (
        is_schema_assignable({"type": "string", **source}, {"type": "string", **target}) is expected
    )


@pytest.mark.parametrize(
    "kind,source,target,expected",
    [
        ("string", {"minLength": 0.0}, {}, True),
        ("string", {"maxLength": 2.0}, {"maxLength": 1.0}, False),
        ("string", {"minLength": 2.0}, {"minLength": 1.0}, True),
        ("array", {"maxItems": 1.0}, {"uniqueItems": True}, True),
        ("array", {"minItems": 0.0}, {"minItems": 1.0}, False),
        ("array", {"minItems": 2.0}, {"minItems": 1.0}, True),
    ],
)
def test_integral_json_numbers_are_valid_length_keywords(
    kind: str, source: dict[str, Any], target: dict[str, Any], expected: bool
) -> None:
    base = {"type": kind, **({"items": {"type": "integer"}} if kind == "array" else {})}
    assert is_schema_assignable({**base, **source}, {**base, **target}) is expected


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ({"enum": ["a", "b"]}, {"enum": ["b", "a", "c"]}, True),
        ({"enum": ["a", "c"]}, {"enum": ["a", "b"]}, False),
        ({"const": "a"}, {"enum": ["a", "b"]}, True),
        ({"enum": ["a"]}, {"const": "a"}, True),
        ({}, {"enum": ["a"]}, False),
        ({"const": "a"}, {"minLength": 2}, False),
        ({"enum": ["a", "long"], "minLength": 2}, {"const": "long"}, True),
        ({"const": "a", "enum": ["b"]}, {"const": "anything"}, True),
    ],
)
def test_finite_sources_obey_all_source_and_target_constraints(
    source: dict[str, Any], target: dict[str, Any], expected: bool
) -> None:
    assert (
        is_schema_assignable({"type": "string", **source}, {"type": "string", **target}) is expected
    )


def test_json_enum_equality_distinguishes_booleans_from_numbers() -> None:
    assert not is_schema_assignable(
        {"type": "boolean", "const": True}, {"type": "integer", "enum": [1]}
    )
    assert not is_schema_assignable({"type": "boolean"}, {"type": "boolean", "enum": [True]})
    assert is_schema_assignable({"type": "null"}, {"type": "null", "const": None})


@pytest.mark.parametrize(
    "source_extra,target_extra,expected",
    [
        ({"minItems": 2, "maxItems": 4}, {"minItems": 1, "maxItems": 5}, True),
        ({"maxItems": 6}, {"maxItems": 5}, False),
        ({}, {"minItems": 1}, False),
        ({"uniqueItems": True}, {"uniqueItems": True}, True),
        ({}, {"uniqueItems": True}, False),
        ({"maxItems": 1}, {"uniqueItems": True}, True),
        ({"uniqueItems": True}, {}, True),
    ],
)
def test_array_lengths_and_uniqueness(
    source_extra: dict[str, Any], target_extra: dict[str, Any], expected: bool
) -> None:
    source = {"type": "array", "items": {"type": "integer"}, **source_extra}
    target = {"type": "array", "items": {"type": "number"}, **target_extra}
    assert is_schema_assignable(source, target) is expected


def test_array_items_are_recursive_and_empty_arrays_do_not_require_item_compatibility() -> None:
    assert not is_schema_assignable(
        {"type": "array", "items": {"type": "string"}},
        {"type": "array", "items": {"type": "number"}},
    )
    assert is_schema_assignable(
        {"type": "array", "items": {"type": "string"}, "maxItems": 0},
        {"type": "array", "items": {"type": "number"}},
    )
    assert is_schema_assignable(
        {"type": "array", "items": closed({"x": {"type": "integer", "minimum": 2}})},
        {"type": "array", "items": closed({"x": {"type": "number", "minimum": 1}})},
    )


def test_extra_source_properties_are_rejected_by_closed_target() -> None:
    source = closed({"x": {"type": "string"}, "extra": {"type": "integer"}})
    target = closed({"x": {"type": "string"}})
    assert not is_schema_assignable(source, target)
    source["required"] = ["x"]
    assert not is_schema_assignable(source, target)
    target["additionalProperties"] = True
    assert is_schema_assignable(source, target)


def test_required_destination_properties_must_always_exist() -> None:
    assert not is_schema_assignable(
        closed({"x": {"type": "string"}}, []), closed({"x": {"type": "string"}})
    )
    assert is_schema_assignable(
        closed({"x": {"type": "string"}}), closed({"x": {"type": "string"}}, [])
    )


def test_present_optional_properties_must_match_types_and_constraints() -> None:
    target = closed({"x": {"type": "string", "minLength": 2}}, [])
    assert not is_schema_assignable(closed({"x": {"type": "integer"}}, []), target)
    assert not is_schema_assignable(closed({"x": {"type": "string"}}, []), target)
    assert is_schema_assignable(closed({"x": {"type": "string", "minLength": 3}}, []), target)
    assert is_schema_assignable(closed({}), target)


def test_open_source_cannot_sneak_constrained_properties_into_target() -> None:
    source = {"type": "object"}
    assert not is_schema_assignable(source, closed({"x": {"type": "string"}}, []))
    assert not is_schema_assignable(
        source, {"type": "object", "properties": {"x": {"type": "string"}}}
    )
    assert is_schema_assignable(source, {"type": "object", "properties": {"x": {}}})


def test_nested_optional_object_properties_are_checked() -> None:
    source = closed({"nested": closed({"x": {"type": "string"}}, [])}, [])
    target = closed({"nested": closed({"x": {"type": "integer"}}, [])}, [])
    assert not is_schema_assignable(source, target)


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "pattern": "^a"},
        {"$ref": "https://invalid.example/schema"},
        {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        {"type": ["string", "null"]},
        {"type": "array"},
        {"type": "array", "items": False},
        {"type": "object", "additionalProperties": {"type": "string"}},
        {"type": "object", "required": ["missing"], "additionalProperties": False},
        {"type": "string", "minLength": -1},
        {"type": "string", "minLength": True},
        {"type": "number", "minimum": math.inf},
        {"type": "number", "const": math.nan},
        {"enum": ["untyped"]},
        {"type": "string", "minimum": 1},
    ],
)
def test_unsupported_or_malformed_schemas_fail_closed(schema: dict[str, Any]) -> None:
    assert not is_schema_assignable(schema, {})
    assert not is_schema_assignable({}, schema)


def test_cyclic_or_excessively_nested_schema_is_rejected_without_recursion_error() -> None:
    cyclic: dict[str, Any] = {"type": "array"}
    cyclic["items"] = cyclic
    assert not is_schema_assignable(cyclic, {})
    nested: dict[str, Any] = {"type": "string"}
    for _ in range(40):
        nested = {"type": "array", "items": nested}
    assert not is_schema_assignable(nested, {})


def test_annotations_do_not_change_assignment_and_inputs_are_unchanged() -> None:
    source = {"type": "string", "title": "Source", "minLength": 2}
    target = {"type": "string", "description": "Target", "minLength": 1}
    before = copy.deepcopy((source, target))
    assert is_schema_assignable(source, target)
    assert (source, target) == before
    assert _compatible_types(source, target)


def test_empty_enum_has_an_empty_domain_under_draft_2020_12() -> None:
    assert is_schema_assignable({"type": "string", "enum": []}, {"type": "number"})


def test_proven_assignments_validate_every_sample_admitted_by_source() -> None:
    samples: list[Any] = [
        None,
        False,
        True,
        -1,
        0,
        1,
        1.5,
        "",
        "x",
        "long",
        [],
        [0],
        [0, 0],
        {},
        {"x": 1},
        {"x": "x"},
        {"x": 1, "extra": 2},
    ]
    schemas: list[dict[str, Any]] = [
        {},
        {"type": "boolean"},
        {"type": "boolean", "enum": [True]},
        {"type": "null"},
        {"type": "integer"},
        {"type": "integer", "minimum": 0},
        {"type": "number"},
        {"type": "string"},
        {"type": "string", "minLength": 1, "maxLength": 3},
        {"type": "string", "enum": ["", "x"]},
        {"type": "array", "items": {"type": "integer"}},
        {"type": "array", "items": {"type": "integer"}, "uniqueItems": True},
        {"type": "object"},
        closed({"x": {"type": "integer"}}),
        closed({"x": {"type": "string"}}, []),
        closed({}),
    ]
    for source in schemas:
        for target in schemas:
            if is_schema_assignable(source, target):
                admitted = Draft202012Validator(source)
                expected = Draft202012Validator(target)
                assert all(
                    expected.is_valid(value) for value in samples if admitted.is_valid(value)
                ), (source, target)


@pytest.fixture
def function_document(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    manifests = dict(workflow_validation.node_manifests())
    manifest = copy.deepcopy(manifests["file.read_csv", "1.0.0"])
    manifest["type"] = "python.function"
    manifest["input_schema"] = closed({"value": {}})
    manifest["output_schema"] = closed({"value": {}})
    manifest["config_schema"] = {"type": "object"}
    manifests["python.function", "1.0.0"] = manifest
    monkeypatch.setattr(workflow_validation, "node_manifests", lambda: manifests)
    source = "def main(inputs):\n    return inputs\n"
    return {
        "graph_schema_version": "1.0",
        "workflow_id": "wf_typed_function",
        "revision": 0,
        "name": "Typed JSON function",
        "description": "Schema-only fixture; no Python execution.",
        "entry_node_id": "function",
        "input_schema": closed({"text": {"type": "string", "minLength": 2, "maxLength": 8}}),
        "nodes": [
            {
                "id": "function",
                "type": "python.function",
                "type_version": "1.0.0",
                "label": "Function",
                "inputs": {"value": {"source": "input", "pointer": "/text"}},
                "config": {
                    "source": source,
                    "input_schema": {"type": "string", "minLength": 1, "maxLength": 10},
                    "output_schema": {"type": "string", "minLength": 1, "maxLength": 10},
                    "approved_source_hash": hashlib.sha256(source.encode()).hexdigest(),
                },
            }
        ],
        "edges": [],
        "connection_bindings": {},
        "policy": {
            "run_timeout_seconds": 60,
            "max_parallel_steps": 1,
            "max_attempts": 1,
            "max_ai_tokens": 0,
            "max_external_actions": 0,
        },
        "outputs": {"result": {"source": "node", "node_id": "function", "pointer": "/value"}},
    }


def test_function_config_schemas_define_closed_value_ports(
    function_document: dict[str, Any],
) -> None:
    node = function_document["nodes"][0]
    manifest = workflow_validation.node_manifests()["python.function", "1.0.0"]
    inputs, outputs = workflow_validation.effective_node_schemas(node, manifest)
    assert inputs == closed({"value": node["config"]["input_schema"]})
    assert outputs == closed({"value": node["config"]["output_schema"]})
    assert Draft202012Validator(inputs).is_valid({"value": "hello"})
    assert not Draft202012Validator(inputs).is_valid({"value": ""})
    assert not Draft202012Validator(outputs).is_valid({"value": "ok", "extra": True})
    assert workflow_validation._effective_schemas(node, manifest) == (inputs, outputs)
    assert workflow_validation.validate_workflow(function_document).valid


def test_function_binding_is_checked_against_its_declared_schema(
    function_document: dict[str, Any],
) -> None:
    function_document["nodes"][0]["config"]["input_schema"] = {"type": "integer"}
    issues = workflow_validation.validate_workflow(function_document).issues
    assert any(issue.code == "BINDING_TYPE_MISMATCH" for issue in issues)


@pytest.mark.parametrize("field", ["input_schema", "output_schema"])
@pytest.mark.parametrize("schema", [{}, {"type": "string", "pattern": "^x"}, False])
def test_function_embedded_schemas_must_use_supported_dialect(
    function_document: dict[str, Any], field: str, schema: Any
) -> None:
    node = function_document["nodes"][0]
    node["config"][field] = schema
    result = workflow_validation.validate_workflow(function_document)
    assert not result.valid
    assert any(issue.path == "/nodes/0/config/" + field for issue in result.issues)
    manifest = workflow_validation.node_manifests()["python.function", "1.0.0"]
    assert workflow_validation.effective_node_schemas(node, manifest) == (
        manifest["input_schema"],
        manifest["output_schema"],
    )


def test_function_output_binding_uses_its_declared_nested_schema(
    function_document: dict[str, Any],
) -> None:
    function_document["nodes"][0]["config"]["output_schema"] = closed(
        {"answer": {"type": "integer"}}
    )
    function_document["outputs"]["result"]["pointer"] = "/value/answer"
    assert workflow_validation.validate_workflow(function_document).valid
    function_document["outputs"]["result"]["pointer"] = "/value/missing"
    assert any(
        issue.code == "UNRESOLVED_BINDING"
        for issue in workflow_validation.validate_workflow(function_document).issues
    )
