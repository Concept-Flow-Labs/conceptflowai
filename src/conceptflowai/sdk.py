"""Author linear workflow definitions using the same contract as the canvas."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    admit_draft,
    empty_definition,
)
from conceptflowai.workflows.field_mapping import FIELD_MAPPING_NODE, field_mapping_schema
from conceptflowai.workflows.profiles import execution_issues
from conceptflowai.workflows.validation import ValidationResult, validate_workflow

__all__ = ["Workflow", "WorkflowDocumentError", "validate_definition"]


def validate_definition(definition: Any) -> ValidationResult:
    """Validate graph structure and execution rules without a deployment."""
    result = validate_workflow(definition)
    return ValidationResult(execution_issues(definition)) if result.valid else result


class Workflow:
    """Build a typed workflow whose steps run in declaration order."""

    def __init__(
        self,
        key: str,
        *,
        name: str,
        input_schema: dict[str, Any],
        description: str = "",
    ) -> None:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Provide a stable workflow key.")
        self._id = uuid5(NAMESPACE_URL, "conceptflowai/workflows/" + key)
        self._draft = empty_definition(self._id, name, description)
        self._draft["input_schema"] = copy.deepcopy(input_schema)

    def map_fields(
        self, step_id: str, *, fields: Mapping[str, str] | None = None, label: str = "Map Fields"
    ) -> Workflow:
        """Select fields with an output-name to input-name mapping, or pass through."""
        config: dict[str, Any] = {}
        if fields is not None:
            config["fields"] = [
                {"source": source, "target": target} for target, source in fields.items()
            ]
        return self._append(step_id, FIELD_MAPPING_NODE, label, config)

    def action(
        self,
        step_id: str,
        *,
        source: str,
        output_schema: dict[str, Any],
        label: str = "Action Node",
    ) -> Workflow:
        """Declare a Python Action whose source requires review before publication."""
        return self._append(
            step_id,
            "python.function",
            label,
            {
                "source": source,
                "output_schema": copy.deepcopy(output_schema),
                "approved_source_hash": "",
            },
        )

    def _append(self, step_id: str, kind: str, label: str, config: dict[str, Any]) -> Workflow:
        nodes = self._draft["nodes"]
        binding: dict[str, Any] = {"source": "input", "pointer": ""}
        schema = self._draft["input_schema"]
        if nodes:
            previous = nodes[-1]
            previous_config = previous["config"]
            schema = (
                field_mapping_schema(previous_config)
                if previous["type"] == FIELD_MAPPING_NODE
                else previous_config["output_schema"]
            )
            binding = {"source": "node", "node_id": previous["id"], "pointer": "/value"}
            self._draft["edges"].append({"from": previous["id"], "to": step_id, "port": "success"})
        else:
            self._draft["entry_node_id"] = step_id
        nodes.append(
            {
                "id": step_id,
                "type": kind,
                "type_version": "1.0.0",
                "label": label,
                "inputs": {"value": binding},
                "config": {"input_schema": copy.deepcopy(schema), **config},
            }
        )
        self._draft["outputs"] = {
            "result": {"source": "node", "node_id": step_id, "pointer": "/value"},
        }
        return self

    def compile(self) -> dict[str, Any]:
        """Return a detached, validated draft for the canonical workflow contract."""
        definition = admit_draft(self._draft, self._id)
        result = validate_definition(definition)
        if not result.valid:
            raise WorkflowDocumentError(
                "WORKFLOW_INVALID", "Correct the workflow validation issues.", issues=result.issues
            )
        return definition
