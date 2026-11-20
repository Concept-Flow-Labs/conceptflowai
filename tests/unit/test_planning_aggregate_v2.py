"""Offline acceptance for approved v2 aggregate targets; never model-accuracy evidence."""

import copy
import csv
import hashlib
import io
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from conceptflowai.nodes.pdf import render_report
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.nodes.tables import aggregate_table_v1_1, parse_csv
from conceptflowai.planning.domain import compile_candidate
from conceptflowai.planning.evaluation import case_context, evaluate_case, main
from conceptflowai.planning.evaluation_scope import scope_annotation
from tests.unit.test_planning_domain import definition as report_definition

ROOT = Path(__file__).parents[2]
V1_PATH = ROOT / "tests/fixtures/planning_cases.v1.json"
V2_PATH = ROOT / "tests/fixtures/planning_cases.v2.json"
V1_SHA256 = "bf3558ea7b140dc566b8e5316212ce31ec40364fc75203f2356a974df703e865"
V1: dict[str, Any] = json.loads(V1_PATH.read_text())
V2: dict[str, Any] = json.loads(V2_PATH.read_text())
GLOBAL_IDS = {
    *(f"supported_report-{number:02d}" for number in range(11, 17)),
    "supported_report-24",
    "minimal_edit-02",
}
NONEMPTY_IDS = {
    "supported_report-09",
    "supported_report-10",
    "supported_report-14",
    "minimal_edit-07",
}
CASES: list[dict[str, Any]] = [
    case for case in V2["cases"] if case["id"] in GLOBAL_IDS | NONEMPTY_IDS
]
SAMPLES = [case for case in CASES if "sample" in case]


def candidate(case: dict[str, Any]) -> dict[str, Any]:
    """Construct a deliberately correct synthetic reply, without sample rows."""
    context = case_context(case, ROOT)
    expected = case["expected"]
    payload: dict[str, Any] | list[dict[str, Any]]
    if context.definition is None:
        payload = report_definition()
        payload["nodes"][1]["type_version"] = "1.1.0"
        payload["nodes"][0]["config"]["required_columns"] = list(case["context"]["columns"])
        payload["nodes"][1]["config"].update(
            group_by=copy.deepcopy(expected["group_by"]),
            metrics=copy.deepcopy(expected["metrics"]),
        )
        mode = "create"
    else:
        payload = [
            {"op": "set_node_version", "node_id": "aggregate", "type_version": "1.1.0"},
            *(
                {"op": "update_node_config", "node_id": node_id, "changes": changes}
                for node_id, changes in expected["config_updates"].items()
            ),
        ]
        mode = "patch"
    return {
        "response_schema_version": "1.0",
        "kind": "proposal",
        "summary": "Use the selected file for the requested exact report.",
        "questions": [],
        "blockers": [],
        "assumptions": ["Use all rows in the selected file."],
        "capabilities_needed": [],
        "proposed_change": {
            "mode": mode,
            "payload_json": json.dumps(payload),
            "draft_edit_token": context.draft_edit_token,
        },
    }


def definition(case: dict[str, Any]) -> dict[str, Any]:
    result = compile_candidate(
        json.dumps(candidate(case)),
        case_context(case, ROOT),
        installed_kernel().installed_implementations(),
    )
    assert result.proposal is not None
    return result.proposal.definition


def oracle_rows(case: dict[str, Any]) -> dict[tuple[str, ...], dict[str, Decimal]]:
    """Compute fixture answers with csv/Decimal, independently of report handlers."""
    expected = case["expected"]
    grouped: dict[tuple[str, ...], list[dict[str, str]]] = defaultdict(list)
    for row in csv.DictReader(io.StringIO(case["sample"]["csv"])):
        grouped[tuple(row[column] for column in expected["group_by"])].append(row)
    result = {}
    for key, rows in grouped.items():
        values = {}
        for metric in expected["metrics"]:
            cells = [row[metric["column"]] for row in rows]
            operation = metric["operation"]
            if operation == "count_nonempty":
                value = Decimal(sum(bool(cell.strip()) for cell in cells))
            elif operation == "count":
                assert all(cell.strip() for cell in cells)
                value = Decimal(len(cells))
            else:
                numbers = [Decimal(cell) for cell in cells]
                if operation == "sum":
                    value = sum(numbers, Decimal(0))
                elif operation == "average":
                    value = sum(numbers, Decimal(0)) / len(numbers)
                elif operation == "min":
                    value = min(numbers)
                elif operation == "max":
                    value = max(numbers)
                else:
                    raise AssertionError("Unexpected fixture metric")
            values[metric["output"]] = value
        result[key] = values
    return result


def comparable(
    rows: list[dict[str, Any]], expected: dict[str, Any]
) -> dict[tuple[str, ...], dict[str, Decimal]]:
    return {
        tuple(row[column] for column in expected["group_by"]): {
            metric["output"]: Decimal(str(row[metric["output"]])) for metric in expected["metrics"]
        }
        for row in rows
    }


def test_v2_preserves_historical_corpus_bytes_cases_prompts_and_denominators() -> None:
    assert hashlib.sha256(V1_PATH.read_bytes()).hexdigest() == V1_SHA256
    assert V2["supersedes_sha256"] == V1_SHA256
    assert V2["profile"] == "csv-report-v2" and V2["synthetic_only"] is True
    assert len(V1["cases"]) == len(V2["cases"]) == 100
    assert [case["id"] for case in V2["cases"]] == [case["id"] for case in V1["cases"]]
    assert len({case["id"] for case in V2["cases"]}) == 100
    assert Counter(case["category"] for case in V2["cases"]) == V1["category_counts"]
    assert V2["category_counts"] == V1["category_counts"]
    assert len(GLOBAL_IDS) == 8 and len(NONEMPTY_IDS) == 4 and len(CASES) == 11
    for before, after in zip(V1["cases"], V2["cases"], strict=True):
        for field in ("id", "category", "prompt", "context"):
            assert before[field] == after[field]
        expected = copy.deepcopy(before["expected"])
        if before["id"] in NONEMPTY_IDS:
            metrics = (
                expected["config_updates"]["aggregate"]["metrics"]
                if "config_updates" in expected
                else expected["metrics"]
            )
            assert metrics[0]["operation"] == "count"
            metrics[0]["operation"] = "count_nonempty"
        assert after["expected"] == expected
        if before["id"] not in NONEMPTY_IDS:
            assert before.get("sample") == after.get("sample")


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_all_approved_global_and_nonempty_targets_accept_correct_offline_proposals(
    case: dict[str, Any],
) -> None:
    reply = candidate(case)
    verdict = evaluate_case(case, json.dumps(reply), ROOT)
    assert verdict.passed and verdict.output_valid and verdict.actual_kind == "proposal"
    assert not verdict.failures and not verdict.manual_review
    proposed = definition(case)
    assert proposed["nodes"][1]["type_version"] == "1.1.0"
    if case["expected"].get("mode") == "patch":
        operations = json.loads(reply["proposed_change"]["payload_json"])
        assert operations[0] == {
            "op": "set_node_version",
            "node_id": "aggregate",
            "type_version": "1.1.0",
        }
    if "sample" in case:
        assert case["sample"]["csv"] not in json.dumps(reply)


@pytest.mark.parametrize("case", SAMPLES, ids=lambda case: case["id"])
def test_new_sample_oracles_and_actual_report_math_agree_independently(
    case: dict[str, Any],
) -> None:
    expected = case["expected"]
    oracle = oracle_rows(case)
    assert comparable(case["sample"]["expected_rows"], expected) == oracle
    proposed = definition(case)
    source = parse_csv(
        case["sample"]["csv"].encode(),
        proposed["nodes"][0]["config"]["required_columns"],
        10_000,
    )
    table, metrics = aggregate_table_v1_1(source, proposed["nodes"][1]["config"])
    assert comparable(metrics, expected) == oracle
    pdf = render_report(
        metrics,
        {
            "source_file_name": "synthetic-evaluation.csv",
            "workflow_revision": 1,
            "run_id": str(case_context(case, ROOT).workflow_id),
            "run_started_at": "2026-11-19T00:00:00Z",
            "source_row_count": source["row_count"],
            "data_period": "all_rows",
            "columns": [column["name"] for column in table["columns"]],
        },
    )
    assert pdf.startswith(b"%PDF-1.4")
    reader = PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) == 1
    content = reader.pages[0].extract_text()
    assert "synthetic-evaluation.csv" in content and "all rows (no date filter)" in content
    for metric in expected["metrics"]:
        assert metric["output"] in content
        assert all(str(row[metric["output"]]) in content for row in metrics)


@pytest.mark.parametrize("case_id", sorted(NONEMPTY_IDS - {"minimal_edit-07"}))
def test_nonempty_samples_exercise_empty_whitespace_zero_and_all_blank_groups(
    case_id: str,
) -> None:
    case = next(item for item in CASES if item["id"] == case_id)
    column = case["expected"]["metrics"][0]["column"]
    cells = [row[column] for row in csv.DictReader(io.StringIO(case["sample"]["csv"]))]
    assert "" in cells and any(cell and not cell.strip() for cell in cells) and "0" in cells
    if case_id == "supported_report-10":
        assert oracle_rows(case)[("C",)] == {"line_count": Decimal(0)}


def test_current_scope_closes_only_approved_contract_gaps_without_changing_scores() -> None:
    annotation = scope_annotation(V2["cases"])
    assert annotation["installed_contract"]["aggregate_type_version"] == "1.1.0"
    assert annotation["target_expectations_unchanged"] is True
    assert annotation["score_adjustment"] is False
    assert len(annotation["cases"]) == 100
    assert all(
        case["eligibility"] == "eligible" and not case["reason_codes"]
        for case in annotation["cases"]
    )
    historical = scope_annotation(V1["cases"], aggregate_version="1.0.0")
    assert {
        case["case_id"] for case in historical["cases"] if case["eligibility"] == "unavailable"
    } == GLOBAL_IDS
    mismatched = scope_annotation(V1["cases"])
    assert {
        case["case_id"]
        for case in mismatched["cases"]
        if "COUNT_NONEMPTY_ORACLE_VERSION_MISMATCH" in case["reason_codes"]
    } == NONEMPTY_IDS


def test_partial_offline_replay_never_claims_live_accuracy_or_a_release_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = tmp_path / "synthetic-responses.json"
    responses.write_text(
        json.dumps(
            [{"case_id": case["id"], "candidate": json.dumps(candidate(case))} for case in CASES]
        )
    )
    output = tmp_path / "offline-report.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "evaluation",
            "--corpus",
            str(V2_PATH),
            "--responses",
            str(responses),
            "--output",
            str(output),
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 2
    report = json.loads(output.read_text())
    assert report["corpus_cases"] == 100 and report["evaluated_cases"] == 11
    assert report["deterministic_passes"] == 11 and len(report["missing_cases"]) == 89
    assert report["live_provider_verified"] is False and report["release_gate"] == "incomplete"
