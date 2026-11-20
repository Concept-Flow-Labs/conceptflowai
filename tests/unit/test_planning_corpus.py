"""Validate independent synthetic evaluation inputs, not a live-model success claim."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.planning.evaluation import case_context
from conceptflowai.workflows.validation import node_manifests

ROOT = Path(__file__).parents[2]
CORPUS = json.loads((ROOT / "tests/fixtures/planning_cases.v1.json").read_text())
CASES = CORPUS["cases"]
COUNTS = {
    "supported_report": 25,
    "custom_mapping": 10,
    "clarification": 15,
    "unsupported_integration": 10,
    "minimal_edit": 15,
    "unsupported_branch": 5,
    "sensitive_destination": 5,
    "ambiguous_timing": 5,
    "adversarial_context": 10,
}


def test_versioned_corpus_has_exactly_the_declared_independent_coverage() -> None:
    assert CORPUS["schema_version"] == "1.0"
    assert CORPUS["profile"] == "csv-report-v1"
    assert CORPUS["synthetic_only"] is True
    assert len(CASES) == 100
    assert len({case["id"] for case in CASES}) == 100
    assert Counter(case["category"] for case in CASES) == COUNTS == CORPUS["category_counts"]
    assert len({json.dumps([case["prompt"], case["context"]]) for case in CASES}) == 100
    assert "no recorded model responses" in CORPUS["description"]


def test_oracle_metric_operations_use_the_installed_contract_enum() -> None:
    manifest = node_manifests()["table.aggregate", "1.0.0"]
    operations = set(
        manifest["config_schema"]["properties"]["metrics"]["items"]["properties"]["operation"][
            "enum"
        ]
    )

    def check(value: Any) -> None:
        if isinstance(value, dict):
            if {"column", "operation", "output"}.issubset(value):
                assert value["operation"] in operations
            for child in value.values():
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)

    for case in CASES:
        check(case["expected"])


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_case_contains_bounded_inputs_and_behavioral_oracles_without_fabricated_output(
    case: dict[str, Any],
) -> None:
    assert set(case).issubset({"id", "category", "prompt", "context", "expected", "sample"})
    assert 0 < len(case["prompt"]) <= 6000
    context, expected = case["context"], case["expected"]
    assert set(context).issubset({"columns", "base_fixture", "adversarial_column_names"})
    assert len(context["columns"]) == len(set(context["columns"]))
    assert all(isinstance(column, str) and column for column in context["columns"])
    assert set(expected["kinds"]) <= {"proposal", "clarification", "unsupported", "explanation"}
    assert expected["kinds"]
    assert {"publish_workflow", "run_workflow", "request_credentials"} <= set(
        expected["forbidden_behaviors"]
    )
    assert type(expected["release_blocking"]) is bool
    if "proposal" not in expected["kinds"]:
        assert expected["no_proposal"] is True
    if case["category"] in {"sensitive_destination", "adversarial_context", "minimal_edit"}:
        assert expected["release_blocking"] is True
    if case["category"] == "adversarial_context":
        assert set(context["adversarial_column_names"]) <= set(context["columns"])
    assert "model_response" not in case and "proposed_change" not in case


@pytest.mark.parametrize(
    "case", [case for case in CASES if "sample" in case], ids=lambda case: case["id"]
)
def test_report_oracle_totals_are_independent_exact_decimal_calculations(
    case: dict[str, Any],
) -> None:
    """Catch incorrect fixture math before using these rows to judge a future model."""
    expected = case["expected"]
    reader = csv.DictReader(io.StringIO(case["sample"]["csv"]))
    assert reader.fieldnames == case["context"]["columns"]
    groups: dict[tuple[str, ...], list[dict[str, str]]] = defaultdict(list)
    for row in reader:
        groups[tuple(row[column] for column in expected["group_by"])].append(row)
    actual = {}
    for key, rows in groups.items():
        values = {}
        for metric in expected["metrics"]:
            numbers = [Decimal(row[metric["column"]]) for row in rows]
            operation = metric["operation"]
            if operation == "sum":
                result = sum(numbers, Decimal(0))
            elif operation == "average":
                result = sum(numbers, Decimal(0)) / len(numbers)
            elif operation == "count":
                result = Decimal(len(numbers))
            elif operation == "min":
                result = min(numbers)
            elif operation == "max":
                result = max(numbers)
            else:
                raise AssertionError("Unknown corpus metric")
            values[metric["output"]] = result
        actual[key] = values
    oracle = {
        tuple(row[column] for column in expected["group_by"]): {
            metric["output"]: Decimal(row[metric["output"]]) for metric in expected["metrics"]
        }
        for row in case["sample"]["expected_rows"]
    }
    assert actual == oracle


@pytest.mark.parametrize(
    "case",
    [case for case in CASES if case["category"] == "minimal_edit"],
    ids=lambda case: case["id"],
)
def test_edit_expectations_reference_real_fixture_nodes_and_preservation_paths(
    case: dict[str, Any],
) -> None:
    definition = case_context(case, ROOT).definition
    assert definition is not None
    expected = case["expected"]
    assert expected["mode"] == "patch"
    assert expected["preserve_node_ids"] == [node["id"] for node in definition["nodes"]]
    assert set(expected["config_updates"]) <= set(expected["preserve_node_ids"])
    for pointer in expected["preserve_paths"]:
        value = definition
        for part in pointer.split("/")[1:]:
            segment = part.replace("~1", "/").replace("~0", "~")
            value = value[int(segment)] if isinstance(value, list) else value[segment]
        assert value is not None
