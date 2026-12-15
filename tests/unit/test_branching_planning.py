"""Branch generation uses the normal draft admission and planning trust boundaries."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from conceptflowai.config import PlanningWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.branching import (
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
    ("purpose", "unsaved"),
    [("branching_workflow", False), ("workflow_authoring", False), ("workflow_authoring", True)],
)
def test_worker_returns_graph_proposal_for_review(purpose: str, unsaved: bool) -> None:
    state, submission, operations = proposal_input()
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
    jobs.claim.return_value = PlanningClaim(
        cast(PlanningJobRecord, job), uuid4(), uuid4(), 1, submission.input_payload
    )
    jobs.heartbeat.return_value = jobs.mark_dispatched.return_value = jobs.complete.return_value = (
        True
    )
    provider = MagicMock()
    provider.capabilities.native_streaming = True
    response = envelope(
        {"operations": operations}, mode="patch", token=submission.expected_draft_edit_token
    )
    provider.generate.return_value = ModelReply(
        json.dumps(response), Usage(10, 10, 20), "synthetic", "exact-synthetic-model"
    )

    assert PlanningWorker(settings, jobs, provider_factory=lambda _: provider).once()
    provider.generate.assert_called_once()
    provider.stream.assert_not_called()
    assert jobs.complete.call_args.args[2] == "PROPOSAL"
    assert jobs.complete.call_args.args[3]["proposal"]["operations"] == operations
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
            {"id": "label", "label": "What should the label be?", "choices": [], "required": True}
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
        {"answers": [{"question_id": "label", "value": "Read the input"}]}
    )
    job_id = uuid4()
    state.service.clarify(state.user_id, job_id, request, "clarification-key")
    followup_submission = state.repository.accept.call_args.args[4]
    followup = followup_submission.input_payload
    assert followup["context"]["scope"] == payload["context"]["scope"]
    assert followup["clarifications"][0]["answers"] == {"label": "Read the input"}
    if unsaved:
        state.workflows.get.assert_not_called()
        assert followup_submission.target_workflow_id is None
        return
    _, draft = state.workflows.get.return_value
    draft.draft_edit_token = "new-token"
    with pytest.raises(PlanningServiceError) as rejected:
        state.service.clarify(state.user_id, job_id, request, "new-key")
    assert rejected.value.code == "PLANNING_DRAFT_CONFLICT"
