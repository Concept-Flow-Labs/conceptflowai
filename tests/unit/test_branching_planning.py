"""Branch generation uses the normal draft admission and planning trust boundaries."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from conceptflowai.api.planning import job_view
from conceptflowai.config import PlanningWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.branching import (
    LEGACY_AUTHORING_VERSION,
    WORKFLOW_QUESTIONS,
    branching_request,
    compile_branching_candidate,
)
from conceptflowai.planning.domain import PlanningCompileError, model_output_schema, result_hash
from conceptflowai.planning.provider_types import ModelReply, Usage
from conceptflowai.planning.repository import (
    PlanningClaim,
    PlanningJobRecord,
    PlanningJobs,
    PlanningSubmission,
)
from conceptflowai.planning.service import ClarificationRequest, PlanningServiceError
from conceptflowai.planning.worker import PlanningWorker
from conceptflowai.workflows.documents import canonical_hash, empty_definition
from tests.unit.test_connector_workflow import definition as connector_definition
from tests.unit.test_python_function_planning import (
    IMAGE,
    envelope,
    state_with_function,
    submit,
)


def proposal_input() -> tuple[Any, PlanningSubmission, list[dict[str, Any]]]:
    state = state_with_function()
    state.value = state.value.model_copy(update={"purpose": "branching_workflow", "node_id": None})
    existing = state.current["nodes"][0]
    alternate = {
        **existing,
        "id": "alternate",
        "label": "Alternate path",
        "config": {
            **existing["config"],
            "source": "",
            "approved_source_hash": "",
        },
    }
    branch = {
        "id": "route",
        "type": "logic.if",
        "type_version": "1.0.0",
        "label": "Route by threshold",
        "inputs": {},
        "config": {
            "condition": {
                "op": "gt",
                "left": {"source": "input", "pointer": "/payload/x"},
                "right": {"source": "literal", "value": 10},
            },
        },
    }
    operations: list[dict[str, Any]] = [
        {"op": "add_node", "node": branch},
        {"op": "add_node", "node": alternate},
        {"op": "set_entry_node", "node_id": "route"},
        {"op": "connect_control", "from_node_id": "route", "to_node_id": "code", "port": "true"},
        {
            "op": "connect_control",
            "from_node_id": "route",
            "to_node_id": "alternate",
            "port": "false",
        },
        {"op": "set_outputs", "outputs": {"result": {"source": "input", "pointer": "/payload"}}},
    ]
    submission = submit(state)
    return state, submission, operations


def test_branching_proposal_is_reviewable_and_recompiled_against_current_draft() -> None:
    state, submission, operations = proposal_input()
    payload = submission.input_payload
    outgoing = branching_request(
        payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10
    )
    context = outgoing.messages[0].content
    assert "PRIVATE_EXISTING_SOURCE" not in context
    assert "PRIVATE_SURROUNDING_DESCRIPTION" not in context
    assert "approved_source_hash" not in json.dumps(json.loads(context)["nodes"])
    assert submission.consent_scope["workflow_structure_and_schemas"] is True
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)), payload
    )
    assert result.proposal is not None
    assert result.proposal.definition["entry_node_id"] == "route"
    assert result.proposal.definition["nodes"][0] == state.current["nodes"][0]
    assert state.current["entry_node_id"] == "code"
    expected_hash = result_hash(result)
    state.repository.get.return_value = SimpleNamespace(
        workflow_id=state.workflow_id,
        target_workflow_id=state.workflow_id,
        prompt_version=submission.prompt_version,
        prompt_hash=submission.prompt_hash,
        schema_hash=canonical_hash(model_output_schema()),
        catalog_hash=submission.catalog_hash,
        context_hash=submission.context_hash,
        input_hash=canonical_hash(payload),
        expected_draft_edit_token=state.token,
        result_hash=expected_hash,
    )
    state.repository.input_payload.return_value = payload

    def apply(_user: Any, _job: Any, _version: Any, _hash: Any, prepare: Any) -> Any:
        return prepare(state.workflow_id, state.current, result.model_dump())

    state.repository.apply_proposal.side_effect = apply
    assert (
        state.service.apply(state.user_id, uuid4(), 1, expected_hash) == result.proposal.definition
    )
    state.current = {**state.current, "description": "Concurrent edit"}
    with pytest.raises(PlanningServiceError) as rejected:
        state.service.apply(state.user_id, uuid4(), 1, expected_hash)
    assert rejected.value.code == "BRANCHING_CONTEXT_CHANGED"


@pytest.mark.parametrize(
    "problem", ["missing_route", "approved_code", "policy", "invalid_condition"]
)
def test_invalid_or_out_of_scope_branching_operations_are_rejected(problem: str) -> None:
    state, submission, operations = proposal_input()
    if problem == "missing_route":
        operations.pop(-2)
    elif problem == "approved_code":
        operations[1]["node"]["config"]["source"] = "def main(inputs): return inputs"
    elif problem == "policy":
        operations.append({"op": "set_policy", "policy": {"max_external_actions": 9}})
    else:
        operations[0]["node"]["config"]["condition"]["left"]["pointer"] = "/missing"
    with pytest.raises(PlanningCompileError, match="BRANCHING_PROPOSAL_INVALID"):
        compile_branching_candidate(
            json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
            submission.input_payload,
        )


@pytest.mark.parametrize(
    ("defect", "code", "path_suffix"),
    [
        ("output_list", "WORKFLOW_PATCH_SCHEMA_INVALID", "/outputs"),
        ("inline_source", "ACTION_SOURCE_MUST_BE_EMPTY", "/node/config"),
    ],
)
def test_authoring_reports_action_patch_contract_errors(
    defect: str, code: str, path_suffix: str
) -> None:
    state, _, operations = proposal_input()
    state.value = state.value.model_copy(update={"purpose": "workflow_authoring"})
    payload = submit(state).input_payload
    if defect == "output_list":
        operations[-1]["outputs"] = [
            {"name": name, "binding": binding}
            for name, binding in operations[-1]["outputs"].items()
        ]
    else:
        operations[1]["node"]["config"]["source"] = "def run(value): return value.upper()"

    with pytest.raises(PlanningCompileError, match="BRANCHING_PROPOSAL_INVALID") as raised:
        compile_branching_candidate(
            json.dumps(envelope({"operations": operations}, mode="patch")), payload
        )
    assert len(raised.value.issues) == 1
    issue = raised.value.issues[0]
    assert issue.code == code
    assert issue.path.endswith(path_suffix)


@pytest.mark.parametrize(
    ("purpose", "unsaved", "repair"),
    [
        ("branching_workflow", False, False),
        ("workflow_authoring", False, False),
        ("workflow_authoring", True, False),
        ("workflow_authoring", True, True),
    ],
)
def test_worker_returns_graph_proposal_for_review(
    purpose: str, unsaved: bool, repair: bool
) -> None:
    state, submission, operations = proposal_input()
    if repair:
        state.current = empty_definition(uuid4(), "New workflow")
        state.value = state.value.model_copy(
            update={"prompt": "Receive text and return its uppercase form."}
        )
        binding = {"source": "input", "pointer": "/text"}
        operations = [
            {
                "op": "set_input_schema",
                "schema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
            },
            {
                "op": "add_node",
                "node": {
                    "id": "uppercase",
                    "type": "python.function",
                    "type_version": "1.0.0",
                    "label": "Uppercase text",
                    "inputs": {"value": binding},
                    "config": {
                        "input_schema": {"type": "string"},
                        "output_schema": {"type": "string"},
                        "source": "",
                        "approved_source_hash": "",
                    },
                },
            },
            {"op": "set_entry_node", "node_id": "uppercase"},
            {
                "op": "set_outputs",
                "outputs": {
                    "result": {"source": "node", "node_id": "uppercase", "pointer": "/value"}
                },
            },
            {
                "op": "set_layout",
                "ui": {"action_requirements": {"uppercase": "Return the input text in uppercase."}},
            },
        ]
    if purpose == "workflow_authoring":
        context = (
            {"workflow_id": None, "draft_edit_token": None, "unsaved_definition": state.current}
            if unsaved
            else {}
        )
        state.value = state.value.model_copy(update={"purpose": purpose, **context})
        submission = submit(state)
    settings = PlanningWorkerSettings(
        _env_file=None,
        planning_database_url="postgresql://fixture:fixture@localhost/fixture",
        planning_providers=state.service.settings.planning_providers,
        planning_enabled=True,
        openai_api_key=None,
        python_nodes_enabled=True,
        sandbox_image_digest=IMAGE,
    )
    job = SimpleNamespace(
        **vars(submission),
        id=uuid4(),
        workspace_id=state.workspace_id,
        workflow_id=submission.new_workflow_id,
        input_hash=canonical_hash(submission.input_payload),
    )
    jobs = MagicMock(spec=PlanningJobs)
    claim = PlanningClaim(
        cast(PlanningJobRecord, job), uuid4(), uuid4(), 1, submission.input_payload
    )
    jobs.claim.return_value = claim
    jobs.heartbeat.return_value = jobs.mark_dispatched.return_value = jobs.complete.return_value = (
        True
    )
    provider = MagicMock()
    provider.capabilities.native_streaming = True
    response = envelope(
        {"operations": operations},
        mode="patch",
        token=submission.expected_draft_edit_token if purpose == "branching_workflow" else None,
    )
    candidates = [response]
    if repair:
        invalid = [*operations[:2], {"op": "set_entry_node", "node_id": "missing"}, *operations[3:]]
        candidates[:0] = [
            envelope({"operations": invalid}, mode="patch"),
            debugging_clarification(),
        ]
    provider.generate.side_effect = [
        ModelReply(json.dumps(candidate), Usage(10, 10, 20), "synthetic", "exact-synthetic-model")
        for candidate in candidates
    ]

    worker = PlanningWorker(settings, jobs, provider_factory=lambda _: provider)
    if repair:
        assert worker.once()
        jobs.complete.assert_not_called()
        assert jobs.fail.call_args.args[2] == "BRANCHING_PROPOSAL_INVALID"
        checkpoint = jobs.fail.call_args.kwargs["checkpoint"]
        assert checkpoint["repairs"][0]["issues"] == [
            {
                "code": "UNKNOWN_NODE",
                "path": "/",
                "message": "The selected draft node no longer exists.",
            }
        ]
        jobs.claim.return_value = replace(claim, checkpoint=checkpoint)
        assert worker.once()
        jobs.complete.assert_not_called()
        assert jobs.fail.call_args.args[2] == "PLANNING_CLARIFICATION_INVALID"
        assert jobs.fail.call_args.kwargs["checkpoint"] == checkpoint
    assert worker.once()
    assert provider.generate.call_count == len(candidates)
    packet = json.loads(provider.generate.call_args.args[0].messages[0].content)
    if purpose == "workflow_authoring":
        assert "draft_edit_token" not in packet
    provider.stream.assert_not_called()
    assert jobs.complete.call_args.args[2] == "PROPOSAL"
    assert jobs.complete.call_args.args[3]["proposal"]["operations"] == operations
    assert (
        jobs.complete.call_args.args[3]["proposal"]["draft_edit_token"]
        == submission.expected_draft_edit_token
    )
    state.repository.apply_proposal.assert_not_called()


def test_branching_proposal_supports_matching_and_merging_routes() -> None:
    state, submission, operations = proposal_input()
    branch = operations[0]["node"]
    branch["type"] = "logic.match"
    branch["config"] = {
        "selector": {"source": "input", "pointer": "/payload/x"},
        "cases": [{"port": "case_threshold", "value": 10}],
        "merge_node_id": "merged",
    }
    operations[3]["port"] = "case_threshold"
    operations[4]["port"] = "default"
    routes = {"case_threshold": "code", "default": "alternate"}
    operations.extend(
        [
            {
                "op": "add_node",
                "node": {
                    "id": "merged",
                    "type": "logic.merge",
                    "type_version": "1.0.0",
                    "label": "Combine routes",
                    "config": {
                        "branch_node_id": "route",
                        "value_schema": state.current["nodes"][0]["config"]["output_schema"],
                    },
                    "inputs": {
                        f"{route}_value": {
                            "source": "node",
                            "node_id": node_id,
                            "pointer": "/value",
                        }
                        for route, node_id in routes.items()
                    },
                },
            },
            *(
                {
                    "op": "connect_control",
                    "from_node_id": node_id,
                    "to_node_id": "merged",
                    "port": "success",
                }
                for node_id in routes.values()
            ),
        ]
    )
    operations[5]["outputs"] = {
        "result": {"source": "node", "node_id": "merged", "pointer": "/value"}
    }
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
        submission.input_payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["outputs"] == operations[5]["outputs"]


@pytest.mark.parametrize("unsaved", [False, True])
def test_branching_proposal_can_start_from_an_empty_draft(unsaved: bool) -> None:
    state, _, operations = proposal_input()
    state.workflows.get.reset_mock()
    current = state.current
    state.current = empty_definition(state.workflow_id, "Empty draft")
    state.workflows.get.return_value = (
        SimpleNamespace(workspace_id=state.workspace_id),
        SimpleNamespace(definition=state.current, draft_edit_token=state.token),
    )
    first_action = current["nodes"][0]
    first_action["config"].update(source="", approved_source_hash="")
    operations[:0] = [
        {"op": "set_input_schema", "schema": current["input_schema"]},
        {"op": "add_node", "node": first_action},
    ]
    if unsaved:
        state.value = state.value.model_copy(
            update={
                "purpose": "workflow_authoring",
                "workflow_id": None,
                "draft_edit_token": None,
                "unsaved_definition": state.current,
            }
        )
    submission = submit(state)
    if unsaved:
        state.workflows.get.assert_not_called()
        assert submission.target_workflow_id is None
        assert submission.expected_draft_edit_token is None
    result = compile_branching_candidate(
        json.dumps(
            envelope(
                {"operations": operations}, mode="patch", token=submission.expected_draft_edit_token
            )
        ),
        submission.input_payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["input_schema"] == current["input_schema"]
    assert len(result.proposal.definition["nodes"]) == 3


def test_authoring_inserts_one_ai_step_and_preserves_existing_action() -> None:
    state = state_with_function()
    state.service.implementations = installed_kernel(
        python_image_digest=IMAGE, ai_node_model="synthetic-2026-01-01"
    ).installed_implementations()
    state.value = state.value.model_copy(
        update={"purpose": "workflow_authoring", "graph_mode": "insert", "graph_port": "success"}
    )
    existing = state.current["nodes"][0]
    operations: list[dict[str, Any]] = [
        {
            "op": "add_node",
            "node": {
                "id": "summarize",
                "type": "ai.analyze",
                "type_version": "1.0.0",
                "label": "Summarize the result",
                "config": {
                    "instructions": "Summarize the result.",
                    "input_schema": existing["config"]["output_schema"],
                    "output_schema": {"type": "string"},
                },
                "inputs": {
                    "value": {"source": "node", "node_id": "code", "pointer": "/value"},
                },
            },
        },
        {
            "op": "connect_control",
            "from_node_id": "code",
            "to_node_id": "summarize",
            "port": "success",
        },
        {
            "op": "set_outputs",
            "outputs": {"result": {"source": "node", "node_id": "summarize", "pointer": "/value"}},
        },
    ]
    payload = submit(state).input_payload
    packet = json.loads(
        branching_request(payload, model="synthetic", max_output_tokens=1000, timeout_seconds=10)
        .messages[0]
        .content
    )
    assert packet["scope"] == {"mode": "insert", "node_id": "code", "port": "success"}
    assert "PRIVATE_EXISTING_SOURCE" not in json.dumps(packet)
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)), payload
    )
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][0] == existing
    assert result.proposal.definition["policy"]["max_ai_tokens"] == 1024
    assert result.proposal.changes[-1].kind == "set_policy"
    operations.append({"op": "update_node_config", "node_id": "code", "changes": {}, "label": "X"})
    with pytest.raises(PlanningCompileError, match="BRANCHING_PROPOSAL_INVALID"):
        compile_branching_candidate(
            json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
            payload,
        )


def test_authoring_can_add_the_builtin_mapping_without_generated_python() -> None:
    state = state_with_function()
    state.value = state.value.model_copy(
        update={"purpose": "workflow_authoring", "graph_mode": "insert", "graph_port": "success"}
    )
    existing = state.current["nodes"][0]
    operations = [
        {
            "op": "add_node",
            "node": {
                "id": "map",
                "type": "data.map_fields",
                "type_version": "1.0.0",
                "label": "Choose the result field",
                "config": {
                    "input_schema": existing["config"]["output_schema"],
                    "fields": [{"source": "x", "target": "total"}],
                },
                "inputs": {
                    "value": {"source": "node", "node_id": "code", "pointer": "/value"},
                },
            },
        },
        {"op": "connect_control", "from_node_id": "code", "to_node_id": "map", "port": "success"},
        {
            "op": "set_outputs",
            "outputs": {"result": {"source": "node", "node_id": "map", "pointer": "/value"}},
        },
    ]
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
        submit(state).input_payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][1]["type"] == "data.map_fields"


def test_authoring_proposes_parallel_paths_and_preserves_unrelated_policy() -> None:
    state = state_with_function()
    state.current = empty_definition(state.workflow_id, "Empty draft")
    state.workflows.get.return_value = (
        SimpleNamespace(workspace_id=state.workspace_id),
        SimpleNamespace(definition=state.current, draft_edit_token=state.token),
    )
    state.value = state.value.model_copy(
        update={"purpose": "workflow_authoring", "graph_mode": None, "node_id": None}
    )
    document = json.loads(
        (
            Path(__file__).parents[2] / "packages/workflow-schema/fixtures/parallel-join.valid.json"
        ).read_text()
    )
    policy = state.current["policy"] | {"execution_profile": "dag.v1", "max_parallel_steps": 2}
    operations: list[dict[str, Any]] = [
        {"op": "set_policy", "policy": policy},
        {"op": "set_input_schema", "schema": document["input_schema"]},
        *({"op": "add_node", "node": node} for node in document["nodes"]),
        {"op": "set_entry_node", "node_id": document["entry_node_id"]},
        *(
            {
                "op": "connect_control",
                "port": edge["port"],
                "from_node_id": edge["from"],
                "to_node_id": edge["to"],
            }
            for edge in document["edges"]
        ),
        {"op": "set_outputs", "outputs": document["outputs"]},
    ]
    payload = submit(state).input_payload
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
        payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["edges"] == document["edges"]
    assert result.proposal.definition["policy"] == policy
    policy["run_timeout_seconds"] -= 1
    with pytest.raises(PlanningCompileError, match="BRANCHING_PROPOSAL_INVALID"):
        compile_branching_candidate(
            json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
            payload,
        )


def test_authoring_keeps_source_but_requires_review_when_action_requirements_change() -> None:
    state = state_with_function()
    state.value = state.value.model_copy(
        update={"purpose": "workflow_authoring", "graph_mode": "edit"}
    )
    payload = submit(state).input_payload
    operation = {
        "op": "update_node_config",
        "node_id": "code",
        "changes": {},
        "label": "Check data",
    }
    requirements = {
        "op": "set_layout",
        "ui": {"action_requirements": {"code": "Keep positive values."}},
    }
    result = compile_branching_candidate(
        json.dumps(
            envelope({"operations": [operation, requirements]}, mode="patch", token=state.token)
        ),
        payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][0]["label"] == "Check data"
    assert result.proposal.definition["nodes"][0]["config"] == {
        **state.current["nodes"][0]["config"],
        "approved_source_hash": "",
    }
    assert result.proposal.definition["ui"]["positions"] == state.current["ui"]["positions"]
    assert (
        result.proposal.definition["ui"]["action_requirements"]["code"] == "Keep positive values."
    )
    operation["changes"] = {"source": "def main(inputs): return 1"}
    with pytest.raises(PlanningCompileError, match="BRANCHING_PROPOSAL_INVALID"):
        compile_branching_candidate(
            json.dumps(envelope({"operations": [operation]}, mode="patch", token=state.token)),
            payload,
        )


def test_authoring_adds_merge_after_an_existing_route() -> None:
    state, submission, operations = proposal_input()
    initial = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
        submission.input_payload,
    )
    assert initial.proposal is not None
    state.current = initial.proposal.definition
    state.workflows.get.return_value = (
        SimpleNamespace(workspace_id=state.workspace_id),
        SimpleNamespace(definition=state.current, draft_edit_token=state.token),
    )
    state.value = state.value.model_copy(
        update={
            "purpose": "workflow_authoring",
            "graph_mode": "insert",
            "graph_port": "success",
            "node_id": "code",
        }
    )
    merge_operations = [
        {
            "op": "add_node",
            "node": {
                "id": "merged",
                "type": "logic.merge",
                "type_version": "1.0.0",
                "label": "Join the routes",
                "inputs": {
                    "true_value": {"source": "node", "node_id": "code", "pointer": "/value"},
                    "false_value": {"source": "node", "node_id": "alternate", "pointer": "/value"},
                },
                "config": {
                    "branch_node_id": "route",
                    "value_schema": state.current["nodes"][0]["config"]["output_schema"],
                },
            },
        },
        {
            "op": "update_node_config",
            "node_id": "route",
            "changes": {"merge_node_id": "merged"},
        },
        *(
            {
                "op": "connect_control",
                "from_node_id": node,
                "port": "success",
                "to_node_id": "merged",
            }
            for node in ("code", "alternate")
        ),
        {
            "op": "set_outputs",
            "outputs": {"result": {"source": "node", "node_id": "merged", "pointer": "/value"}},
        },
    ]
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": merge_operations}, mode="patch", token=state.token)),
        submit(state).input_payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][-1]["type"] == "logic.merge"
    assert result.proposal.definition["outputs"]["result"]["node_id"] == "merged"


def test_authoring_proposes_new_connector_without_broker_grant() -> None:
    state = state_with_function()
    state.service.implementations = installed_kernel(
        python_image_digest=IMAGE, connector_broker_digest="1" * 64
    ).installed_implementations()
    state.current = empty_definition(state.workflow_id, "Empty draft")
    state.workflows.get.return_value = (
        SimpleNamespace(workspace_id=state.workspace_id),
        SimpleNamespace(definition=state.current, draft_edit_token=state.token),
    )
    state.value = state.value.model_copy(update={"purpose": "workflow_authoring", "node_id": None})
    payload = submit(state).input_payload
    target = connector_definition()
    target["nodes"][0]["config"] = {"operation_id": "http.get_json"}
    operations = [
        {"op": "set_input_schema", "schema": target["input_schema"]},
        {"op": "add_node", "node": target["nodes"][0]},
        {"op": "set_entry_node", "node_id": target["entry_node_id"]},
        {"op": "set_outputs", "outputs": target["outputs"]},
    ]
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)), payload
    )
    assert result.proposal is not None
    assert result.proposal.definition["connection_bindings"] == {}
    assert (
        result.proposal.definition["nodes"][0]["config"]["connection_alias"] == "connection_request"
    )
    operations.append(
        {
            "op": "set_connection_binding",
            "alias": "service",
            "connection_id": str(uuid4()),
        }
    )
    with pytest.raises(PlanningCompileError, match="BRANCHING_PROPOSAL_INVALID"):
        compile_branching_candidate(
            json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
            payload,
        )


@pytest.mark.parametrize("unsaved", [False, True])
def test_authoring_clarification_keeps_scope_and_rejects_stale_saved_draft(unsaved: bool) -> None:
    state = state_with_function()
    context = (
        {"workflow_id": None, "draft_edit_token": None, "unsaved_definition": state.current}
        if unsaved
        else {}
    )
    state.value = state.value.model_copy(
        update={"purpose": "workflow_authoring", "graph_mode": "edit", **context}
    )
    submission = submit(state)
    payload = submission.input_payload
    candidate = envelope(None)
    candidate.update(
        kind="clarification",
        proposed_change=None,
        questions=[
            {
                "id": "workflow_output",
                "label": WORKFLOW_QUESTIONS["workflow_output"],
                "choices": [],
                "required": True,
            }
        ],
    )
    result = compile_branching_candidate(json.dumps(candidate), payload)
    assert result.kind == "clarification"
    parent = SimpleNamespace(
        **vars(submission),
        id=uuid4(),
        state="SUCCEEDED",
        result_kind="CLARIFICATION",
        result=result.model_dump(),
        workspace_id=state.workspace_id,
        input_hash=canonical_hash(payload),
    )
    state.repository.get.return_value = parent
    state.repository.input_payload.return_value = payload
    request = ClarificationRequest.model_validate(
        {"answers": [{"question_id": "workflow_output", "value": "Return the original text"}]}
    )
    job_id = uuid4()
    state.service.clarify(state.user_id, job_id, request, "clarification-key")
    followup_submission = state.repository.accept.call_args.args[4]
    followup = followup_submission.input_payload
    assert followup["context"]["scope"] == payload["context"]["scope"]
    assert followup["clarifications"][0]["answers"] == {
        "workflow_output": "Return the original text"
    }
    if unsaved:
        state.workflows.get.assert_not_called()
        assert followup_submission.target_workflow_id is None
        return
    _, draft = state.workflows.get.return_value
    draft.draft_edit_token = "new-token"
    with pytest.raises(PlanningServiceError) as rejected:
        state.service.clarify(state.user_id, job_id, request, "new-key")
    assert rejected.value.code == "PLANNING_DRAFT_CONFLICT"


def debugging_clarification() -> dict[str, Any]:
    return {
        **envelope(None),
        "kind": "clarification",
        "summary": "Please share the validator's error details.",
        "proposed_change": None,
        "questions": [
            {
                "id": "workflow_input",
                "label": "What is the current draft_edit_token?",
                "choices": ["Provide the validator output"],
                "required": True,
            }
        ],
    }


@pytest.mark.parametrize("debugging_summary", [False, True])
def test_authoring_rejects_debugging_requests_even_with_valid_ids(debugging_summary: bool) -> None:
    state = state_with_function()
    state.value = state.value.model_copy(update={"purpose": "workflow_authoring", "node_id": None})
    payload = submit(state).input_payload
    result = debugging_clarification()
    result["summary"] = (
        "I need the current draft edit token." if debugging_summary else "One detail is needed."
    )
    result["questions"][0].update(
        label=WORKFLOW_QUESTIONS["workflow_input"]
        if debugging_summary
        else "Could you tell me what the checker said?",
        choices=[],
    )

    with pytest.raises(PlanningCompileError, match="PLANNING_CLARIFICATION_INVALID"):
        compile_branching_candidate(json.dumps(result), payload)


def test_authoring_debugging_questions_from_a_retained_job_are_hidden() -> None:
    now = datetime.now(UTC)
    result = debugging_clarification()
    result.pop("proposed_change")
    result["proposal"] = None
    record = cast(
        PlanningJobRecord,
        SimpleNamespace(
            id=uuid4(),
            workflow_id=uuid4(),
            target_workflow_id=None,
            workspace_id=uuid4(),
            parent_job_id=None,
            provider="fixture",
            model="fixture",
            policy_version="1",
            prompt_version=LEGACY_AUTHORING_VERSION,
            state="SUCCEEDED",
            state_version=2,
            result_kind="CLARIFICATION",
            result_hash="retained",
            preview_source=None,
            result=result,
            error_code=None,
            applied_workflow_id=None,
            applied_draft_edit_token=None,
            created_at=now,
            started_at=now,
            finished_at=now,
            retain_until=now,
            attempts=1,
            max_attempts=3,
            charged_tokens=10,
            reserved_tokens=0,
            charged_cost_microusd=None,
            reserved_cost_microusd=None,
            cost_mode="TOKEN_ONLY",
            usage_anomaly=False,
        ),
    )
    view = job_view(record)
    assert view.result is None
    assert view.error_code == "PLANNING_CLARIFICATION_INVALID"
    assert "draft_edit_token?" not in view.model_dump_json()
