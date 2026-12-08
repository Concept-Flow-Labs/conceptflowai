"""Author workflow definitions using the same contract as the canvas."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

from conceptflowai.workflows.control import DAG_PROFILE, JOIN_NODE, dag_execution
from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    admit_draft,
    empty_definition,
)
from conceptflowai.workflows.field_mapping import FIELD_MAPPING_NODE, field_mapping_schema
from conceptflowai.workflows.profiles import execution_issues
from conceptflowai.workflows.validation import ValidationResult, node_manifests, validate_workflow

__all__ = ["Workflow", "WorkflowDocumentError", "validate_definition"]


def validate_definition(definition: Any) -> ValidationResult:
    """Validate graph structure and execution rules without a deployment."""
    result = validate_workflow(definition)
    return ValidationResult(execution_issues(definition)) if result.valid else result


class Workflow:
    """Build a typed workflow with stable step IDs and explicit dependencies."""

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
        self,
        step_id: str,
        *,
        fields: Mapping[str, str] | None = None,
        label: str = "Map Fields",
        after: str | None = None,
    ) -> Workflow:
        """Select fields with an output-name to input-name mapping, or pass through."""
        config: dict[str, Any] = {}
        if fields is not None:
            config["fields"] = [
                {"source": source, "target": target} for target, source in fields.items()
            ]
        return self._append(step_id, FIELD_MAPPING_NODE, label, config, after)

    def action(
        self,
        step_id: str,
        *,
        source: str,
        output_schema: dict[str, Any],
        label: str = "Action Node",
        after: str | None = None,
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
            after,
        )

    def parallel(self, *, max_steps: int = 4, max_attempts: int = 1) -> Workflow:
        """Enable independent paths and set their execution limits."""
        self._draft["policy"].update(
            execution_profile=DAG_PROFILE, max_parallel_steps=max_steps, max_attempts=max_attempts
        )
        return self

    def join(
        self,
        step_id: str,
        *,
        after: Sequence[str],
        trigger_rule: Literal["all_success", "all_terminal"] = "all_success",
        label: str = "Join",
    ) -> Workflow:
        """Collect settled upstream steps in the order listed by after."""
        if isinstance(after, str) or len(after) < 2 or len(set(after)) != len(after):
            raise ValueError("Choose at least two distinct upstream step IDs.")
        for parent in after:
            self._node(parent)
        if not dag_execution(self._draft):
            self.parallel()
        return self._add(step_id, JOIN_NODE, label, {"trigger_rule": trigger_rule}, {}, after)

    def result(self, step_id: str) -> Workflow:
        """Choose the step whose value is returned as the workflow result."""
        self._node(step_id)
        self._draft["outputs"] = {
            "result": {"source": "node", "node_id": step_id, "pointer": "/value"},
        }
        return self

    def _node(self, step_id: str) -> dict[str, Any]:
        nodes: list[dict[str, Any]] = self._draft["nodes"]
        for node in nodes:
            if node["id"] == step_id:
                return node
        raise ValueError("Choose a previously declared step ID.")

    def _append(
        self, step_id: str, kind: str, label: str, config: dict[str, Any], after: str | None
    ) -> Workflow:
        nodes = self._draft["nodes"]
        binding: dict[str, Any] = {"source": "input", "pointer": ""}
        schema = self._draft["input_schema"]
        parent = self._node(after) if after is not None else nodes[-1] if nodes else None
        if parent is not None:
            if parent["type"] == FIELD_MAPPING_NODE:
                schema = field_mapping_schema(parent["config"])
            elif parent["type"] == JOIN_NODE:
                schema = node_manifests()[JOIN_NODE, "1.0.0"]["output_schema"]["properties"][
                    "value"
                ]
            else:
                schema = parent["config"]["output_schema"]
            binding = {"source": "node", "node_id": parent["id"], "pointer": "/value"}
            if parent["id"] != nodes[-1]["id"] and not dag_execution(self._draft):
                self.parallel()
        return self._add(
            step_id,
            kind,
            label,
            {"input_schema": copy.deepcopy(schema), **config},
            {"value": binding},
            [parent["id"]] if parent is not None else [],
        )

    def _add(
        self,
        step_id: str,
        kind: str,
        label: str,
        config: dict[str, Any],
        inputs: dict[str, Any],
        parents: Sequence[str],
    ) -> Workflow:
        if not self._draft["nodes"]:
            self._draft["entry_node_id"] = step_id
        self._draft["edges"].extend(
            {"from": parent, "to": step_id, "port": "success"} for parent in parents
        )
        self._draft["nodes"].append(
            {
                "id": step_id,
                "type": kind,
                "type_version": "1.0.0",
                "label": label,
                "inputs": inputs,
                "config": config,
            }
        )
        return self.result(step_id)

    def compile(self) -> dict[str, Any]:
        """Return a detached, validated draft for the canonical workflow contract."""
        definition = admit_draft(self._draft, self._id)
        result = validate_definition(definition)
        if not result.valid:
            raise WorkflowDocumentError(
                "WORKFLOW_INVALID", "Correct the workflow validation issues.", issues=result.issues
            )
        return definition
