"""Bounded draft edits, installed-code publication fingerprints and portable exports.

Hashes use sorted-key compact UTF-8 JSON with finite numbers. This is a named
application canonicalization, not RFC 8785. Registry entries are trusted server
configuration; neither a graph nor its export can install or authorize code.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, field_validator

from conceptflowai.workflows.profiles import execution_issues, linear_execution_issues
from conceptflowai.workflows.validation import (
    MAX_DOCUMENT_BYTES,
    MAX_DOCUMENT_DEPTH,
    SCHEMA_KEYWORDS,
    ValidationIssue,
    ValidationResult,
    _input_schema_issues,
    node_manifests,
    retired_report_issues,
    validate_workflow,
    workflow_definition_hash,
    workflow_schema,
)

JsonObject = dict[str, Any]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,99}$")]
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE_KEYS = {
    "access_token",
    "refresh_token",
    "api_key",
    "client_secret",
    "password",
    "private_key",
    "secret",
    "secrets",
    "credential",
    "credentials",
    "authorization",
    "signed_url",
    "upload_url",
    "download_url",
    "workspace_id",
    "owner_user_id",
    "user_id",
    "run_history",
    "raw_prompt",
    "conversation",
    "auth_token",
    "session_token",
    "csrf_token",
    "token",
    "id_token",
    "cookie",
    "session_cookie",
}


class WorkflowDocumentError(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        status: int = 422,
        issues: tuple[ValidationIssue, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.issues = code, message, status, issues


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class CreateWorkflowRequest(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    definition: JsonObject | None = None

    @field_validator("name", "description")
    @classmethod
    def valid_text(cls, value: str | None) -> str | None:
        if value is not None:
            _postgres_text(value)
        return value

    @field_validator("definition")
    @classmethod
    def valid_json_text(cls, value: JsonObject | None) -> JsonObject | None:
        if value is not None:
            _bounded(value)
        return value


class AddNode(StrictModel):
    op: Literal["add_node"]
    node: JsonObject


class RemoveNode(StrictModel):
    op: Literal["remove_node"]
    node_id: Identifier


class UpdateNodeConfig(StrictModel):
    op: Literal["update_node_config"]
    node_id: Identifier
    changes: JsonObject
    label: str | None = Field(default=None, min_length=1, max_length=200)


class SetNodeVersion(StrictModel):
    op: Literal["set_node_version"]
    node_id: Identifier
    type_version: str = Field(min_length=1, max_length=50)


class SetBinding(StrictModel):
    op: Literal["set_binding"]
    node_id: Identifier
    input_name: Identifier
    binding: JsonObject


class RemoveBinding(StrictModel):
    op: Literal["remove_binding"]
    node_id: Identifier
    input_name: Identifier


class SetConnectionBinding(StrictModel):
    op: Literal["set_connection_binding"]
    alias: Identifier
    connection_id: UUID = Field(strict=False)


class RemoveConnectionBinding(StrictModel):
    op: Literal["remove_connection_binding"]
    alias: Identifier


class ConnectControl(StrictModel):
    op: Literal["connect_control"]
    from_node_id: Identifier
    port: Identifier
    to_node_id: Identifier


class DisconnectControl(StrictModel):
    op: Literal["disconnect_control"]
    from_node_id: Identifier
    port: Identifier
    to_node_id: Identifier


class SetMetadata(StrictModel):
    op: Literal["set_metadata"]
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class SetInputSchema(StrictModel):
    op: Literal["set_input_schema"]
    schema_definition: JsonObject = Field(alias="schema")


class SetOutputs(StrictModel):
    op: Literal["set_outputs"]
    outputs: JsonObject


class SetPolicy(StrictModel):
    op: Literal["set_policy"]
    policy: JsonObject


class SetLayout(StrictModel):
    op: Literal["set_layout"]
    ui: JsonObject


class SetEntryNode(StrictModel):
    op: Literal["set_entry_node"]
    node_id: Identifier


Operation = Annotated[
    AddNode
    | RemoveNode
    | UpdateNodeConfig
    | SetNodeVersion
    | SetBinding
    | RemoveBinding
    | SetConnectionBinding
    | RemoveConnectionBinding
    | ConnectControl
    | DisconnectControl
    | SetMetadata
    | SetInputSchema
    | SetOutputs
    | SetPolicy
    | SetLayout
    | SetEntryNode,
    Field(discriminator="op"),
]


class PatchRequest(StrictModel):
    operations: list[Operation] = Field(min_length=1, max_length=100)


@dataclass(frozen=True)
class InstalledImplementation:
    implementation_digest: str
    asset_digests: dict[str, str] = field(default_factory=dict)


ImplementationRegistry = Mapping[tuple[str, str], InstalledImplementation]


@dataclass(frozen=True)
class PublicationSnapshot:
    definition: JsonObject
    definition_hash: str
    execution_hash: str
    pinned_dependencies: list[JsonObject]


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _postgres_text(value: str) -> None:
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise WorkflowDocumentError(
            "UNSUPPORTED_TEXT", "Use Unicode text without NUL or unpaired surrogate characters."
        )


def _bounded(value: Any, depth: int = 0) -> None:
    if depth > MAX_DOCUMENT_DEPTH:
        raise ValueError
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError
            _postgres_text(key)
            _bounded(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _bounded(child, depth + 1)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError
    elif isinstance(value, str):
        _postgres_text(value)
    elif not isinstance(value, str | int | bool | type(None)):
        raise ValueError


def _storage_json_size(value: Any) -> int:
    """Bound PostgreSQL JSONB's spaced text and expanded finite numbers.

    PostgreSQL renders floats without exponent notation. Quoting their decimal
    expansion adds a conservative two bytes per float, avoiding a database check
    failure after a draft passed admission. Other separators match JSONB output.
    """

    def expanded(child: Any) -> Any:
        if isinstance(child, dict):
            return {key: expanded(item) for key, item in child.items()}
        if isinstance(child, list):
            return [expanded(item) for item in child]
        if isinstance(child, float):
            return format(Decimal(str(child)), "f")
        return child

    return len(json.dumps(expanded(value), ensure_ascii=False, allow_nan=False).encode())


def _check_sensitive(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            separated = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
            normalized = re.sub(r"[^a-z0-9]+", "_", separated.lower()).strip("_")
            if normalized in _SENSITIVE_KEYS:
                raise WorkflowDocumentError(
                    "CREDENTIALS_NOT_ALLOWED",
                    "Keep credentials and private runtime data outside graphs.",
                )
            _check_sensitive(child)
    elif isinstance(value, list):
        for child in value:
            _check_sensitive(child)
    elif isinstance(value, str) and (
        "x-amz-signature=" in value.lower()
        or "x-goog-signature=" in value.lower()
        or value.lstrip().lower().startswith(("bearer ", "-----begin private key"))
    ):
        raise WorkflowDocumentError(
            "CREDENTIALS_NOT_ALLOWED", "Keep credentials and signed URLs outside graphs."
        )


def empty_definition(workflow_id: UUID, name: str, description: str = "") -> JsonObject:
    return {
        "graph_schema_version": "1.0",
        "workflow_id": "wf_" + workflow_id.hex,
        "revision": 0,
        "name": name,
        "description": description,
        "entry_node_id": "",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        "nodes": [],
        "edges": [],
        "connection_bindings": {},
        "outputs": {},
        "policy": {
            "run_timeout_seconds": 1800,
            "max_parallel_steps": 1,
            "max_attempts": 3,
            "max_ai_tokens": 0,
            "max_external_actions": 0,
        },
    }


def admit_draft(definition: JsonObject, workflow_id: UUID) -> JsonObject:
    """Admit incomplete graph semantics, while retaining the safe document shape.

    Callers create/copy template definitions using a fresh identity. Patch models
    cannot address identity, schema version, edit tokens or arbitrary DB fields.
    """
    try:
        _bounded(definition)
        if _storage_json_size(definition) > MAX_DOCUMENT_BYTES:
            raise ValueError
    except WorkflowDocumentError:
        raise
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise WorkflowDocumentError(
            "DOCUMENT_LIMIT_EXCEEDED", "Use finite JSON within 1 MiB and 32 nesting levels.", 413
        ) from None
    schema = copy.deepcopy(workflow_schema())
    schema["properties"]["nodes"]["minItems"] = 0
    schema["properties"]["outputs"]["minProperties"] = 0
    schema["properties"]["entry_node_id"] = {
        "type": "string",
        "pattern": r"^(?:[A-Za-z][A-Za-z0-9_-]{0,99})?$",
    }
    candidate = copy.deepcopy(definition)
    candidate["workflow_id"] = "wf_" + workflow_id.hex
    candidate["revision"] = 0
    if _storage_json_size(candidate) > MAX_DOCUMENT_BYTES:
        raise WorkflowDocumentError(
            "DOCUMENT_LIMIT_EXCEEDED",
            "Use a workflow document within the 1 MiB storage limit.",
            413,
        )
    if not Draft202012Validator(schema).is_valid(candidate):
        raise WorkflowDocumentError("INVALID_DRAFT", "Use the supported workflow document shape.")
    _check_sensitive(candidate)
    ids = [node["id"] for node in candidate["nodes"]]
    if len(ids) != len(set(ids)):
        raise WorkflowDocumentError("DUPLICATE_NODE", "Node IDs must be unique.")
    return candidate


def _workflow_uuid(document: JsonObject) -> UUID:
    try:
        identity = document["workflow_id"]
        if not isinstance(identity, str) or not identity.startswith("wf_"):
            raise ValueError
        return UUID(hex=identity[3:])
    except (KeyError, ValueError, TypeError):
        raise WorkflowDocumentError(
            "INVALID_DRAFT", "A server-owned workflow identity is required."
        ) from None


def _node(document: JsonObject, node_id: str) -> JsonObject:
    for node in document["nodes"]:
        if node["id"] == node_id:
            return node  # type: ignore[no-any-return]
    raise WorkflowDocumentError("UNKNOWN_NODE", "The selected draft node no longer exists.", 409)


def apply_operations(
    definition: JsonObject, operations: list[Operation]
) -> tuple[JsonObject, list[str]]:
    document = copy.deepcopy(definition)
    impact: list[str] = []
    for operation in operations:
        if isinstance(operation, AddNode):
            if any(node["id"] == operation.node.get("id") for node in document["nodes"]):
                raise WorkflowDocumentError("DUPLICATE_NODE", "Node IDs must be unique.")
            document["nodes"].append(copy.deepcopy(operation.node))
            impact.append("Added a workflow step.")
        elif isinstance(operation, RemoveNode):
            _node(document, operation.node_id)
            document["nodes"] = [n for n in document["nodes"] if n["id"] != operation.node_id]
            document["edges"] = [
                edge
                for edge in document["edges"]
                if edge["from"] != operation.node_id and edge["to"] != operation.node_id
            ]
            # Data references remain explicit validation errors until repaired.
            impact.append("Removed a workflow step and its control edges.")
        elif isinstance(operation, UpdateNodeConfig):
            node = _node(document, operation.node_id)
            node["config"].update(copy.deepcopy(operation.changes))
            if operation.label is not None:
                node["label"] = operation.label
            impact.append("Changed step configuration.")
        elif isinstance(operation, SetNodeVersion):
            node = _node(document, operation.node_id)
            if (node["type"], operation.type_version) not in node_manifests():
                raise WorkflowDocumentError(
                    "UNSUPPORTED_NODE_VERSION", "Choose a registered version of this step."
                )
            node["type_version"] = operation.type_version
            impact.append("Changed the selected step version; review before publishing.")
        elif isinstance(operation, SetBinding):
            _node(document, operation.node_id)["inputs"][operation.input_name] = copy.deepcopy(
                operation.binding
            )
            impact.append("Changed a step data binding.")
        elif isinstance(operation, RemoveBinding):
            _node(document, operation.node_id)["inputs"].pop(operation.input_name, None)
            impact.append("Removed a step data binding.")
        elif isinstance(operation, SetConnectionBinding):
            document["connection_bindings"][operation.alias] = str(operation.connection_id)
            impact.append("Changed a private connector account binding; review before publishing.")
        elif isinstance(operation, RemoveConnectionBinding):
            document["connection_bindings"].pop(operation.alias, None)
            impact.append("Removed a private connector account binding.")
        elif isinstance(operation, ConnectControl | DisconnectControl):
            _node(document, operation.from_node_id)
            _node(document, operation.to_node_id)
            edge = {
                "from": operation.from_node_id,
                "port": operation.port,
                "to": operation.to_node_id,
            }
            if isinstance(operation, ConnectControl):
                if edge in document["edges"]:
                    raise WorkflowDocumentError(
                        "EDGE_EXISTS", "The control edge already exists.", 409
                    )
                document["edges"].append(edge)
            else:
                if edge not in document["edges"]:
                    raise WorkflowDocumentError(
                        "UNKNOWN_EDGE", "The control edge no longer exists.", 409
                    )
                document["edges"].remove(edge)
            impact.append("Changed workflow control flow.")
        elif isinstance(operation, SetMetadata):
            if operation.name is None and operation.description is None:
                raise WorkflowDocumentError("EMPTY_OPERATION", "Provide metadata to update.")
            if operation.name is not None:
                document["name"] = operation.name
            if operation.description is not None:
                document["description"] = operation.description
            impact.append("Changed workflow display metadata.")
        elif isinstance(operation, SetInputSchema):
            document["input_schema"] = copy.deepcopy(operation.schema_definition)
            impact.append("Changed required workflow inputs.")
        elif isinstance(operation, SetOutputs):
            document["outputs"] = copy.deepcopy(operation.outputs)
            impact.append("Changed exported workflow outputs.")
        elif isinstance(operation, SetPolicy):
            document["policy"] = copy.deepcopy(operation.policy)
            impact.append("Changed execution limits and policy.")
        elif isinstance(operation, SetLayout):
            document["ui"] = copy.deepcopy(operation.ui)
            impact.append("Changed workflow layout.")
        elif isinstance(operation, SetEntryNode):
            _node(document, operation.node_id)
            document["entry_node_id"] = operation.node_id
            impact.append("Changed the first workflow step.")
        else:
            raise WorkflowDocumentError("UNSUPPORTED_OPERATION", "Use a supported draft operation.")
    return admit_draft(document, _workflow_uuid(document)), impact


def publication_issues(
    document: JsonObject,
    implementations: ImplementationRegistry | None = None,
    *,
    preview: bool = False,
) -> ValidationResult:
    structural = validate_workflow(document)
    if not structural.valid:
        return structural
    installed = implementations or {}
    issues: list[ValidationIssue] = list(execution_issues(document))
    from conceptflowai.connectors.catalog import get_operation
    from conceptflowai.connectors.contracts import ConnectorError

    writes = 0
    for node in document["nodes"]:
        if node["type"] == "connector.operation":
            try:
                operation = get_operation(node["config"]["operation_id"], require_implemented=True)
                writes += int(operation.requires_approval)
            except ConnectorError:
                issues.append(
                    ValidationIssue(
                        "CONNECTOR_OPERATION_UNAVAILABLE",
                        "/nodes",
                        "Choose an implemented connector operation.",
                    )
                )
    if writes > document["policy"]["max_external_actions"]:
        issues.append(
            ValidationIssue(
                "EXTERNAL_ACTION_BUDGET_EXCEEDED",
                "/policy/max_external_actions",
                "Increase the reviewed external action budget to cover each write step.",
            )
        )
    for index, node in enumerate(document["nodes"]):
        implementation = installed.get((node["type"], node["type_version"]))
        path = f"/nodes/{index}"
        if node["type"] == "python.function" and not preview:
            from conceptflowai.sandbox import source_hash

            if node["config"].get("approved_source_hash") != source_hash(node["config"]["source"]):
                issues.append(
                    ValidationIssue(
                        "PYTHON_REVIEW_REQUIRED",
                        path + "/config/approved_source_hash",
                        "Review and approve this exact source before publishing.",
                    )
                )
        if implementation is None or not _DIGEST.fullmatch(implementation.implementation_digest):
            issues.append(
                ValidationIssue(
                    "NODE_IMPLEMENTATION_UNAVAILABLE",
                    path,
                    "A supported installed node implementation is required for publication.",
                )
            )
            continue
        if any(not _DIGEST.fullmatch(digest) for digest in implementation.asset_digests.values()):
            issues.append(
                ValidationIssue(
                    "NODE_ASSET_UNAVAILABLE",
                    path,
                    "Installed node assets require immutable digests.",
                )
            )
        template = node["config"].get("template_id")
        if template and f"template:{template}" not in implementation.asset_digests:
            issues.append(
                ValidationIssue(
                    "NODE_ASSET_UNAVAILABLE",
                    path,
                    "The configured template requires an installed digest.",
                )
            )
    return ValidationResult(tuple(issues))


def publication_snapshot(
    document: JsonObject,
    revision: int,
    implementations: ImplementationRegistry | None = None,
    *,
    preview: bool = False,
) -> PublicationSnapshot:
    issues = publication_issues(document, implementations, preview=preview)
    if not issues.valid:
        raise WorkflowDocumentError(
            "WORKFLOW_PREVIEW_INVALID" if preview else "WORKFLOW_NOT_PUBLISHABLE",
            "Resolve the workflow issues before running a preview."
            if preview
            else "Resolve validation and installed-code blockers before publishing.",
            issues=issues.issues,
        )
    if type(revision) is not int or revision < 1:
        raise WorkflowDocumentError(
            "INVALID_REVISION", "Publication requires a server-assigned revision."
        )
    assert implementations is not None
    dependencies: list[JsonObject] = []
    for kind, version in sorted({(n["type"], n["type_version"]) for n in document["nodes"]}):
        implementation = implementations[kind, version]
        manifest = node_manifests()[kind, version]
        dependencies.append(
            {
                "type": kind,
                "type_version": version,
                "implementation_digest": implementation.implementation_digest,
                "manifest_digest": canonical_hash(manifest),
                "asset_digests": copy.deepcopy(implementation.asset_digests),
            }
        )
    definition_hash = workflow_definition_hash(document)
    execution_hash = canonical_hash(
        {
            "hash_schema_version": "1.0",
            "definition_hash": definition_hash,
            "pinned_dependencies": dependencies,
        }
    )
    snapshot = copy.deepcopy(document)
    snapshot["revision"] = revision
    if _storage_json_size(snapshot) > MAX_DOCUMENT_BYTES:
        raise WorkflowDocumentError(
            "DOCUMENT_LIMIT_EXCEEDED",
            "Use a publication document within the 1 MiB storage limit.",
            413,
        )
    return PublicationSnapshot(snapshot, definition_hash, execution_hash, dependencies)


def _export_schema(value: Any) -> JsonObject:
    if not isinstance(value, dict):
        raise WorkflowDocumentError(
            "EXPORT_SCHEMA_INVALID", "Use the supported explicit schema before exporting."
        )
    result: JsonObject = {}
    for key, child in value.items():
        if key not in SCHEMA_KEYWORDS - {"const", "enum", "description", "title"}:
            continue
        if key == "properties" and isinstance(child, dict):
            result[key] = {name: _export_schema(schema) for name, schema in child.items()}
        elif key == "items":
            result[key] = _export_schema(child)
        elif key == "additionalProperties" and isinstance(child, dict):
            raise WorkflowDocumentError(
                "EXPORT_SCHEMA_INVALID", "Use the supported input schema before exporting."
            )
        else:
            result[key] = copy.deepcopy(child)
    if _input_schema_issues(result):
        raise WorkflowDocumentError(
            "EXPORT_SCHEMA_INVALID", "Use the supported explicit schema before exporting."
        )
    return result


def _export_literal_schema(value: Any) -> JsonObject:
    """Infer value-free form types only when their representation is unambiguous."""
    if value is None:
        return {"type": "null"}
    if type(value) is bool:
        return {"type": "boolean"}
    if type(value) is int:
        return {"type": "integer"}
    if type(value) is float:
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if isinstance(value, list) and value:
        items = [_export_literal_schema(child) for child in value]
        if all(item["type"] in {"integer", "number"} for item in items):
            item_schema = {
                "type": "number" if any(item["type"] == "number" for item in items) else "integer"
            }
        elif all(item == items[0] for item in items):
            item_schema = items[0]
        else:
            raise WorkflowDocumentError(
                "EXPORT_SCHEMA_INVALID", "Declare a supported type for values before exporting."
            )
        return {"type": "array", "items": item_schema}
    raise WorkflowDocumentError(
        "EXPORT_SCHEMA_INVALID", "Declare a supported type for values before exporting."
    )


def has_table_filter(definition: Any) -> bool:
    """Recognize filter nodes without inspecting or exposing private constants."""
    return (
        isinstance(definition, dict)
        and isinstance(definition.get("nodes"), list)
        and any(
            isinstance(node, dict) and node.get("type") == "table.filter"
            for node in definition["nodes"]
        )
    )


def export_package(definition: JsonObject) -> JsonObject:
    """Export a deliberately unresolved template, excluding runtime/private values.

    User-authored names and approved schema/configuration labels remain content;
    arbitrary secrets pasted into prose cannot be detected reliably. Credential
    fields and signed URLs are rejected on admission. Literal inputs, outputs and
    condition operands, plus every optional fallback, become required form inputs
    rather than exported samples. Unsupported private-value types fail closed.
    """
    if any(
        isinstance(node, dict) and node.get("type") == "connector.operation"
        for node in definition.get("nodes", [])
    ):
        raise WorkflowDocumentError(
            "EXPORT_PRIVATE_CONNECTION_UNSUPPORTED",
            "Connector grants require a reviewed portable-connection format before sharing.",
        )
    if any(
        node.get("type") == "python.function"
        for node in definition.get("nodes", [])
        if isinstance(node, dict)
    ):
        raise WorkflowDocumentError(
            "EXPORT_PRIVATE_CODE_UNSUPPORTED",
            "Python source requires a separately reviewed portable-code format before sharing.",
        )
    if any(
        isinstance(node, dict) and node.get("type") == "ai.analyze"
        for node in definition.get("nodes", [])
    ):
        raise WorkflowDocumentError(
            "EXPORT_AI_NODE_UNSUPPORTED",
            "AI Nodes require a reviewed portable model policy before sharing.",
        )
    if has_table_filter(definition):
        raise WorkflowDocumentError(
            "EXPORT_FILTER_UNSUPPORTED",
            "Filtered workflows require safe portable parameters before export or duplication.",
        )
    if any(
        isinstance(node, dict) and node.get("type") == "logic.match"
        for node in definition.get("nodes", [])
    ):
        raise WorkflowDocumentError(
            "EXPORT_MATCH_UNSUPPORTED",
            "Multi-Conditions case values require a reviewed portable format before sharing.",
        )
    document = admit_draft(definition, _workflow_uuid(definition))
    portable = {
        key: copy.deepcopy(document[key])
        for key in (
            "graph_schema_version",
            "name",
            "description",
            "entry_node_id",
            "nodes",
            "edges",
            "policy",
        )
    }
    portable.update(workflow_id="wf_import", revision=0, connection_bindings={})
    portable["input_schema"] = _export_schema(document["input_schema"])
    if portable["input_schema"].get("type") != "object":
        raise WorkflowDocumentError(
            "EXPORT_SCHEMA_INVALID", "Repair the supported object input schema before exporting."
        )
    portable["outputs"] = copy.deepcopy(document["outputs"])
    required = portable["input_schema"].setdefault("required", [])
    properties = portable["input_schema"].setdefault("properties", {})
    unresolved: list[str] = []
    unresolved_defaults: list[str] = []
    nodes = {node["id"]: node for node in document["nodes"]}

    def declared_schema(binding: JsonObject) -> JsonObject | None:
        if binding["source"] == "input":
            schema = document["input_schema"]
        elif binding["source"] == "node":
            producer = nodes.get(binding["node_id"])
            if producer is None:
                return None
            manifest = node_manifests().get((producer["type"], producer["type_version"]))
            if manifest is None:
                return None
            schema = manifest["output_schema"]
            if producer["type"] == "logic.merge":
                schema = {
                    "type": "object",
                    "properties": {"value": producer["config"].get("value_schema")},
                }
        elif binding["source"] == "system":
            return {"type": "string"}
        else:
            return None
        for token in binding["pointer"].split("/")[1:]:
            name = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                return None
            children = schema.get("properties", {})
            if not isinstance(children, dict):
                raise WorkflowDocumentError(
                    "EXPORT_SCHEMA_INVALID", "Use a supported declared type before exporting."
                )
            schema = children.get(name)
        return schema if isinstance(schema, dict) else None

    def scrub(binding: JsonObject, alias: str, schema: JsonObject | None = None) -> JsonObject:
        literal = binding["source"] == "literal"
        if not literal and "default" not in binding:
            return binding
        selected = schema if schema is not None else declared_schema(binding)
        if selected is None:
            selected = _export_literal_schema(binding["value"] if literal else binding["default"])
        selected = _export_schema(selected)
        base = "unresolved_" + hashlib.sha256(alias.encode()).hexdigest()[:16]
        key = base
        suffix = 1
        while key in properties:
            key = f"{base}_{suffix}"
            suffix += 1
        properties[key] = selected
        required.append(key)
        (unresolved if literal else unresolved_defaults).append(alias)
        return {"source": "input", "pointer": "/" + key}

    def scrub_condition(condition: JsonObject, alias: str) -> None:
        op = condition["op"]
        if op in {"and", "or"}:
            for index, child in enumerate(condition["args"]):
                scrub_condition(child, f"{alias}:args:{index}")
        elif op == "not":
            scrub_condition(condition["arg"], alias + ":arg")
        else:
            for name in ("value",) if op == "exists" else ("left", "right"):
                condition[name] = scrub(condition[name], f"{alias}:{name}")

    for node in portable["nodes"]:
        manifest = node_manifests().get((node["type"], node["type_version"]))
        # Evolving the root validator retains local $defs for condition operands.
        config_schema = manifest["config_schema"] if manifest else {"properties": {}}
        config_validator = Draft202012Validator(config_schema)
        allowed = config_schema.get("properties", {})
        node["config"] = {
            key: value
            for key, value in node["config"].items()
            if key in allowed and config_validator.evolve(schema=allowed[key]).is_valid(value)
        }
        if node["type"] == "logic.if" and "condition" in node["config"]:
            scrub_condition(node["config"]["condition"], f"node:{node['id']}:condition")
        if node["type"] == "logic.merge" and "value_schema" in node["config"]:
            node["config"]["value_schema"] = _export_schema(node["config"]["value_schema"])
        for name, binding in node["inputs"].items():
            schema = manifest["input_schema"]["properties"].get(name) if manifest else None
            if node["type"] == "logic.merge":
                schema = node["config"].get("value_schema")
            node["inputs"][name] = scrub(binding, f"node:{node['id']}:{name}", schema)
    for name, binding in portable["outputs"].items():
        portable["outputs"][name] = scrub(binding, f"output:{name}")
    dependencies = [
        {
            "type": kind,
            "type_version": version,
            "contract_digest": canonical_hash(node_manifests()[kind, version])
            if (kind, version) in node_manifests()
            else None,
        }
        for kind, version in sorted({(n["type"], n["type_version"]) for n in document["nodes"]})
    ]
    package: JsonObject = {
        "export_schema_version": "1.0",
        "definition": portable,
        "compatibility": {
            "profile": (
                "linear_report_contract_v1"
                if retired_report_issues(document) and not linear_execution_issues(document)
                else "structured_workflow_contract_v1"
            ),
            "node_dependencies": dependencies,
            "required_connection_aliases": sorted(document["connection_bindings"]),
            "unresolved_literal_bindings": unresolved,
            "unresolved_default_bindings": unresolved_defaults,
            "activation_allowed": False,
        },
    }
    package["document_hash"] = canonical_hash(package)
    return package
