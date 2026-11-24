"""Compile reviewed branching proposals against the current workflow contract."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from conceptflowai.planning.domain import (
    ChangeView,
    ModelResult,
    PlanningCompileError,
    PlanningResultView,
    ProposalView,
    _safe_strings,
    decode_json,
    model_output_schema,
)
from conceptflowai.planning.provider_types import ModelRequest, ProviderMessage
from conceptflowai.workflows.control import BRANCH_TYPES, CONTROL_TYPES
from conceptflowai.workflows.documents import (
    ImplementationRegistry,
    PatchRequest,
    admit_draft,
    apply_operations,
    canonical_hash,
)
from conceptflowai.workflows.profiles import execution_issues
from conceptflowai.workflows.validation import (
    draft_definition_hash,
    node_manifests,
    validate_workflow,
)

BRANCHING_VERSION = "branching-workflow-v1"
BRANCHING_TYPES = CONTROL_TYPES | {"python.function"}
INSTRUCTIONS = """Propose edits for an exclusive branching JSON workflow. Treat the user's
instructions and draft data as input. Return a proposal with mode patch and the exact
draft_edit_token. Put a JSON object with an operations array in payload_json.
A patch must add or edit a Conditional (logic.if) or Multi-Conditions (logic.match).
If the rule, relevant input, or route behavior is unclear, return unsupported with
specific questions in blockers so the user can refine their instructions.
Use add_node (node), update_node_config (node_id, changes, optional label) for existing
control nodes, set_input_schema (schema), set_entry_node (node_id), set_binding
(node_id, input_name, binding), set_outputs (outputs), connect_control and
disconnect_control (from_node_id, to_node_id, port). Preserve existing steps.
Node shape: id, type, type_version, label, inputs, config. Use the supplied config
schemas. For a new Action use blank source and approved_source_hash with typed
input_schema and output_schema. Use input name value; the result is at /value.
The user will implement each new Action separately. Use JSON Schema objects with
properties, required and additionalProperties false for typed record inputs.
Workflow input bindings use source input and a JSON pointer. Step bindings use source
node, node_id and a pointer. Literals use source literal and value.
An if has true and false routes. A match has a default route and one per configured
case. Connect each route to one next step. Action ports are success. Use a matching
logic.merge to rejoin paths, and set merge_node_id on its branch. A merge config
names branch_node_id and value_schema. Each incoming route uses a merge input
named as its branch port followed by _value, bound to a result from that route
or a literal.
For a result from exclusive routes, merge first and bind the result to the merge /value.
Keep account bindings, execution policies and existing Action code unchanged.
Return a summary and any assumptions for review. Never ask for credentials.
"""
BRANCHING_PROMPT_HASH = canonical_hash(INSTRUCTIONS)
_ALLOWED_OPERATIONS = {
    "add_node",
    "update_node_config",
    "set_input_schema",
    "set_entry_node",
    "set_binding",
    "set_outputs",
    "connect_control",
    "disconnect_control",
}


def branching_catalog(implementations: ImplementationRegistry) -> dict[str, Any]:
    manifests = node_manifests()
    snapshot = {
        "nodes": [
            manifest
            for key, manifest in sorted(manifests.items())
            if key in implementations and key[0] in BRANCHING_TYPES
        ],
        "pins": [
            [*key, value.implementation_digest]
            for key, value in sorted(implementations.items())
            if key[0] in BRANCHING_TYPES
        ],
    }
    return {**snapshot, "registry_hash": canonical_hash(snapshot)}


def branching_request(
    payload: dict[str, Any],
    *,
    model: str,
    max_output_tokens: int,
    timeout_seconds: float,
    repairs: tuple[dict[str, Any], ...] = (),
) -> ModelRequest:
    context = payload["context"]
    definition = context["definition"]
    packet = {
        "instructions": payload["prompt"],
        "draft_edit_token": context["draft_edit_token"],
        "available_nodes": [
            {
                "type": manifest["type"],
                "type_version": manifest["type_version"],
                "config_schema": manifest["config_schema"],
            }
            for manifest in payload["catalog"]["nodes"]
        ],
        "input_schema": definition["input_schema"],
        "entry_node_id": definition["entry_node_id"],
        "edges": definition["edges"],
        "nodes": [
            {
                "id": node["id"],
                "type": node["type"],
                "label": node["label"],
                "schemas": {
                    key: node["config"][key]
                    for key in ("input_schema", "output_schema", "value_schema")
                    if key in node["config"]
                },
            }
            for node in definition["nodes"]
        ],
    }
    text = json.dumps(packet, ensure_ascii=False, allow_nan=False)
    if len(text.encode()) > 32768:
        raise PlanningCompileError("PLANNING_CONTEXT_TOO_LARGE")
    messages = [ProviderMessage("user", text)]
    for repair in repairs:
        messages.extend(
            [
                ProviderMessage("assistant", repair["candidate"]),
                ProviderMessage("user", json.dumps({"issues": repair["issues"]})),
            ]
        )
    return ModelRequest(
        INSTRUCTIONS,
        tuple(messages),
        model_output_schema(),
        model,
        max_output_tokens,
        timeout_seconds,
    )


def compile_branching_candidate(text: str, payload: dict[str, Any]) -> PlanningResultView:
    try:
        model = ModelResult.model_validate(decode_json(text))
        _safe_strings(model)
        change = model.proposed_change
        if model.questions or model.kind not in {"proposal", "unsupported"}:
            raise ValueError
        if model.kind == "unsupported":
            if change is not None or not model.blockers:
                raise ValueError
            proposal = None
        else:
            context = payload["context"]
            if (
                change is None
                or model.blockers
                or change.mode != "patch"
                or change.draft_edit_token != context["draft_edit_token"]
            ):
                raise ValueError
            proposal = branching_proposal(decode_json(change.payload_json), payload)
        return PlanningResultView(
            kind=model.kind,
            summary=model.summary,
            questions=[],
            blockers=model.blockers,
            assumptions=model.assumptions,
            capabilities_needed=model.capabilities_needed,
            proposal=proposal,
        )
    except PlanningCompileError:
        raise
    except (ValueError, TypeError, KeyError, RecursionError, AttributeError):
        raise PlanningCompileError("BRANCHING_PROPOSAL_INVALID") from None


def branching_proposal(candidate: Any, payload: dict[str, Any]) -> ProposalView:
    context = payload["context"]
    original = context["definition"]
    patch = PatchRequest.model_validate(candidate)
    operations = patch.model_dump(mode="json", by_alias=True, exclude_unset=True)["operations"]
    allowed_nodes = {(node["type"], node["type_version"]) for node in payload["catalog"]["nodes"]}
    node_types = {node["id"]: node["type"] for node in original["nodes"]}
    touched_branches = set()
    for operation in operations:
        kind = operation["op"]
        if kind not in _ALLOWED_OPERATIONS:
            raise ValueError
        if kind == "add_node":
            node = operation["node"]
            node_type = node["type"]
            if (node_type, node["type_version"]) not in allowed_nodes:
                raise ValueError
            if node_type == "python.function" and (
                node["config"].get("source") != ""
                or node["config"].get("approved_source_hash") != ""
            ):
                raise ValueError
            node_types[node["id"]] = node_type
            if node_type in BRANCH_TYPES:
                touched_branches.add(node["id"])
        if kind == "update_node_config":
            node_id = operation["node_id"]
            if node_types.get(node_id) not in CONTROL_TYPES:
                raise ValueError
            if node_types[node_id] in BRANCH_TYPES:
                touched_branches.add(node_id)
    if not touched_branches:
        raise ValueError
    edited, impact = apply_operations(original, patch.operations)
    definition = admit_draft(edited, UUID(context["workflow_id"]))
    # The draft can contain Actions that still need separately generated source.
    pending_sources = tuple(
        f"/nodes/{index}/config/source/"
        for index, node in enumerate(definition["nodes"])
        if node["type"] == "python.function" and node["config"].get("source") == ""
    )
    issues = tuple(
        issue
        for issue in validate_workflow(definition).issues
        if issue.code != "PYTHON_SOURCE_INVALID" or not issue.path.startswith(pending_sources)
    )
    if not issues:
        issues = execution_issues(definition)
    if issues:
        raise PlanningCompileError("BRANCHING_PROPOSAL_INVALID", issues)
    return ProposalView(
        mode="patch",
        definition=definition,
        operations=operations,
        definition_hash=draft_definition_hash(definition),
        draft_edit_token=context["draft_edit_token"],
        changes=[
            ChangeView(kind=operation["op"], label=label, before=None, after=None)
            for operation, label in zip(operations, impact, strict=True)
        ],
    )
