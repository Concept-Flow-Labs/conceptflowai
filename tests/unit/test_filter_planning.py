"""Offline filter proposals preserve request provenance and reviewed authority."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from conceptflowai.config import PlanningWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning import service as service_module
from conceptflowai.planning.domain import (
    PROMPT_VERSION,
    PlanningCompileError,
    PlanningContext,
    PlanningResultView,
    captured_request_texts,
    compile_candidate,
    model_output_schema,
    result_hash,
)
from conceptflowai.planning.prompts import INSTRUCTIONS, catalog_snapshot, prompt_hash
from conceptflowai.planning.provider_types import ModelReply, Usage
from conceptflowai.planning.repository import PlanningClaim, PlanningJobRecord, PlanningJobs
from conceptflowai.planning.service import PlanningServiceError
from conceptflowai.planning.worker import PlanningWorker
from conceptflowai.workflows.documents import admit_draft, canonical_hash, has_table_filter
from tests.unit.test_planning_xlsx_service import harness, request, submit

JsonObject = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
FIXTURES: JsonObject = json.loads(
    (ROOT / "tests/fixtures/planning_filter_cases.v1.json").read_text()
)
CASES: list[JsonObject] = FIXTURES["cases"]


def unfiltered() -> JsonObject:
    graph: JsonObject = json.loads(
        (ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json").read_text()
    )
    return graph


def envelope(candidate: Any, *, mode: str = "create", token: str | None = None) -> JsonObject:
    return {
        "response_schema_version": "1.0",
        "kind": "proposal",
        "summary": "Select the requested rows, calculate exact revenue and return a private PDF.",
        "questions": [],
        "blockers": [],
        "assumptions": ["Manual review before application; malformed numeric cells fail."],
        "capabilities_needed": ["model.permission.is.not.authority"],
        "proposed_change": {
            "mode": mode,
            "payload_json": json.dumps(candidate),
            "draft_edit_token": token,
        },
    }


def compile_case(case: JsonObject) -> tuple[PlanningResultView, PlanningContext]:
    identifier = uuid4()
    token = str(uuid4()) if case["mode"] == "patch" else None
    before = admit_draft(unfiltered(), identifier) if token else None
    context = PlanningContext(identifier, before, token, columns=("region", "product", "revenue"))
    result = compile_candidate(
        json.dumps(envelope(case["candidate"], mode=case["mode"], token=token)),
        context,
        installed_kernel().installed_implementations(),
        request_texts=tuple(case["request_texts"]),
    )
    return result, context


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_versioned_filter_planning_offline_corpus(case: JsonObject) -> None:
    assert FIXTURES["prompt_version"] == PROMPT_VERSION == "report-planner-v6"
    if not case["accepted"]:
        with pytest.raises(PlanningCompileError) as caught:
            compile_case(case)
        assert caught.value.code == "PLANNING_PROPOSAL_INVALID"
        assert any(issue.code == case["issue"] for issue in caught.value.issues)
        assert "private_unknown" not in str(caught.value.issues)
        return
    original = copy.deepcopy(case)
    result, context = compile_case(case)
    assert result.kind == "proposal" and result.proposal is not None
    assert has_table_filter(result.proposal.definition)
    assert result.capabilities_needed == ["artifact.read", "artifact.write"]
    assert any(change.kind == "add_step" for change in result.proposal.changes)
    assert result.proposal.draft_edit_token == context.draft_edit_token
    assert case == original
    if context.definition is not None:
        assert result.proposal.definition["ui"] == context.definition["ui"]
        old_ids = {node["id"] for node in context.definition["nodes"]}
        assert old_ids < {node["id"] for node in result.proposal.definition["nodes"]}
        assert not has_table_filter(context.definition)


def test_selected_xlsx_filter_keeps_the_exact_captured_sheet_and_header() -> None:
    case = copy.deepcopy(CASES[0])
    graph = case["candidate"]
    graph["nodes"][0]["type"] = "file.read_xlsx"
    graph["nodes"][0]["config"].update(sheet_name="Selected sales", header_row=3)
    context = PlanningContext(
        uuid4(),
        columns=("region", "product", "revenue"),
        source_format="xlsx",
        sheet_name="Selected sales",
        header_row=3,
    )
    result = compile_candidate(
        json.dumps(envelope(graph)),
        context,
        installed_kernel().installed_implementations(),
        request_texts=tuple(case["request_texts"]),
    )
    assert result.proposal is not None
    assert result.proposal.definition["nodes"][0]["config"]["header_row"] == 3
    graph["nodes"][0]["config"]["sheet_name"] = "Another sheet"
    with pytest.raises(PlanningCompileError) as caught:
        compile_candidate(
            json.dumps(envelope(graph)),
            context,
            installed_kernel().installed_implementations(),
            request_texts=tuple(case["request_texts"]),
        )
    assert any(issue.code == "PLANNING_SOURCE_MISMATCH" for issue in caught.value.issues)


def test_captured_request_texts_exclude_model_questions_and_do_not_join_answers() -> None:
    payload = {
        "prompt": "Choose the requested region and revenue >= 0.",
        "clarifications": [
            {"questions": [{"label": "North?"}], "answers": {"first": "Nor", "second": "th"}}
        ],
    }
    texts = captured_request_texts(payload)
    assert texts == (payload["prompt"], "Nor", "th")
    with pytest.raises(PlanningCompileError) as caught:
        compile_candidate(
            json.dumps(envelope(CASES[0]["candidate"])),
            PlanningContext(uuid4(), columns=("region", "product", "revenue")),
            installed_kernel().installed_implementations(),
            request_texts=texts,
        )
    assert any(issue.code == "PLANNING_FILTER_LITERAL_UNCONFIRMED" for issue in caught.value.issues)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"prompt": 1},
        {"prompt": "request", "clarifications": [None]},
        {"prompt": "request", "clarifications": [{"answers": {"value": 1}}]},
        {"prompt": "x" * 32_769},
    ],
)
def test_request_provenance_is_bounded_and_structured(payload: JsonObject) -> None:
    with pytest.raises(PlanningCompileError, match="PLANNING_OUTPUT_INVALID"):
        captured_request_texts(payload)


def test_existing_filtered_context_is_rejected_even_with_explicit_request_text() -> None:
    context = PlanningContext(uuid4(), CASES[0]["candidate"], str(uuid4()))
    with pytest.raises(PlanningCompileError, match="PLANNING_FILTER_CONTEXT_UNSUPPORTED"):
        compile_candidate(
            "not parsed after context rejection",
            context,
            installed_kernel().installed_implementations(),
            request_texts=("North 0",),
        )


def test_planner_instructions_preserve_the_manual_review_and_narrow_consent_boundary() -> None:
    normalized = " ".join(INSTRUCTIONS.split())
    for phrase in (
        "table.filter@1.0.0",
        "1-20 leaves",
        "exact base-ten string constants",
        "before any matching",
        "aggregation fails TABLE_EMPTY",
        "verbatim in one user-request or approved-answer segment",
        "does not prove natural-language intent",
        "manual filter editor",
        "already containing a filter cannot be sent",
    ):
        assert phrase in normalized


def application_state(*, patch: bool, clarify: bool = False) -> Any:
    state: Any = harness()
    state.service.implementations = installed_kernel().installed_implementations()
    state.workflow_id, state.job_id = uuid4(), uuid4()
    state.token = str(uuid4()) if patch else None
    state.current = admit_draft(unfiltered(), state.workflow_id) if patch else None
    case = next(
        case
        for case in CASES
        if case["id"] == ("patch-add-filter" if patch else "csv-explicit-text-and-decimal")
    )
    state.payload = {
        "prompt": "Keep the requested region with revenue >= 0."
        if clarify
        else case["request_texts"][0],
        "context": {
            "workflow_id": str(state.workflow_id),
            "definition": copy.deepcopy(state.current),
            "draft_edit_token": state.token,
            "columns": ["region", "product", "revenue"],
            "source_format": "csv",
            "sheet_name": None,
            "header_row": 1,
        },
        "catalog": catalog_snapshot(state.service.implementations),
        "clarifications": [{"questions": [], "answers": {"region": "North"}}] if clarify else [],
    }
    context = PlanningContext(
        state.workflow_id, state.current, state.token, columns=("region", "product", "revenue")
    )
    state.result = compile_candidate(
        json.dumps(envelope(case["candidate"], mode=case["mode"], token=state.token)),
        context,
        state.service.implementations,
        request_texts=captured_request_texts(state.payload),
    )
    state.stored = state.result.model_dump()
    state.expected_hash = result_hash(state.result)
    state.job = SimpleNamespace(
        workflow_id=state.workflow_id,
        prompt_version=PROMPT_VERSION,
        prompt_hash=prompt_hash(),
        schema_hash=canonical_hash(model_output_schema()),
        catalog_hash=state.payload["catalog"]["registry_hash"],
        context_hash=canonical_hash(state.payload["context"]),
        input_hash=canonical_hash(state.payload),
        expected_draft_edit_token=state.token,
    )
    state.repository.get.return_value = state.job
    state.repository.input_payload.return_value = state.payload
    state.writes = []

    def apply(_user: Any, _job: Any, _version: Any, _hash: Any, prepare: Any) -> JsonObject:
        admitted = cast(JsonObject, prepare(state.workflow_id, state.current, state.stored))
        state.writes.append(admitted)
        return admitted

    state.repository.apply_proposal.side_effect = apply
    return state


@pytest.mark.parametrize("patch", [False, True])
@pytest.mark.parametrize("clarify", [False, True])
def test_reviewed_filter_target_applies_from_original_request_or_approved_answer(
    patch: bool, clarify: bool
) -> None:
    state = application_state(patch=patch, clarify=clarify)
    before = copy.deepcopy(state.current)
    admitted = state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert has_table_filter(admitted)
    assert len(state.writes) == 1
    assert state.current == before
    state.repository.get.assert_called_once_with(state.user_id, state.job_id)
    state.repository.input_payload.assert_called_once_with(state.user_id, state.job_id)


@pytest.mark.parametrize(
    "field",
    [
        "prompt_version",
        "prompt_hash",
        "schema_hash",
        "catalog_hash",
        "context_hash",
        "input_hash",
        "workflow_id",
        "expected_draft_edit_token",
    ],
)
def test_filter_application_rejects_stale_or_missing_job_provenance(field: str) -> None:
    state = application_state(patch=True)
    setattr(state.job, field, uuid4() if field == "workflow_id" else "stale")
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert caught.value.code == "PLANNING_FILTER_CONTEXT_UNSUPPORTED"
    assert state.writes == []


def test_filter_application_rejects_tampered_input_even_when_context_is_unchanged() -> None:
    state = application_state(patch=False)
    state.payload["prompt"] = "PRIVATE_TAMPERED_REQUEST"
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert caught.value.code == "PLANNING_FILTER_CONTEXT_UNSUPPORTED"
    assert "PRIVATE_TAMPERED_REQUEST" not in str(caught.value)
    assert state.writes == []


def test_filter_application_recompiles_literal_provenance_after_valid_input_hash() -> None:
    state = application_state(patch=False)
    state.payload["prompt"] = "Calculate all rows without a region selection."
    state.job.input_hash = canonical_hash(state.payload)
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert caught.value.code == "PLANNING_FILTER_CONTEXT_UNSUPPORTED"
    assert state.writes == []


def test_filter_application_rejects_changed_captured_context() -> None:
    state = application_state(patch=True)
    state.payload["context"]["columns"].append("PRIVATE_TAMPERED_COLUMN")
    state.job.input_hash = canonical_hash(state.payload)
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert caught.value.code == "PLANNING_FILTER_CONTEXT_UNSUPPORTED"
    assert "PRIVATE_TAMPERED_COLUMN" not in str(caught.value)
    assert state.writes == []


def test_filter_application_rejects_changed_reviewed_candidate() -> None:
    state = application_state(patch=False)
    state.stored["proposal"]["definition"]["nodes"][1]["config"]["predicates"][0]["operator"] = "ne"
    state.expected_hash = result_hash(PlanningResultView.model_validate(state.stored))
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert caught.value.code == "PLANNING_FILTER_CONTEXT_UNSUPPORTED"
    assert state.writes == []


def test_worker_compiles_new_filter_from_captured_request_without_existing_filter_context() -> None:
    state = harness()
    state.service.implementations = installed_kernel().installed_implementations()
    submission = submit(
        state,
        request(
            state,
            prompt=CASES[0]["request_texts"][0],
            artifact_id=None,
            sheet_name=None,
            header_row=1,
        ),
    )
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
        json.dumps(envelope(CASES[0]["candidate"])), Usage(1, 1, 2), submission.model
    )
    settings = SimpleNamespace(
        **vars(state.service.settings), planning_lease_seconds=90, planning_heartbeat_seconds=5
    )
    worker = PlanningWorker(
        cast(PlanningWorkerSettings, settings),
        jobs,
        provider_factory=MagicMock(return_value=provider),
    )
    assert worker.once()
    jobs.fail.assert_not_called()
    jobs.complete.assert_called_once()
    assert jobs.complete.call_args.args[2] == "PROPOSAL"
    assert has_table_filter(jobs.complete.call_args.args[3]["proposal"]["definition"])
    assert claim.input_payload["context"]["definition"] is None


def test_unfiltered_claim_cannot_hide_filter_adding_patch_operations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = application_state(patch=True)
    state.stored["proposal"]["definition"] = copy.deepcopy(state.current)
    state.expected_hash = result_hash(PlanningResultView.model_validate(state.stored))
    state.repository.get.return_value = None
    execute = MagicMock(side_effect=AssertionError("No inconsistent patch may be applied"))
    monkeypatch.setattr(service_module, "apply_operations", execute)
    with pytest.raises(PlanningServiceError) as caught:
        state.service.apply(state.user_id, state.job_id, 1, state.expected_hash)
    assert caught.value.code == "PLANNING_RESULT_CONFLICT"
    execute.assert_not_called()
    state.repository.get.assert_not_called()
    assert state.writes == []
