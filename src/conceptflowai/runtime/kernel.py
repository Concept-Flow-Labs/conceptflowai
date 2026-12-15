"""Bounded node execution independent of queues and database state.

Only trusted server code supplies handlers. The default registry is empty; a
published contract or a request can never install a Python implementation.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator

from conceptflowai.workflows.conditions import (
    MISSING,
    ConditionError,
    evaluate_condition,
    select_case,
)
from conceptflowai.workflows.control import (
    BRANCH_TYPES,
    CONDITIONAL_NODE,
    CONTROL_TYPES,
    JOIN_NODE,
    MERGE_NODE,
    analyze_control,
    dag_execution,
)
from conceptflowai.workflows.documents import (
    InstalledImplementation,
    WorkflowDocumentError,
    _bounded,
    _storage_json_size,
    canonical_hash,
    publication_snapshot,
)
from conceptflowai.workflows.profiles import execution_issues
from conceptflowai.workflows.validation import (
    JSON_NODE_TYPES,
    effective_node_schemas,
    node_manifests,
    validate_workflow,
)

JsonObject = dict[str, Any]
MAX_INLINE_BYTES = 262_144
_POINTER = re.compile(r"^(?:/(?:[^~/]|~[01])*)*$")
_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def next_node(definition: JsonObject, node_id: str, output: JsonObject) -> str | None:
    edges = [edge for edge in definition["edges"] if edge["from"] == node_id]
    if not edges:
        return None
    port = output.get("selected_port") if len(edges) > 1 else "success"
    for edge in edges:
        if edge["port"] == port:
            return edge["to"]  # type: ignore[no-any-return]
    raise KernelError("NODE_OUTPUT_INVALID")


class KernelError(RuntimeError):
    """Safe, classified error; private exception details never become messages."""

    def __init__(
        self, code: str, retryable: bool = False, *, details: dict[str, int] | None = None
    ) -> None:
        super().__init__("The workflow step could not execute safely.")
        self.code = code if _CODE.fullmatch(code) else "NODE_EXECUTION_FAILED"
        self.retryable = retryable
        self.details = {
            key: value
            for key, value in (details or {}).items()
            if key in {"row", "column"}
            and type(value) is int
            and 1 <= value <= (200 if key == "column" else 10_001)
        }


def _not_cancelled() -> bool:
    return False


def _heartbeat_ok() -> bool:
    return True


@dataclass(frozen=True)
class NodeContext:
    run_id: UUID
    workspace_id: UUID
    step_id: UUID
    attempt_id: UUID
    cancelled: Callable[[], bool] = field(default=_not_cancelled, repr=False)
    heartbeat: Callable[[], bool] = field(default=_heartbeat_ok, repr=False)
    preview: bool = False

    def checkpoint(self) -> None:
        if self.cancelled():
            raise KernelError("EXECUTION_CANCELLED")
        if not self.heartbeat():
            raise KernelError("LEASE_LOST")


NodeHandler = Callable[[JsonObject, JsonObject, NodeContext], JsonObject]


@dataclass(frozen=True)
class ExecutableNode:
    implementation: InstalledImplementation
    handler: NodeHandler = field(repr=False)


def resolve_pointer(value: Any, pointer: str) -> Any:
    """Resolve strict RFC 6901 escapes over objects only, never Python attributes.

    Array indexes and optional/default bindings are outside the current profile.
    An empty pointer selects the complete value; missing and null stay distinct.
    """
    if not isinstance(pointer, str) or len(pointer) > 1000 or not _POINTER.fullmatch(pointer):
        raise KernelError("BINDING_UNRESOLVED")
    current = value
    for token in pointer.split("/")[1:]:
        name = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or name not in current:
            raise KernelError("BINDING_UNRESOLVED")
        current = current[name]
    return copy.deepcopy(current)


class ExecutionKernel:
    def __init__(
        self,
        registry: Mapping[tuple[str, str], ExecutableNode] | None = None,
        *,
        max_inline_bytes: int = MAX_INLINE_BYTES,
        registry_verifier: Callable[[ExecutionKernel], None] | None = None,
    ) -> None:
        if type(max_inline_bytes) is not int or not 1 <= max_inline_bytes <= MAX_INLINE_BYTES:
            raise ValueError("Inline JSON limit must be within the platform ceiling")
        self.max_inline_bytes = max_inline_bytes
        self._registry_verifier = registry_verifier
        self._registry = {
            key: ExecutableNode(
                InstalledImplementation(
                    entry.implementation.implementation_digest,
                    copy.deepcopy(entry.implementation.asset_digests),
                ),
                entry.handler,
            )
            for key, entry in (registry or {}).items()
        }
        self._manifests = copy.deepcopy(node_manifests())

    def _verify_installed_code(self) -> None:
        if self._registry_verifier is not None:
            self._registry_verifier(self)

    def installed_implementations(self) -> dict[tuple[str, str], InstalledImplementation]:
        return {
            key: InstalledImplementation(
                entry.implementation.implementation_digest,
                copy.deepcopy(entry.implementation.asset_digests),
            )
            for key, entry in self._registry.items()
        }

    def _object(self, value: Any, code: str, schema: JsonObject | None = None) -> JsonObject:
        try:
            if not isinstance(value, dict):
                raise ValueError
            _bounded(value)
            if _storage_json_size(value) > self.max_inline_bytes:
                raise KernelError(
                    "OUTPUT_LIMIT_EXCEEDED"
                    if code in {"NODE_OUTPUT_INVALID", "WORKFLOW_OUTPUT_INVALID"}
                    else "INPUT_LIMIT_EXCEEDED"
                )
            if schema is not None and not Draft202012Validator(schema).is_valid(value):
                raise ValueError
        except KernelError:
            raise
        except (ValueError, TypeError, RecursionError, OverflowError, WorkflowDocumentError):
            raise KernelError(code) from None
        return copy.deepcopy(value)

    @staticmethod
    def _order(definition: JsonObject) -> tuple[str, ...]:
        if not validate_workflow(definition).valid:
            raise KernelError("WORKFLOW_SNAPSHOT_INVALID")
        if execution_issues(definition):
            raise KernelError("NODE_PROFILE_UNSUPPORTED")
        return tuple(analyze_control(definition, node_manifests()).order)

    def verify_snapshot(
        self,
        definition: JsonObject,
        definition_hash: str,
        execution_hash: str,
        pinned_dependencies: list[JsonObject],
        *,
        preview: bool = False,
    ) -> tuple[str, ...]:
        self._verify_installed_code()
        order = self._order(definition)
        try:
            snapshot = publication_snapshot(
                definition,
                definition["revision"],
                self.installed_implementations(),
                preview=preview,
            )
        except (WorkflowDocumentError, KeyError, TypeError, ValueError, RecursionError):
            raise KernelError("NODE_IMPLEMENTATION_UNAVAILABLE") from None
        try:
            matches = (
                snapshot.definition_hash == definition_hash
                and snapshot.execution_hash == execution_hash
                and canonical_hash(snapshot.pinned_dependencies)
                == canonical_hash(pinned_dependencies)
            )
        except (ValueError, TypeError, RecursionError):
            matches = False
        if not matches:
            raise KernelError("WORKFLOW_SNAPSHOT_MISMATCH")
        for dependency in snapshot.pinned_dependencies:
            manifest = self._manifests.get((dependency["type"], dependency["type_version"]))
            if manifest is None or canonical_hash(manifest) != dependency["manifest_digest"]:
                raise KernelError("WORKFLOW_SNAPSHOT_MISMATCH")
        for node in definition["nodes"]:
            manifest = self._manifests[node["type"], node["type_version"]]
            if (
                manifest.get("side_effect_class") != "none"
                and node["type"] not in {"connector.operation", "ai.analyze"}
            ) or (not manifest.get("deterministic") and node["type"] not in JSON_NODE_TYPES):
                raise KernelError("NODE_PROFILE_UNSUPPORTED")
        return order

    def validate_inputs(self, definition: JsonObject, inputs: Any) -> JsonObject:
        self._order(definition)
        return self._object(inputs, "WORKFLOW_INPUT_INVALID", definition["input_schema"])

    @staticmethod
    def _node(definition: JsonObject, node_id: str) -> JsonObject:
        for node in definition["nodes"]:
            if node["id"] == node_id:
                return node  # type: ignore[no-any-return]
        raise KernelError("UNKNOWN_NODE")

    def _binding(
        self,
        binding: JsonObject,
        inputs: JsonObject,
        node_outputs: Mapping[str, JsonObject],
        available: set[str],
        run_id: UUID,
    ) -> Any:
        source = binding.get("source")
        if source == "literal" and set(binding) == {"source", "value"}:
            return copy.deepcopy(binding["value"])
        if source == "input" and set(binding) == {"source", "pointer"}:
            return resolve_pointer(inputs, binding["pointer"])
        if source == "node" and set(binding) == {"source", "node_id", "pointer"}:
            producer = binding["node_id"]
            if producer not in available or producer not in node_outputs:
                raise KernelError("BINDING_UNRESOLVED")
            return resolve_pointer(node_outputs[producer], binding["pointer"])
        if source == "system" and binding == {"source": "system", "key": "run_id"}:
            return str(run_id)
        raise KernelError("BINDING_UNSUPPORTED")

    def resolve_node_inputs(
        self,
        definition: JsonObject,
        node_id: str,
        inputs: JsonObject,
        node_outputs: Mapping[str, JsonObject],
        run_id: UUID,
        *,
        join_results: list[JsonObject] | None = None,
    ) -> JsonObject:
        order = self._order(definition)
        if node_id not in order:
            raise KernelError("UNKNOWN_NODE")
        checked = self.validate_inputs(definition, inputs)
        node = self._node(definition, node_id)
        available = set(order[: order.index(node_id)])
        if node["type"] in BRANCH_TYPES:

            def operand(binding: JsonObject) -> Any:
                reference = {
                    key: value
                    for key, value in binding.items()
                    if key not in {"optional", "default"}
                }
                try:
                    return self._binding(reference, checked, node_outputs, available, run_id)
                except KernelError as error:
                    if error.code == "BINDING_UNRESOLVED":
                        return MISSING
                    raise

            config = node["config"]
            try:
                if node["type"] == CONDITIONAL_NODE:
                    matched = evaluate_condition(config["condition"], operand)
                    port = "true" if matched else "false"
                else:
                    selector = config["selector"]
                    value = operand(selector)
                    if value is MISSING and selector.get("optional") is True:
                        value = selector["default"]
                    port = select_case(value, config["cases"])
            except ConditionError as error:
                raise KernelError(error.code) from None
            return {"selected_port": port}
        manifest = self._manifests[node["type"], node["type_version"]]
        input_schema, output_schema = effective_node_schemas(node, manifest)
        if node["type"] == JOIN_NODE:
            return self._object(
                {"value": {"results": join_results}}, "NODE_INPUT_INVALID", output_schema
            )
        if node["type"] == MERGE_NODE:
            selected = node_outputs.get(node["config"]["branch_node_id"], {}).get("selected_port")
            if not isinstance(selected, str) or selected + "_value" not in node["inputs"]:
                raise KernelError("BINDING_UNRESOLVED")
            value = self._binding(
                node["inputs"][selected + "_value"], checked, node_outputs, available, run_id
            )
            return self._object({"value": value}, "NODE_INPUT_INVALID", output_schema)
        resolved = {
            name: self._binding(binding, checked, node_outputs, available, run_id)
            for name, binding in node["inputs"].items()
        }
        return self._object(resolved, "NODE_INPUT_INVALID", input_schema)

    def execute_node(
        self,
        definition: JsonObject,
        node_id: str,
        resolved_inputs: JsonObject,
        context: NodeContext,
    ) -> JsonObject:
        self._verify_installed_code()
        self._order(definition)
        node = self._node(definition, node_id)
        key = node["type"], node["type_version"]
        entry = self._registry.get(key)
        if entry is None:
            raise KernelError("NODE_IMPLEMENTATION_UNAVAILABLE")
        manifest = self._manifests[key]
        input_schema, output_schema = effective_node_schemas(node, manifest)
        if node["type"] in CONTROL_TYPES:
            # Control steps prepare the selected port or selected value from committed data.
            input_schema = output_schema
        if manifest.get("side_effect_class") != "none" or not manifest.get("deterministic"):
            raise KernelError("NODE_PROFILE_UNSUPPORTED")
        checked = self._object(resolved_inputs, "NODE_INPUT_INVALID", input_schema)
        config = self._object(node["config"], "NODE_CONFIG_INVALID", manifest["config_schema"])
        context.checkpoint()
        try:
            result = entry.handler(checked, config, context)
        except KernelError:
            raise
        except Exception:
            raise KernelError("NODE_EXECUTION_FAILED") from None
        context.checkpoint()
        return self._object(result, "NODE_OUTPUT_INVALID", output_schema)

    def validate_node_output(self, definition: JsonObject, node_id: str, result: Any) -> JsonObject:
        node = self._node(definition, node_id)
        _, schema = effective_node_schemas(
            node, self._manifests[node["type"], node["type_version"]]
        )
        return self._object(result, "NODE_OUTPUT_INVALID", schema)

    def resolve_outputs(
        self,
        definition: JsonObject,
        inputs: JsonObject,
        node_outputs: Mapping[str, JsonObject],
        run_id: UUID,
    ) -> JsonObject:
        checked = self.validate_inputs(definition, inputs)
        path = set(node_outputs) if dag_execution(definition) else set()
        if not dag_execution(definition):
            current: str | None = definition["entry_node_id"]
            while current is not None:
                if current not in node_outputs:
                    raise KernelError("BINDING_UNRESOLVED")
                path.add(current)
                current = next_node(definition, current, node_outputs[current])
        resolved = {
            name: self._binding(binding, checked, node_outputs, path, run_id)
            for name, binding in definition["outputs"].items()
        }
        return self._object(resolved, "WORKFLOW_OUTPUT_INVALID")
