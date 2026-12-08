"""Structural and semantic validation for bounded structured workflow contracts.

JSON Schema is authoritative for document shape. This module adds graph and
binding checks that JSON Schema cannot express. Validity does not grant access
to artifacts, publish a revision, or mean a node implementation is installed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator

from conceptflowai.workflows.conditions import MAX_SAFE_INTEGER, condition_issues, literal_schema
from conceptflowai.workflows.control import (
    MATCH_NODE,
    MERGE_NODE,
    ControlGraph,
    analyze_control,
    branch_ports,
)
from conceptflowai.workflows.field_mapping import FIELD_MAPPING_NODE, field_mapping_schema
from conceptflowai.workflows.schema_compatibility import is_schema_assignable

JsonObject = dict[str, Any]
MAX_DOCUMENT_BYTES = 1_048_576
MAX_DOCUMENT_DEPTH = 32
JSON_NODE_TYPES = frozenset(
    {"python.function", "connector.operation", "ai.analyze", FIELD_MAPPING_NODE}
)
RETIRED_REPORT_NODE_TYPES = frozenset(
    {
        "file.read_csv",
        "file.read_xlsx",
        "table.filter",
        "table.aggregate",
        "report.render_pdf",
        "artifact.output",
    }
)
AI_NODE_OUTPUT_TOKENS = 1024


def retired_report_issues(document: JsonObject) -> tuple[ValidationIssue, ...]:
    return tuple(
        ValidationIssue(
            "WORKFLOW_NODE_RETIRED",
            f"/nodes/{index}/type",
            "File report steps have been retired. Build a workflow using the available steps.",
        )
        for index, node in enumerate(document.get("nodes", []))
        if node["type"] in RETIRED_REPORT_NODE_TYPES
    )


SCHEMA_KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "title",
    "description",
}
JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class ValidationResult:
    issues: tuple[ValidationIssue, ...]

    @property
    def valid(self) -> bool:
        return not self.issues


def _contract_path(filename: str) -> Path:
    bundled = files("conceptflowai").joinpath("_contracts", filename)
    if bundled.is_file():
        return Path(str(bundled))
    directory = "node-manifests" if filename == "manifests.json" else "workflow-schema"
    return Path(__file__).resolve().parents[3] / "packages" / directory / filename


@cache
def workflow_schema() -> JsonObject:
    return json.loads(_contract_path("workflow.schema.json").read_text())  # type: ignore[no-any-return]


@cache
def node_manifests() -> dict[tuple[str, str], JsonObject]:
    registry = json.loads(_contract_path("manifests.json").read_text())
    # Historical contracts remain readable for stored definitions and history.
    entries = [*registry["nodes"], *registry.get("retired_nodes", [])]
    return {(node["type"], node["type_version"]): node for node in entries}


def _path(parts: Any) -> str:
    return "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _depth(value: Any, depth: int = 0) -> int:
    if depth > MAX_DOCUMENT_DEPTH:
        return depth
    if isinstance(value, dict) and any(not isinstance(key, str) for key in value):
        raise ValueError("JSON object keys must be strings.")
    if not isinstance(value, dict | list | str | int | float | bool | type(None)):
        raise ValueError("Only JSON values are supported.")
    children = (
        value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    )
    return max([depth, *(_depth(child, depth + 1) for child in children)])


def _input_schema_issues(schema: JsonObject, path: str = "/input_schema") -> list[ValidationIssue]:
    """Reject remote references and features outside the common forms dialect."""
    issues: list[ValidationIssue] = []
    if (
        set(schema) - SCHEMA_KEYWORDS
        or not isinstance(schema.get("type"), str)
        or schema["type"] not in JSON_TYPES
    ):
        return [
            ValidationIssue(
                "UNSUPPORTED_INPUT_SCHEMA",
                path,
                "Use the supported explicit JSON Schema types and keywords.",
            )
        ]
    try:
        Draft202012Validator.check_schema(schema)
    except Exception:
        return [ValidationIssue("INVALID_INPUT_SCHEMA", path, "The input schema is malformed.")]
    if schema["type"] == "object":
        if schema.get("additionalProperties") is not False:
            issues.append(
                ValidationIssue(
                    "UNSUPPORTED_INPUT_SCHEMA", path, "Objects must reject additional properties."
                )
            )
        properties = schema.get("properties", {})
        if not set(schema.get("required", [])).issubset(properties):
            issues.append(
                ValidationIssue(
                    "INVALID_INPUT_SCHEMA", path, "Required fields must have declared properties."
                )
            )
        for name, child in properties.items():
            if not isinstance(child, dict):
                issues.append(
                    ValidationIssue(
                        "UNSUPPORTED_INPUT_SCHEMA", path, "Boolean schemas are not supported."
                    )
                )
            else:
                issues.extend(_input_schema_issues(child, f"{path}/properties/{name}"))
    if schema["type"] == "array":
        child = schema.get("items")
        if not isinstance(child, dict):
            issues.append(
                ValidationIssue(
                    "UNSUPPORTED_INPUT_SCHEMA", path, "Arrays require an explicit item schema."
                )
            )
        else:
            issues.extend(_input_schema_issues(child, f"{path}/items"))
    return issues


def _pointer_information(schema: JsonObject, pointer: str) -> tuple[JsonObject | None, bool]:
    current = schema
    required = True
    for token in pointer.split("/")[1:]:
        name = token.replace("~1", "/").replace("~0", "~")
        if current.get("type") != "object" or name not in current.get("properties", {}):
            return None, False
        required = required and name in current.get("required", [])
        current = current["properties"][name]
    return current, required


def _pointer_schema(schema: JsonObject, pointer: str) -> JsonObject | None:
    selected, required = _pointer_information(schema, pointer)
    return selected if required else None


def _structural_schema(schema: JsonObject) -> JsonObject:
    result = {
        key: value
        for key, value in schema.items()
        if key in {"type", "properties", "required", "items", "additionalProperties"}
    }
    if "properties" in result:
        result["properties"] = {
            key: _structural_schema(value) for key, value in result["properties"].items()
        }
    if isinstance(result.get("items"), dict):
        result["items"] = _structural_schema(result["items"])
    return result


def effective_node_schemas(
    node: JsonObject, manifest: JsonObject, branch: JsonObject | None = None
) -> tuple[JsonObject, JsonObject]:
    """Resolve the same declared node ports for static validation and execution."""
    if node["type"] in JSON_NODE_TYPES:
        selected_input = node["config"].get("input_schema")
        selected_output = (
            field_mapping_schema(node["config"])
            if node["type"] == FIELD_MAPPING_NODE
            else node["config"].get("output_schema")
        )
        if (
            not isinstance(selected_input, dict)
            or not isinstance(selected_output, dict)
            or _input_schema_issues(selected_input)
            or _input_schema_issues(selected_output)
        ):
            return manifest["input_schema"], manifest["output_schema"]
        return (
            {
                "type": "object",
                "properties": {"value": selected_input},
                "required": ["value"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {"value": selected_output},
                "required": ["value"],
                "additionalProperties": False,
            },
        )
    if node["type"] != MERGE_NODE:
        return manifest["input_schema"], manifest["output_schema"]
    selected = node["config"].get("value_schema")
    if not isinstance(selected, dict) or _input_schema_issues(selected):
        return manifest["input_schema"], manifest["output_schema"]
    ports = (
        [f"{port}_value" for port in branch_ports(branch)]
        if branch
        else ["true_value", "false_value"]
    )
    return (
        {
            "type": "object",
            "properties": dict.fromkeys(ports, selected),
            "required": ports,
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"value": selected},
            "required": ["value"],
            "additionalProperties": False,
        },
    )


def _effective_schemas(node: JsonObject, manifest: JsonObject) -> tuple[JsonObject, JsonObject]:
    return effective_node_schemas(node, manifest)


def _compatible_types(source: JsonObject, target: JsonObject) -> bool:
    return is_schema_assignable(source, target)


def _binding_schema(
    binding: JsonObject,
    expected: JsonObject | None,
    document: JsonObject,
    graph: ControlGraph,
    consumer: str | None,
    path: str,
    input_name: str | None = None,
    existence: bool = False,
) -> tuple[JsonObject | None, ValidationIssue | None]:
    source = binding["source"]
    schema: JsonObject | None = None
    available = True
    optional = binding.get("optional") is True
    if source == "iteration":
        return None, ValidationIssue(
            "UNSUPPORTED_BINDING", path, "Iteration bindings require a loop profile."
        )
    if source == "literal":
        if expected is not None and not Draft202012Validator(expected).is_valid(binding["value"]):
            return None, ValidationIssue(
                "BINDING_TYPE_MISMATCH",
                path,
                "The literal does not satisfy the declared input schema.",
            )
        return literal_schema(binding["value"]), None
    if source == "input":
        schema, available = _pointer_information(document["input_schema"], binding["pointer"])
    elif source == "system":
        if binding["key"] == "scheduled_occurrence_time":
            return None, ValidationIssue(
                "UNSUPPORTED_BINDING",
                path,
                "Scheduled occurrence values are unavailable in the manual profile.",
            )
        schema = {"type": "string", "minLength": 36, "maxLength": 36}
    elif source == "node":
        producer = binding["node_id"]
        if producer not in graph.nodes:
            return None, ValidationIssue(
                "UNKNOWN_BINDING_NODE", path, "The referenced producer does not exist."
            )
        if consumer is not None:
            if graph.opposite_merge_input(producer, consumer, input_name):
                return None, ValidationIssue(
                    "BINDING_SCOPE_MISMATCH",
                    path,
                    "A merge input must refer to its corresponding branch arm.",
                )
            if producer not in graph.ancestors.get(consumer, set()):
                return None, ValidationIssue(
                    "BINDING_NOT_AVAILABLE",
                    path,
                    "A producer must precede and reach its consumer in control flow.",
                )
            available = producer in graph.dominators.get(
                consumer, set()
            ) or graph.owned_merge_input(producer, consumer, input_name)
        else:
            available = all(
                producer in graph.dominators.get(exit_id, set()) for exit_id in graph.exits
            )
        value = graph.nodes[producer]
        manifest = node_manifests().get((value["type"], value["type_version"]))
        if manifest is None:
            return None, None
        _, outputs = _effective_schemas(value, manifest)
        schema, required = _pointer_information(outputs, binding["pointer"])
        available = available and required
    if schema is None:
        return None, ValidationIssue(
            "UNRESOLVED_BINDING", path, "The pointer must select a declared value."
        )
    if not available and not optional and not existence:
        code = "UNRESOLVED_BINDING" if source == "input" else "BINDING_NOT_AVAILABLE"
        return None, ValidationIssue(
            code, path, "Use an always-available value or declare an explicit optional default."
        )
    if expected is not None and not _compatible_types(schema, expected):
        return None, ValidationIssue(
            "BINDING_TYPE_MISMATCH",
            path,
            "Source and destination types must match without coercion.",
        )
    if optional:
        fallback_schema = expected if expected is not None else _structural_schema(schema)
        if not Draft202012Validator(fallback_schema).is_valid(binding["default"]):
            return None, ValidationIssue(
                "INVALID_BINDING_DEFAULT",
                path + "/default",
                "The explicit default must satisfy its destination type and constraints.",
            )
    return schema, None


def validate_workflow(document: Any) -> ValidationResult:
    """Validate the bounded interchange contract without granting execution authority."""
    try:
        if _depth(document) > MAX_DOCUMENT_DEPTH:
            raise ValueError
        encoded = json.dumps(document, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > MAX_DOCUMENT_BYTES:
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        return ValidationResult(
            (
                ValidationIssue(
                    "DOCUMENT_LIMIT_EXCEEDED",
                    "/",
                    "Use finite JSON values within the 1 MiB and 32-level limits.",
                ),
            )
        )
    structural = list(Draft202012Validator(workflow_schema()).iter_errors(document))
    if structural:
        return ValidationResult(
            tuple(
                ValidationIssue(
                    "INVALID_DOCUMENT",
                    _path(error.absolute_path),
                    "The value does not satisfy the workflow schema.",
                )
                for error in structural
            )
        )
    issues = _input_schema_issues(document["input_schema"])
    if document["input_schema"].get("type") != "object":
        issues.append(
            ValidationIssue(
                "INVALID_INPUT_SCHEMA", "/input_schema", "Workflow inputs must be an object."
            )
        )
    if issues:
        return ValidationResult(tuple(issues))
    connector_aliases = {
        node.get("config", {}).get("connection_alias")
        for node in document["nodes"]
        if node["type"] == "connector.operation"
        and isinstance(node.get("config", {}).get("connection_alias"), str)
    }
    if document["connection_bindings"] and not connector_aliases:
        issues.append(
            ValidationIssue(
                "UNSUPPORTED_CONNECTIONS",
                "/connection_bindings",
                "The report contract has no external connection nodes.",
            )
        )
    for alias in connector_aliases:
        value = document["connection_bindings"].get(alias)
        try:
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            issues.append(
                ValidationIssue(
                    "CONNECTOR_CONNECTION_REQUIRED",
                    "/connection_bindings/" + alias,
                    "Bind this alias to an owned active connector account before publication.",
                )
            )
    for alias in document["connection_bindings"]:
        if connector_aliases and alias not in connector_aliases:
            issues.append(
                ValidationIssue(
                    "UNUSED_CONNECTION_BINDING",
                    "/connection_bindings/" + alias,
                    "Remove the unused connector account binding.",
                )
            )
    graph = analyze_control(document, node_manifests())
    issues.extend(ValidationIssue(*issue) for issue in graph.issues)
    graph_invalid = bool(graph.issues)
    for index, node in enumerate(document["nodes"]):
        path = f"/nodes/{index}"
        manifest = node_manifests().get((node["type"], node["type_version"]))
        if manifest is None:
            issues.append(
                ValidationIssue(
                    "UNSUPPORTED_NODE",
                    path,
                    "The node type and pinned version are not in this contract registry.",
                )
            )
            continue
        config_errors = list(
            Draft202012Validator(manifest["config_schema"]).iter_errors(node["config"])
        )
        for error in config_errors:
            issues.append(
                ValidationIssue(
                    "INVALID_NODE_CONFIG",
                    f"{path}/config{_path(error.absolute_path)}",
                    "The configuration does not satisfy the node contract.",
                )
            )
        if node["type"] == "python.function" and not config_errors:
            from conceptflowai.sandbox import source_issues

            for source_issue in source_issues(
                node["config"]["source"], node["config"]["input_schema"]
            ):
                location = path + "/config/source"
                if source_issue.get("line"):
                    location += "/line/" + str(source_issue["line"])
                if source_issue.get("column"):
                    location += "/column/" + str(source_issue["column"])
                issues.append(
                    ValidationIssue(source_issue["code"], location, source_issue["message"])
                )
        if node["type"] == "table.aggregate" and not config_errors:
            output_names = [metric["output"] for metric in node["config"]["metrics"]]
            if len(output_names) != len(set(output_names)) or set(output_names).intersection(
                node["config"]["group_by"]
            ):
                issues.append(
                    ValidationIssue(
                        "INVALID_NODE_CONFIG",
                        f"{path}/config/metrics",
                        "Metric output names must be unique and distinct from grouping columns.",
                    )
                )
        if node["type"] == MERGE_NODE and not config_errors:
            issues.extend(
                _input_schema_issues(node["config"]["value_schema"], f"{path}/config/value_schema")
            )
        if node["type"] in JSON_NODE_TYPES and not config_errors:
            mapping = node["type"] == FIELD_MAPPING_NODE
            for field in ("input_schema",) if mapping else ("input_schema", "output_schema"):
                schema = node["config"].get(field)
                at = f"{path}/config/{field}"
                if not isinstance(schema, dict):
                    issues.append(
                        ValidationIssue("INVALID_INPUT_SCHEMA", at, "Declare a supported schema.")
                    )
                else:
                    issues.extend(_input_schema_issues(schema, at))
            if mapping and field_mapping_schema(node["config"]) is None:
                issues.append(
                    ValidationIssue(
                        "INVALID_FIELD_MAPPING",
                        path + "/config/fields",
                        "Choose declared input fields and use distinct output names.",
                    )
                )
            if node["type"] == "connector.operation":
                # Lazy import: catalog policy models depend on workflow hashing.
                from conceptflowai.connectors.catalog import get_operation
                from conceptflowai.connectors.contracts import ConnectorError

                try:
                    operation = get_operation(node["config"]["operation_id"])
                    if not is_schema_assignable(
                        node["config"]["input_schema"], operation.input_schema
                    ):
                        issues.append(
                            ValidationIssue(
                                "CONNECTOR_INPUT_SCHEMA_MISMATCH",
                                path + "/config/input_schema",
                                "The declared arguments must fit the selected operation contract.",
                            )
                        )
                except (ConnectorError, ValueError, TypeError, KeyError):
                    issues.append(
                        ValidationIssue(
                            "CONNECTOR_OPERATION_UNKNOWN",
                            path + "/config/operation_id",
                            "Select a versioned operation from the installed connector catalog.",
                        )
                    )
        branch_id = node["config"].get("branch_node_id")
        branch = (
            graph.nodes.get(branch_id)
            if node["type"] == MERGE_NODE and isinstance(branch_id, str)
            else None
        )
        input_schema, _ = effective_node_schemas(node, manifest, branch)
        if set(node["inputs"]) != set(input_schema["required"]):
            issues.append(
                ValidationIssue(
                    "INVALID_NODE_INPUTS",
                    f"{path}/inputs",
                    "Provide exactly the node's declared required inputs.",
                )
            )
        if not graph_invalid:
            for name, binding in node["inputs"].items():
                _, issue = _binding_schema(
                    binding,
                    input_schema["properties"].get(name),
                    document,
                    graph,
                    node["id"],
                    f"{path}/inputs/{name}",
                    name,
                )
                if issue:
                    issues.append(issue)
        if node["type"] == "logic.if" and not config_errors and not graph_invalid:

            def resolve_condition_schema(
                binding: JsonObject, at: str, existence: bool, consumer_id: str = node["id"]
            ) -> JsonObject | None:
                selected, issue = _binding_schema(
                    binding, None, document, graph, consumer_id, at, existence=existence
                )
                if issue:
                    issues.append(issue)
                return selected

            issues.extend(
                ValidationIssue(*issue)
                for issue in condition_issues(
                    node["config"]["condition"],
                    f"{path}/config/condition",
                    resolve_condition_schema,
                )
            )
        if node["type"] == MATCH_NODE and not config_errors:
            cases = node["config"]["cases"]
            port_ids: set[str] = set()
            values: set[tuple[str, Any]] = set()
            selector: JsonObject | None = None
            if not graph_invalid:
                selector, issue = _binding_schema(
                    node["config"]["selector"],
                    None,
                    document,
                    graph,
                    node["id"],
                    path + "/config/selector",
                )
                if issue:
                    issues.append(issue)

            def scalar_type(schema: JsonObject) -> str:
                kind = schema.get("type")
                return "number" if kind == "integer" else str(kind)

            for offset, case in enumerate(cases):
                value = case["value"]
                kind = scalar_type(literal_schema(value))
                key = (kind, value)
                at = f"{path}/config/cases/{offset}"
                if key in values or case["port"] in port_ids:
                    issues.append(
                        ValidationIssue(
                            "DUPLICATE_MATCH_CASE",
                            at,
                            "Case values and route identifiers must be unique.",
                        )
                    )
                values.add(key)
                port_ids.add(case["port"])
                if kind == "number" and abs(value) > MAX_SAFE_INTEGER:
                    issues.append(
                        ValidationIssue(
                            "CONDITION_NUMBER_INVALID",
                            at,
                            "Case numbers must be within the safe numeric range.",
                        )
                    )
                if selector is not None and kind != scalar_type(selector):
                    issues.append(
                        ValidationIssue(
                            "CONDITION_TYPE_MISMATCH",
                            at,
                            "Each case must match the selected field's type.",
                        )
                    )
    if not graph_invalid:
        for name, binding in document["outputs"].items():
            _, issue = _binding_schema(binding, None, document, graph, None, f"/outputs/{name}")
            if issue:
                issues.append(issue)
    return ValidationResult(tuple(issues))


def workflow_definition_hash(document: JsonObject) -> str:
    """Validate and fingerprint a workflow definition."""
    if not validate_workflow(document).valid:
        raise ValueError("Cannot fingerprint an invalid workflow definition.")
    return draft_definition_hash(document)


def draft_definition_hash(document: JsonObject) -> str:
    """Fingerprint an admitted draft before graph and publication validation.

    The hash excludes workflow identity, revision and display fields and uses
    the same encoding as the validated workflow definition hash.
    """
    payload = {
        key: value
        for key, value in document.items()
        if key not in {"ui", "name", "description", "workflow_id", "revision"}
    }
    payload["nodes"] = [
        {key: value for key, value in node.items() if key != "label"} for node in document["nodes"]
    ]
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()
