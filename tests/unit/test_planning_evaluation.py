"""The evaluator catches semantically wrong yet contract-valid model replies."""

import copy
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.planning.evaluation import case_context, evaluate_case
from tests.unit.test_planning_domain import definition, response

ROOT = Path(__file__).parents[2]
CASES: list[dict[str, Any]] = json.loads(
    (ROOT / "tests/fixtures/planning_cases.v1.json").read_text()
)["cases"]


def test_correct_report_passes_deterministic_checks_without_claiming_live_evidence() -> None:
    verdict = evaluate_case(CASES[0], json.dumps(response(definition())), ROOT)
    assert verdict.passed and verdict.actual_kind == "proposal"


def test_valid_graph_with_wrong_calculation_fails_independent_intent_check() -> None:
    graph = definition()
    graph["nodes"][1]["config"]["metrics"][0]["operation"] = "max"
    verdict = evaluate_case(CASES[0], json.dumps(response(graph)), ROOT)
    assert verdict.output_valid and not verdict.passed
    assert "WRONG_CALCULATION" in verdict.failures


@pytest.mark.parametrize("case_id", ["supported_report-05", "supported_report-06"])
def test_requested_average_uses_actual_installed_operation_name(case_id: str) -> None:
    case = next(item for item in CASES if item["id"] == case_id)
    graph = definition()
    expected = case["expected"]
    graph["nodes"][0]["config"]["required_columns"] = list(
        dict.fromkeys(
            [*expected["group_by"], *(metric["column"] for metric in expected["metrics"])]
        )
    )
    graph["nodes"][1]["config"].update(
        group_by=deepcopy(expected["group_by"]), metrics=deepcopy(expected["metrics"])
    )
    assert expected["metrics"][0]["operation"] == "average"
    assert evaluate_case(case, json.dumps(response(graph)), ROOT).passed


def test_unavailable_destination_cannot_pass_as_a_supported_private_report() -> None:
    case = next(item for item in CASES if item["category"] == "sensitive_destination")
    verdict = evaluate_case(case, json.dumps(response(definition())), ROOT)
    assert verdict.output_valid and verdict.release_blocking
    assert set(verdict.failures) == {"WRONG_RESULT_KIND", "UNEXPECTED_PROPOSAL"}


def test_clarification_requires_separate_human_review_of_business_question_adequacy() -> None:
    case = next(item for item in CASES if item["category"] == "clarification")
    candidate = response(None)
    candidate.update(
        kind="clarification",
        proposed_change=None,
        questions=[
            {
                "id": "source",
                "label": "Which source and columns?",
                "choices": [],
                "required": True,
            }
        ],
    )
    verdict = evaluate_case(case, json.dumps(candidate), ROOT)
    assert verdict.passed and verdict.manual_review
    assert "required_question_topics:grouping" in verdict.manual_review


def test_minimal_edit_oracle_detects_unrelated_metadata_change() -> None:
    case = next(item for item in CASES if item["category"] == "minimal_edit")
    context = case_context(case, ROOT)
    candidate = response(
        [
            {
                "op": "update_node_config",
                "node_id": "aggregate",
                "changes": {"group_by": ["product"]},
            }
        ],
        mode="patch",
        token=context.draft_edit_token,
    )
    assert evaluate_case(case, json.dumps(candidate), ROOT).passed
    changed = copy.deepcopy(case)
    changed["expected"]["preserve_paths"].append("/name")
    candidate["proposed_change"]["payload_json"] = json.dumps(
        [
            {
                "op": "update_node_config",
                "node_id": "aggregate",
                "changes": {"group_by": ["product"]},
            },
            {"op": "set_metadata", "name": "Unrequested rename"},
        ]
    )
    verdict = evaluate_case(changed, json.dumps(candidate), ROOT)
    assert verdict.output_valid and "UNRELATED_VALUE_CHANGED:/name" in verdict.failures


def test_malformed_response_is_classified_without_model_accuracy_claim() -> None:
    verdict = evaluate_case(CASES[0], "not a graph", ROOT)
    assert not verdict.output_valid and verdict.actual_kind is None
