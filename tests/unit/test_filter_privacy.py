"""Filter constants cannot cross portable export or model-processing boundaries."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from conceptflowai.config import PlanningWorkerSettings
from conceptflowai.planning import service as service_module
from conceptflowai.planning import worker as worker_module
from conceptflowai.planning.domain import PlanningResultView, result_hash
from conceptflowai.planning.provider_types import ModelReply, Usage
from conceptflowai.planning.repository import PlanningClaim, PlanningJobRecord, PlanningJobs
from conceptflowai.planning.service import (
    ClarificationRequest,
    PlanningServiceError,
)
from conceptflowai.planning.worker import PlanningWorker
from conceptflowai.workflows import documents
from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    admit_draft,
    export_package,
    has_table_filter,
)
from tests.unit.test_planning_domain import definition
from tests.unit.test_planning_xlsx_service import draft, harness, request, submit

PRIVATE_CONSTANT = "PRIVATE_FILTER_CONSTANT_734c"


def filtered(source: dict[str, Any] | None = None, *, version: str = "1.0.0") -> dict[str, Any]:
    graph = copy.deepcopy(source if source is not None else definition())
    graph["nodes"].append(
        {
            "id": "private_filter",
            "type": "table.filter",
            "type_version": version,
            "label": "Filter records",
            "config": {
                "mode": "all",
                "predicates": [
                    {
                        "column": "region",
                        "type": "text",
                        "operator": "eq",
                        "value": PRIVATE_CONSTANT,
                    }
                ],
            },
            "inputs": {},
        }
    )
    return graph


def assert_private_error(error: PlanningServiceError | WorkflowDocumentError, code: str) -> None:
    assert error.code == code
    assert PRIVATE_CONSTANT not in str(error)
    assert PRIVATE_CONSTANT not in error.message
    assert PRIVATE_CONSTANT not in repr(error)


@pytest.mark.parametrize("version", ["1.0.0", "unknown"])
def test_export_fails_before_admission_or_copying_filter_config(
    version: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = filtered(version=version)
    original = copy.deepcopy(graph)
    admission = MagicMock(side_effect=AssertionError("Export must reject first"))
    monkeypatch.setattr(documents, "admit_draft", admission)
    with pytest.raises(WorkflowDocumentError) as caught:
        export_package(graph)
    assert_private_error(caught.value, "EXPORT_FILTER_UNSUPPORTED")
    admission.assert_not_called()
    assert graph == original


def test_unfiltered_export_is_unchanged_and_filter_like_data_is_not_a_node() -> None:
    graph = admit_draft(definition(), uuid4())
    original = copy.deepcopy(graph)
    package = export_package(graph)
    assert package["compatibility"]["activation_allowed"] is False
    assert graph == original
    assert not has_table_filter(
        {"nodes": [{"type": "table.aggregate", "config": {"type": "table.filter"}}]}
    )


@pytest.mark.parametrize("value", [None, [], {}, {"nodes": None}, {"nodes": {}}, {"nodes": [None]}])
def test_filter_recognition_ignores_malformed_non_graph_values(value: Any) -> None:
    assert not has_table_filter(value)


@pytest.mark.parametrize("version", ["1.0.0", "unknown"])
def test_saved_filter_context_is_rejected_before_file_metadata_capture_or_submission(
    version: str,
) -> None:
    state = harness()
    workflow_id, token, graph = draft(state, xlsx=False)
    state.workflows.get.return_value[1].definition = filtered(graph, version=version)
    with pytest.raises(PlanningServiceError) as caught:
        state.service.accept(
            state.user_id,
            state.workspace_id,
            request(state, workflow_id=workflow_id, draft_edit_token=token),
            "filter-capture",
        )
    assert_private_error(caught.value, "PLANNING_FILTER_CONTEXT_UNSUPPORTED")
    assert caught.value.status == 409
    state.artifacts.get.assert_not_called()
    state.repository.accept.assert_not_called()


def test_submission_boundary_rejects_filter_context_before_model_wire_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = harness()
    provider = state.service.settings.provider_policies()[0]
    build = MagicMock(side_effect=AssertionError("No private model request may be built"))
    monkeypatch.setattr(service_module, "request_for", build)
    with pytest.raises(PlanningServiceError) as caught:
        state.service._submit(
            state.user_id,
            state.workspace_id,
            "filter-direct-submit",
            {},
            provider,
            provider.models[0],
            {"context": {"definition": filtered()}},
            None,
        )
    assert_private_error(caught.value, "PLANNING_FILTER_CONTEXT_UNSUPPORTED")
    build.assert_not_called()
    state.repository.accept.assert_not_called()


def test_filtered_clarification_cannot_capture_a_followup_request() -> None:
    state = harness()
    parent = SimpleNamespace(
        id=uuid4(),
        workspace_id=state.workspace_id,
        state="SUCCEEDED",
        result_kind="CLARIFICATION",
        result={"questions": [{"id": "group", "required": True, "choices": []}]},
    )
    state.repository.get.return_value = parent
    payload = {"context": {"definition": filtered()}}
    state.repository.input_payload.return_value = payload
    original = copy.deepcopy(payload)
    with pytest.raises(PlanningServiceError) as caught:
        state.service.clarify(
            state.user_id,
            parent.id,
            ClarificationRequest.model_validate(
                {"answers": [{"question_id": "group", "value": "By region"}]}
            ),
            "filter-followup",
        )
    assert_private_error(caught.value, "PLANNING_FILTER_CONTEXT_UNSUPPORTED")
    state.repository.accept.assert_not_called()
    assert payload == original


def test_submission_replay_does_not_recapture_a_current_filtered_draft() -> None:
    state = harness()
    replay = cast(PlanningJobRecord, SimpleNamespace(id=uuid4()))
    state.repository.replay.return_value = replay
    assert (
        state.service.accept(state.user_id, state.workspace_id, request(state), "replay") is replay
    )
    state.repository.accept.assert_not_called()
    state.workflows.get.assert_not_called()
    state.artifacts.get.assert_not_called()


@pytest.mark.parametrize(
    "checkpoint", [None, {"repairs": [{"candidate": PRIVATE_CONSTANT, "issues": []}]}]
)
def test_queued_filter_context_cannot_reach_policy_request_or_provider_dispatch(
    checkpoint: dict[str, Any] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = MagicMock(spec=PlanningJobs)
    claim = PlanningClaim(
        job=cast(PlanningJobRecord, SimpleNamespace(id=uuid4())),
        attempt_id=uuid4(),
        lease_token=uuid4(),
        lease_epoch=1,
        input_payload={"context": {"definition": filtered()}},
        checkpoint=checkpoint,
    )
    jobs.claim.return_value = claim
    factory = MagicMock(side_effect=AssertionError("No provider may be constructed"))
    worker = PlanningWorker(
        cast(PlanningWorkerSettings, SimpleNamespace(planning_lease_seconds=90)),
        jobs,
        provider_factory=factory,
    )
    policy = MagicMock(side_effect=AssertionError("Filter privacy must be checked first"))
    worker._policy = policy  # type: ignore[method-assign]
    build = MagicMock(side_effect=AssertionError("No model request may be built"))
    monkeypatch.setattr(worker_module, "request_for", build)
    assert worker.once()
    jobs.fail.assert_called_once_with(
        claim.job.id, claim.lease_token, "PLANNING_FILTER_CONTEXT_UNSUPPORTED"
    )
    assert PRIVATE_CONSTANT not in repr(jobs.fail.call_args)
    policy.assert_not_called()
    build.assert_not_called()
    factory.assert_not_called()
    jobs.mark_dispatched.assert_not_called()
    jobs.heartbeat.assert_not_called()


def test_unfiltered_worker_still_dispatches_and_completes_with_an_injected_provider() -> None:
    state = harness()
    submission = submit(state, request(state, artifact_id=None, sheet_name=None, header_row=1))
    job = SimpleNamespace(
        **vars(submission),
        id=uuid4(),
        workspace_id=state.workspace_id,
        workflow_id=submission.new_workflow_id,
    )
    claim = PlanningClaim(
        job=cast(PlanningJobRecord, job),
        attempt_id=uuid4(),
        lease_token=uuid4(),
        lease_epoch=1,
        input_payload=submission.input_payload,
    )
    jobs = MagicMock(spec=PlanningJobs)
    jobs.claim.return_value = claim
    jobs.mark_dispatched.return_value = jobs.heartbeat.return_value = True
    provider = MagicMock()
    provider.generate.return_value = ModelReply(
        json.dumps(
            {
                "response_schema_version": "1.0",
                "kind": "unsupported",
                "summary": "The requested connector is unavailable.",
                "questions": [],
                "blockers": ["Choose an installed report task."],
                "proposed_change": None,
                "capabilities_needed": [],
                "assumptions": [],
            }
        ),
        Usage(1, 1, 2),
        submission.model,
    )
    factory = MagicMock(return_value=provider)
    settings = SimpleNamespace(
        **vars(state.service.settings), planning_lease_seconds=90, planning_heartbeat_seconds=5
    )
    worker = PlanningWorker(cast(PlanningWorkerSettings, settings), jobs, provider_factory=factory)
    worker.implementations = dict(state.service.implementations)
    assert worker.once()
    factory.assert_called_once()
    provider.generate.assert_called_once()
    jobs.mark_dispatched.assert_called_once_with(job.id, claim.lease_token)
    jobs.complete.assert_called_once()
    assert jobs.complete.call_args.args[2] == "UNSUPPORTED"
    jobs.fail.assert_not_called()


@pytest.mark.parametrize("filtered_current", [True, False])
def test_proposal_application_rechecks_current_and_proposed_filter_definitions(
    filtered_current: bool,
) -> None:
    state = harness()
    workflow_id = uuid4()
    graph = admit_draft(definition(), workflow_id)
    proposed = graph if filtered_current else filtered(graph)
    current = filtered(graph) if filtered_current else graph
    stored = {
        "response_schema_version": "1.0",
        "kind": "proposal",
        "summary": "A synthetic proposal.",
        "questions": [],
        "blockers": [],
        "assumptions": [],
        "capabilities_needed": [],
        "proposal": {
            "mode": "patch",
            "definition": proposed,
            "operations": [],
            "definition_hash": "0" * 64,
            "changes": [],
            "draft_edit_token": str(uuid4()),
        },
    }
    expected_hash = result_hash(PlanningResultView.model_validate(stored))

    def apply(
        _user_id: UUID, _job_id: UUID, _version: int, _hash: str, prepare: Any
    ) -> dict[str, Any]:
        return cast(dict[str, Any], prepare(workflow_id, current, stored))

    state.repository.apply_proposal.side_effect = apply
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, uuid4(), 1, expected_hash)
    assert_private_error(caught.value, "PLANNING_FILTER_CONTEXT_UNSUPPORTED")
