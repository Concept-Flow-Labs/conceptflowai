"""Branch generation uses the normal draft admission and planning trust boundaries."""

import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from conceptflowai.config import PlanningWorkerSettings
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
from conceptflowai.planning.service import PlanningServiceError
from conceptflowai.planning.worker import PlanningWorker
from conceptflowai.workflows.documents import canonical_hash, empty_definition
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


def test_worker_returns_branching_proposal_for_review() -> None:
    state, submission, operations = proposal_input()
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
        workflow_id=state.workflow_id,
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
    response = envelope({"operations": operations}, mode="patch", token=state.token)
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


def test_branching_proposal_can_start_from_an_empty_draft() -> None:
    state, _, operations = proposal_input()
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
    result = compile_branching_candidate(
        json.dumps(envelope({"operations": operations}, mode="patch", token=state.token)),
        submit(state).input_payload,
    )
    assert result.proposal is not None
    assert result.proposal.definition["input_schema"] == current["input_schema"]
    assert len(result.proposal.definition["nodes"]) == 3
