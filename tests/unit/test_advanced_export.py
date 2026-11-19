"""Portable advanced contracts retain structure while removing private operands."""

import copy
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    admit_draft,
    canonical_hash,
    export_package,
)
from conceptflowai.workflows.validation import validate_workflow

FIXTURES = Path(__file__).parents[2] / "packages/workflow-schema/fixtures"


def workflow(name: str = "branch-report.valid.json") -> dict[str, Any]:
    return admit_draft(json.loads((FIXTURES / name).read_text()), uuid4())


def unresolved_schema(package: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
    assert set(binding) == {"source", "pointer"}
    assert binding["source"] == "input"
    key = binding["pointer"].removeprefix("/")
    assert key in package["definition"]["input_schema"]["required"]
    return package["definition"]["input_schema"]["properties"][key]  # type: ignore[no-any-return]


def test_branch_export_resolves_local_config_refs_and_preserves_control_contract() -> None:
    document = workflow()
    before = copy.deepcopy(document)
    package = export_package(document)
    definition = package["definition"]
    gate, _, _, merge = definition["nodes"][:4]

    assert package["compatibility"]["profile"] == "structured_workflow_contract_v1"
    assert gate["config"]["merge_node_id"] == "merge"
    assert gate["config"]["condition"]["op"] == "gt"
    assert gate["config"]["condition"]["left"] == {"source": "input", "pointer": "/threshold"}
    assert unresolved_schema(package, gate["config"]["condition"]["right"]) == {"type": "integer"}
    assert merge["config"]["branch_node_id"] == "gate"
    assert definition["edges"] == document["edges"]
    assert validate_workflow(definition).valid
    assert package["compatibility"]["unresolved_literal_bindings"] == ["node:gate:condition:right"]
    assert package["compatibility"]["unresolved_default_bindings"] == []
    assert document == before
    assert package == export_package(document)
    unsigned = copy.deepcopy(package)
    assert unsigned.pop("document_hash") == canonical_hash(unsigned)


def test_resource_like_node_and_output_defaults_become_required_form_inputs() -> None:
    document = workflow("sales-report.valid.json")
    document["nodes"][0]["inputs"]["artifact_id"] = {
        "source": "input",
        "pointer": "/sales_file",
        "optional": True,
        "default": "PRIVATE-INPUT-ARTIFACT",
    }
    document["outputs"]["report"].update(optional=True, default="PRIVATE-OUTPUT-ARTIFACT")
    original = copy.deepcopy(document)
    package = export_package(document)

    assert "PRIVATE" not in json.dumps(package)
    input_schema = unresolved_schema(
        package, package["definition"]["nodes"][0]["inputs"]["artifact_id"]
    )
    output_schema = unresolved_schema(package, package["definition"]["outputs"]["report"])
    assert input_schema == output_schema == {"type": "string", "minLength": 1, "maxLength": 200}
    assert package["compatibility"]["unresolved_default_bindings"] == [
        "node:parse:artifact_id",
        "output:report",
    ]
    assert package["compatibility"]["unresolved_literal_bindings"] == []
    assert validate_workflow(package["definition"]).valid
    assert document == original
    assert package == export_package(document)


def test_optional_output_uses_its_declared_numeric_source_type() -> None:
    document = workflow()
    document["outputs"]["threshold"] = {
        "source": "input",
        "pointer": "/threshold",
        "optional": True,
        "default": 987654,
    }
    package = export_package(document)
    assert unresolved_schema(package, package["definition"]["outputs"]["threshold"]) == {
        "type": "integer",
        "minimum": 0,
    }
    assert "987654" not in json.dumps(package)
    assert validate_workflow(package["definition"]).valid


def test_nested_condition_literals_and_defaults_are_redacted_without_changing_ast() -> None:
    document = workflow()
    document["nodes"][0]["config"]["condition"] = {
        "op": "and",
        "args": [
            {
                "op": "eq",
                "left": {
                    "source": "input",
                    "pointer": "/optional_note",
                    "optional": True,
                    "default": "PRIVATE-CONDITION-FALLBACK",
                },
                "right": {"source": "literal", "value": "PRIVATE-CONDITION-LITERAL"},
            },
            {"op": "not", "arg": {"op": "exists", "value": {"source": "literal", "value": 0}}},
        ],
    }
    assert validate_workflow(document).valid
    package = export_package(document)
    condition = package["definition"]["nodes"][0]["config"]["condition"]

    assert "PRIVATE" not in json.dumps(package)
    assert condition["op"] == "and"
    assert condition["args"][0]["op"] == "eq"
    assert condition["args"][1]["op"] == "not"
    assert condition["args"][1]["arg"]["op"] == "exists"
    assert unresolved_schema(package, condition["args"][0]["left"]) == {
        "type": "string",
        "minLength": 1,
    }
    assert unresolved_schema(package, condition["args"][0]["right"]) == {"type": "string"}
    assert unresolved_schema(package, condition["args"][1]["arg"]["value"]) == {"type": "integer"}
    assert package["compatibility"]["unresolved_default_bindings"] == [
        "node:gate:condition:args:0:left"
    ]
    assert package["compatibility"]["unresolved_literal_bindings"] == [
        "node:gate:condition:args:0:right",
        "node:gate:condition:args:1:arg:value",
    ]
    assert validate_workflow(package["definition"]).valid


def test_merge_dynamic_schema_types_inputs_and_outputs_without_private_annotations() -> None:
    document = workflow()
    merge = document["nodes"][3]
    merge["config"]["value_schema"].update(
        enum=["PRIVATE-MERGE-SAMPLE"],
        const="PRIVATE-MERGE-SAMPLE",
        description="PRIVATE-MERGE-NOTE",
        title="PRIVATE-MERGE-TITLE",
    )
    merge["inputs"]["true_value"] = {"source": "literal", "value": "PRIVATE-MERGE-SAMPLE"}
    document["outputs"]["merged"] = {
        "source": "node",
        "node_id": "merge",
        "pointer": "/value",
        "optional": True,
        "default": "PRIVATE-MERGE-SAMPLE",
    }
    package = export_package(document)
    expected = {"type": "string", "minLength": 1, "maxLength": 200}
    exported_merge = package["definition"]["nodes"][3]

    assert "PRIVATE" not in json.dumps(package)
    assert exported_merge["config"]["value_schema"] == expected
    assert unresolved_schema(package, exported_merge["inputs"]["true_value"]) == expected
    assert unresolved_schema(package, package["definition"]["outputs"]["merged"]) == expected
    assert validate_workflow(package["definition"]).valid


@pytest.mark.parametrize(
    ("value", "schema"),
    [
        ("PRIVATE-STRING", {"type": "string"}),
        (987654, {"type": "integer"}),
        (9876.5, {"type": "number"}),
        (True, {"type": "boolean"}),
        (None, {"type": "null"}),
        ([987654, 9876.5], {"type": "array", "items": {"type": "number"}}),
        ([[True]], {"type": "array", "items": {"type": "array", "items": {"type": "boolean"}}}),
    ],
)
def test_literal_outputs_use_value_free_unambiguous_types(
    value: Any, schema: dict[str, Any]
) -> None:
    document = workflow("sales-report.valid.json")
    document["outputs"]["literal"] = {"source": "literal", "value": value}
    package = export_package(document)
    assert unresolved_schema(package, package["definition"]["outputs"]["literal"]) == schema
    assert package["compatibility"]["unresolved_literal_bindings"] == ["output:literal"]
    assert validate_workflow(package["definition"]).valid
    assert "PRIVATE" not in json.dumps(package)


@pytest.mark.parametrize("value", [{"sample": "PRIVATE-VALUE"}, {}, [], ["PRIVATE", 123]])
@pytest.mark.parametrize("location", ["output", "condition"])
def test_ambiguous_literal_types_fail_with_classified_non_private_error(
    value: Any, location: str
) -> None:
    document = workflow()
    if location == "output":
        document["outputs"]["literal"] = {"source": "literal", "value": value}
    else:
        document["nodes"][0]["config"]["condition"] = {
            "op": "eq",
            "left": {"source": "literal", "value": value},
            "right": {"source": "literal", "value": value},
        }
    with pytest.raises(WorkflowDocumentError) as error:
        export_package(document)
    assert error.value.code == "EXPORT_SCHEMA_INVALID"
    assert error.value.status == 422
    assert "PRIVATE" not in str(error.value)


def test_open_object_destination_for_literal_cannot_be_exported_as_a_form_schema() -> None:
    document = workflow("sales-report.valid.json")
    document["nodes"][2]["inputs"]["metrics"] = {
        "source": "literal",
        "value": [{"column": "PRIVATE-SAMPLE"}],
    }
    with pytest.raises(WorkflowDocumentError) as error:
        export_package(document)
    assert error.value.code == "EXPORT_SCHEMA_INVALID"
    assert "PRIVATE" not in str(error.value)


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "array", "items": False},
        {"type": "object", "properties": [], "additionalProperties": False},
        {"type": "object", "properties": {"invalid": False}, "additionalProperties": False},
        {"type": "string", "minLength": "PRIVATE-SAMPLE"},
    ],
)
def test_malformed_dynamic_form_schemas_fail_without_type_errors(schema: dict[str, Any]) -> None:
    document = workflow()
    document["nodes"][3]["config"]["value_schema"] = schema
    with pytest.raises(WorkflowDocumentError) as error:
        export_package(document)
    assert error.value.code == "EXPORT_SCHEMA_INVALID"
    assert "PRIVATE" not in str(error.value)


def test_unresolved_names_do_not_overwrite_existing_declared_form_fields() -> None:
    document = workflow("sales-report.valid.json")
    alias = "node:parse:artifact_id"
    existing = "unresolved_" + hashlib.sha256(alias.encode()).hexdigest()[:16]
    document["input_schema"]["properties"][existing] = {"type": "integer"}
    document["nodes"][0]["inputs"]["artifact_id"] = {
        "source": "literal",
        "value": "PRIVATE-ARTIFACT",
    }
    package = export_package(document)
    assert package["definition"]["input_schema"]["properties"][existing] == {"type": "integer"}
    binding = package["definition"]["nodes"][0]["inputs"]["artifact_id"]
    assert binding["pointer"] == f"/{existing}_1"
    assert unresolved_schema(package, binding)["type"] == "string"
    assert package == export_package(document)


def test_malformed_merge_schema_in_earlier_condition_is_a_classified_error() -> None:
    document = workflow()
    document["nodes"][3]["config"]["value_schema"] = {
        "type": "object",
        "properties": [],
        "additionalProperties": False,
    }
    document["nodes"][0]["config"]["condition"] = {
        "op": "eq",
        "left": {
            "source": "node",
            "node_id": "merge",
            "pointer": "/value/sample",
            "optional": True,
            "default": "PRIVATE-SAMPLE",
        },
        "right": {"source": "literal", "value": "PRIVATE-SAMPLE"},
    }
    with pytest.raises(WorkflowDocumentError) as error:
        export_package(document)
    assert error.value.code == "EXPORT_SCHEMA_INVALID"
    assert "PRIVATE" not in str(error.value)


def test_linear_export_keeps_its_existing_profile() -> None:
    assert export_package(workflow("sales-report.valid.json"))["compatibility"]["profile"] == (
        "linear_report_contract_v1"
    )
