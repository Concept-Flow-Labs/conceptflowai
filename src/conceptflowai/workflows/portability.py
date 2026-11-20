"""Portable packages become reviewed drafts, never executable authority."""

from __future__ import annotations

import hmac
import json
import re
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal
from uuid import UUID

from jsonschema import Draft202012Validator
from pydantic import Field, ValidationError, field_validator

from conceptflowai.workflows.documents import (
    StrictModel,
    WorkflowDocumentError,
    _bounded,
    _postgres_text,
    admit_draft,
    canonical_hash,
    export_package,
)
from conceptflowai.workflows.profiles import linear_execution_issues
from conceptflowai.workflows.validation import (
    MAX_DOCUMENT_BYTES,
    _input_schema_issues,
    node_manifests,
)

JsonObject = dict[str, Any]
MAX_IMPORT_BYTES = MAX_DOCUMENT_BYTES
MAX_IMPORT_REQUEST_BYTES = 6 * MAX_IMPORT_BYTES + 4096
_PREVIEW_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000001")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_BoundedText = Annotated[str, Field(min_length=1, max_length=MAX_IMPORT_BYTES)]


class ImportPreviewRequest(StrictModel):
    # The domain parser enforces raw UTF-8 bytes and returns 413. A smaller
    # Pydantic character limit would turn that condition into generic HTTP 422.
    package_json: str = Field(min_length=1, max_length=MAX_IMPORT_REQUEST_BYTES, repr=False)


class ImportWorkflowRequest(ImportPreviewRequest):
    reviewed_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=200, repr=False)

    @field_validator("name")
    @classmethod
    def valid_text(cls, value: str) -> str:
        _postgres_text(value)
        return value


class _Dependency(StrictModel):
    type: _BoundedText
    type_version: _BoundedText
    contract_digest: str | None

    @field_validator("contract_digest")
    @classmethod
    def valid_digest(cls, value: str | None) -> str | None:
        if value is not None and _DIGEST.fullmatch(value) is None:
            raise ValueError
        return value


class _Compatibility(StrictModel):
    profile: Literal["linear_report_contract_v1", "structured_workflow_contract_v1"]
    node_dependencies: list[_Dependency]
    required_connection_aliases: list[_BoundedText]
    unresolved_literal_bindings: list[_BoundedText]
    unresolved_default_bindings: list[_BoundedText]
    activation_allowed: bool

    @field_validator("activation_allowed")
    @classmethod
    def activation_is_false(cls, value: bool) -> bool:
        if value:
            raise ValueError
        return value


class _Package(StrictModel):
    export_schema_version: Literal["1.0"]
    definition: JsonObject
    compatibility: _Compatibility
    document_hash: str


@dataclass(frozen=True)
class PreparedImport:
    definition: JsonObject = field(repr=False)
    package_hash: str
    name: str = field(repr=False)
    description: str = field(repr=False)
    required_inputs: list[str]
    warnings: list[str]


def _invalid_package() -> WorkflowDocumentError:
    return WorkflowDocumentError(
        "IMPORT_PACKAGE_INVALID", "Choose a supported, finite workflow export package."
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError


def prepare_import(raw: str) -> PreparedImport:
    """Verify original package integrity, then independently remove private values.

    Compatibility declarations are untrusted hints. Node availability, publishing,
    resources and account grants remain separate authorization/validation checks.
    No source text, identity or compatibility claim is retained in the draft.
    """
    if not isinstance(raw, str):
        raise _invalid_package()
    try:
        size = len(raw.encode("utf-8"))
    except UnicodeError:
        raise _invalid_package() from None
    if size > MAX_IMPORT_BYTES:
        raise WorkflowDocumentError(
            "IMPORT_PACKAGE_TOO_LARGE", "Choose a workflow export no larger than 1 MiB.", 413
        )
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        _bounded(value)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise _invalid_package() from None
    if not isinstance(value, dict):
        raise _invalid_package()
    if "document_hash" in value and (
        not isinstance(value["document_hash"], str)
        or _DIGEST.fullmatch(value["document_hash"]) is None
    ):
        raise WorkflowDocumentError(
            "IMPORT_HASH_INVALID", "The workflow export checksum is invalid. Export it again."
        )
    try:
        package = _Package.model_validate(value)
    except ValidationError:
        raise _invalid_package() from None
    original = {name: item for name, item in value.items() if name != "document_hash"}
    if not hmac.compare_digest(canonical_hash(original), package.document_hash):
        raise WorkflowDocumentError(
            "IMPORT_HASH_INVALID", "The workflow export checksum is invalid. Export it again."
        )

    # Exported IDs use wf_import. Normalize before calling the existing exporter,
    # which deliberately accepts only server-owned workflow UUID identities.
    normalized = admit_draft(package.definition, _PREVIEW_WORKFLOW_ID)
    sanitized = export_package(normalized)
    definition = admit_draft(sanitized["definition"], _PREVIEW_WORKFLOW_ID)
    required_inputs = list(definition["input_schema"].get("required", []))
    warnings = [
        "Choose fresh inputs and review this draft before publishing or running it.",
        "Compatibility and permissions must be checked in this installation before publication.",
    ]
    hints = package.compatibility
    actual = sanitized["compatibility"]
    if (
        hints.unresolved_literal_bindings
        or actual["unresolved_literal_bindings"]
        or any(name.startswith("unresolved_") for name in required_inputs)
    ):
        warnings.append("Some required inputs need replacement values; review them before running.")
    if hints.unresolved_default_bindings or actual["unresolved_default_bindings"]:
        warnings.append(
            "Review replacement inputs for optional defaults omitted from portable copies."
        )
    if hints.required_connection_aliases or actual["required_connection_aliases"]:
        warnings.append(
            "Connection references are not imported; configure required accounts separately."
        )
    if normalized.get("ui"):
        warnings.append("Private display metadata was removed; arrange the draft steps as needed.")
    if any(
        before["config"] != after["config"]
        for before, after in zip(normalized["nodes"], definition["nodes"], strict=True)
    ):
        warnings.append("Step settings were sanitized; review their current validation issues.")
    return PreparedImport(
        definition,
        package.document_hash,
        definition["name"],
        definition["description"],
        required_inputs,
        warnings,
    )


def report_editor_ready(definition: JsonObject) -> bool:
    """Recognize the report editor's shape; this never grants publication authority."""
    schema = definition.get("input_schema", {})
    if not isinstance(schema, dict):
        return False
    properties = schema.get("properties", {})
    if not isinstance(properties, dict) or set(properties) not in ({"source_file"}, {"sales_file"}):
        return False
    input_name, file_schema = next(iter(properties.items()))
    if (
        schema.get("type") != "object"
        or not isinstance(file_schema, dict)
        or file_schema.get("type") != "string"
        or schema.get("required") != [input_name]
        or schema.get("additionalProperties") is not False
        or "const" in file_schema
        or "enum" in file_schema
        or definition.get("connection_bindings")
    ):
        return False
    if _input_schema_issues(schema) or not Draft202012Validator(schema).is_valid(
        {input_name: str(_PREVIEW_WORKFLOW_ID)}
    ):
        return False
    nodes = definition.get("nodes", [])
    by_id = {node["id"]: node for node in nodes}
    edges = definition.get("edges", [])
    if len(nodes) < 4 or len(by_id) != len(nodes) or len(edges) != len(nodes) - 1:
        return False
    outgoing: dict[str, str] = {}
    incoming: set[str] = set()
    for edge in edges:
        if (
            edge["port"] != "success"
            or edge["from"] not in by_id
            or edge["to"] not in by_id
            or edge["from"] in outgoing
            or edge["to"] in incoming
        ):
            return False
        outgoing[edge["from"]] = edge["to"]
        incoming.add(edge["to"])
    current: str | None = definition.get("entry_node_id")
    if current in incoming:
        return False
    ordered = []
    visited = set()
    while isinstance(current, str) and current in by_id and current not in visited:
        visited.add(current)
        ordered.append(by_id[current])
        current = outgoing.get(current)
    if current is not None or len(visited) != len(nodes):
        return False
    calculation_steps = ordered[1:-2]
    filtered = bool(calculation_steps and calculation_steps[0]["type"] == "table.filter")
    aggregates = calculation_steps[1:] if filtered else calculation_steps
    if (
        ordered[0]["type"] not in {"file.read_csv", "file.read_xlsx"}
        or not aggregates
        or any(node["type"] != "table.aggregate" for node in aggregates)
        or ordered[-2]["type"] != "report.render_pdf"
        or ordered[-1]["type"] != "artifact.output"
        or ordered[0]["inputs"] != {"artifact_id": {"source": "input", "pointer": f"/{input_name}"}}
    ):
        return False
    if filtered and linear_execution_issues(definition):
        return False
    if filtered:
        node = calculation_steps[0]
        manifest = node_manifests().get((node["type"], node["type_version"]))
        if manifest is None or not Draft202012Validator(manifest["config_schema"]).is_valid(
            node["config"]
        ):
            return False
    for previous, node in zip(ordered, ordered[1:], strict=False):
        name, pointer = (
            ("metrics", "/metrics")
            if node["type"] == "report.render_pdf"
            else ("artifact_id", "/artifact_id")
            if node["type"] == "artifact.output"
            else ("table_artifact", "/table_artifact")
        )
        if node["inputs"] != {
            name: {"source": "node", "node_id": previous["id"], "pointer": pointer}
        }:
            return False
    return definition.get("outputs") == {
        "report": {"source": "node", "node_id": ordered[-1]["id"], "pointer": "/artifact_id"}
    }
