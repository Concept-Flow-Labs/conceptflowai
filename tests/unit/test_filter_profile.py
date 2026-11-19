"""One explicit filter belongs between the selected reader and aggregation."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.workflows import validation
from conceptflowai.workflows.documents import (
    InstalledImplementation,
    admit_draft,
    publication_issues,
)
from conceptflowai.workflows.portability import report_editor_ready
from conceptflowai.workflows.profiles import linear_execution_issues

JsonObject = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]


def report(*, filtered: bool = True, source: str = "csv") -> JsonObject:
    document: JsonObject = json.loads(
        (ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json").read_text()
    )
    if source == "xlsx":
        document["nodes"][0]["type"] = "file.read_xlsx"
        document["nodes"][0]["config"].update(sheet_name="Sales", header_row=3)
    if filtered:
        document["nodes"].insert(
            1,
            {
                "id": "filter",
                "type": "table.filter",
                "type_version": "1.0.0",
                "label": "Select rows",
                "inputs": {
                    "table_artifact": {
                        "source": "node",
                        "node_id": "parse",
                        "pointer": "/table_artifact",
                    }
                },
                "config": {
                    "mode": "all",
                    "predicates": [
                        {
                            "column": "region",
                            "type": "text",
                            "operator": "eq",
                            "value": "North",
                        },
                        {
                            "column": "revenue",
                            "type": "decimal",
                            "operator": "gte",
                            "value": "0",
                        },
                    ],
                },
            },
        )
        document["nodes"][2]["inputs"]["table_artifact"]["node_id"] = "filter"
        order(document, ["parse", "filter", "aggregate", "pdf", "download"])
    return document


def order(document: JsonObject, identifiers: list[str]) -> None:
    document["entry_node_id"] = identifiers[0]
    document["edges"] = [
        {"from": before, "port": "success", "to": after}
        for before, after in zip(identifiers, identifiers[1:], strict=False)
    ]


@pytest.mark.parametrize("source", ["csv", "xlsx"])
@pytest.mark.parametrize("filtered", [False, True])
def test_one_optional_filter_preserves_the_report_chain_and_editor_readiness(
    source: str, filtered: bool
) -> None:
    document = report(filtered=filtered, source=source)
    original = copy.deepcopy(document)
    assert linear_execution_issues(document) == ()
    assert report_editor_ready(document)
    assert document == original


def test_control_order_not_node_array_order_establishes_filter_placement() -> None:
    document = report()
    document["nodes"].reverse()
    assert linear_execution_issues(document) == ()
    assert report_editor_ready(document)


def test_filtered_report_still_allows_following_aggregate_chain() -> None:
    document = report()
    first = next(node for node in document["nodes"] if node["id"] == "aggregate")
    second = copy.deepcopy(first)
    second["id"] = "total"
    second["inputs"]["table_artifact"]["node_id"] = "aggregate"
    second["config"]["metrics"][0]["column"] = "revenue_total"
    document["nodes"].insert(3, second)
    next(node for node in document["nodes"] if node["id"] == "pdf")["inputs"]["metrics"][
        "node_id"
    ] = "total"
    order(document, ["parse", "filter", "aggregate", "total", "pdf", "download"])
    assert "revenue_total" not in document["nodes"][0]["config"]["required_columns"]
    assert linear_execution_issues(document) == ()
    assert report_editor_ready(document)


@pytest.mark.parametrize(
    "consumer,input_name,producer,pointer",
    [
        ("aggregate", "table_artifact", "parse", "/table_artifact"),
        ("pdf", "metrics", "filter", "/matched_row_count"),
        ("download", "artifact_id", "parse", "/table_artifact"),
    ],
)
def test_filtered_consumers_cannot_skip_preceding_data_processing(
    consumer: str, input_name: str, producer: str, pointer: str
) -> None:
    document = report()
    node = next(node for node in document["nodes"] if node["id"] == consumer)
    node["inputs"][input_name] = {"source": "node", "node_id": producer, "pointer": pointer}
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


@pytest.mark.parametrize("consumer", ["total", "pdf"])
def test_derived_aggregate_or_pdf_cannot_bypass_the_final_predecessor(consumer: str) -> None:
    document = report()
    first = next(node for node in document["nodes"] if node["id"] == "aggregate")
    second = copy.deepcopy(first)
    second["id"] = "total"
    second["inputs"]["table_artifact"]["node_id"] = "aggregate"
    second["config"]["metrics"][0]["column"] = "revenue_total"
    document["nodes"].insert(3, second)
    pdf = next(node for node in document["nodes"] if node["id"] == "pdf")
    pdf["inputs"]["metrics"]["node_id"] = "total"
    order(document, ["parse", "filter", "aggregate", "total", "pdf", "download"])
    node = next(node for node in document["nodes"] if node["id"] == consumer)
    input_name, pointer, producer = (
        ("table_artifact", "/table_artifact", "filter")
        if consumer == "total"
        else ("metrics", "/metrics", "aggregate")
    )
    node["inputs"][input_name] = {"source": "node", "node_id": producer, "pointer": pointer}
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


def test_an_extra_installed_step_cannot_enter_the_filtered_report_profile() -> None:
    document = report()
    extra = copy.deepcopy(document["nodes"][-1])
    extra["id"] = "extra_output"
    extra["inputs"]["artifact_id"] = {
        "source": "node",
        "node_id": "filter",
        "pointer": "/table_artifact",
    }
    document["nodes"].insert(2, extra)
    order(document, ["parse", "filter", "extra_output", "aggregate", "pdf", "download"])
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


def test_filter_requires_a_report_renderer_and_private_output() -> None:
    document = report()
    document["nodes"] = document["nodes"][:3]
    order(document, ["parse", "filter", "aggregate"])
    document["outputs"] = {
        "table": {"source": "node", "node_id": "aggregate", "pointer": "/table_artifact"}
    }
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


def test_workflow_outputs_cannot_bypass_the_final_private_report_output() -> None:
    document = report()
    document["outputs"]["report"]["node_id"] = "pdf"
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


@pytest.mark.parametrize(
    "identifiers",
    [
        ["filter", "parse", "aggregate", "pdf", "download"],
        ["parse", "aggregate", "filter", "pdf", "download"],
        ["parse", "filter", "pdf", "aggregate", "download"],
        ["aggregate", "parse", "filter", "pdf", "download"],
    ],
)
def test_filter_outside_immediate_reader_to_aggregate_position_is_not_executable(
    identifiers: list[str],
) -> None:
    document = report()
    order(document, identifiers)
    issues = linear_execution_issues(document)
    assert any(issue.code == "EXECUTION_PROFILE_UNSUPPORTED" for issue in issues)
    assert not report_editor_ready(document)


def test_second_filter_is_not_admitted_even_if_both_bind_their_predecessor() -> None:
    document = report()
    second = copy.deepcopy(document["nodes"][1])
    second["id"] = "filter_again"
    second["inputs"]["table_artifact"]["node_id"] = "filter"
    document["nodes"].insert(2, second)
    order(document, ["parse", "filter", "filter_again", "aggregate", "pdf", "download"])
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


def test_second_file_reader_cannot_change_the_source_of_a_filtered_run() -> None:
    document = report()
    second = copy.deepcopy(document["nodes"][0])
    second["id"] = "read_again"
    document["nodes"].insert(3, second)
    order(document, ["parse", "filter", "aggregate", "read_again", "pdf", "download"])
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


@pytest.mark.parametrize(
    "binding",
    [
        {"source": "literal", "value": "private-artifact"},
        {"source": "input", "pointer": "/sales_file"},
        {"source": "node", "node_id": "aggregate", "pointer": "/table_artifact"},
        {"source": "node", "node_id": "parse", "pointer": "/other"},
        {"source": "node", "node_id": "parse", "pointer": "/table_artifact", "optional": True},
    ],
)
def test_filter_consumes_only_the_exact_preceding_reader_table(binding: JsonObject) -> None:
    document = report()
    document["nodes"][1]["inputs"]["table_artifact"] = binding
    issues = linear_execution_issues(document)
    assert any(issue.path == "/nodes/1/inputs/table_artifact" for issue in issues)
    assert not report_editor_ready(document)
    assert all("private-artifact" not in issue.message for issue in issues)


def test_filter_cannot_receive_an_additional_hidden_artifact_input() -> None:
    document = report()
    document["nodes"][1]["inputs"]["hidden"] = {
        "source": "input",
        "pointer": "/sales_file",
    }
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


@pytest.mark.parametrize(
    "required",
    [
        [],
        ["region"],
        ["revenue"],
        ["region", "revenue", "region"],
        ["region", None, "revenue"],
        "region,revenue",
        None,
        ["region", "revenue", *[f"column_{index}" for index in range(99)]],
    ],
)
def test_reader_declares_the_bounded_union_of_filter_columns(required: Any) -> None:
    document = report()
    document["nodes"][0]["config"]["required_columns"] = required
    issues = linear_execution_issues(document)
    assert any(issue.path == "/nodes/0/config/required_columns" for issue in issues)
    assert not report_editor_ready(document)


def test_one_hundred_declared_source_columns_and_extra_declared_columns_are_allowed() -> None:
    document = report()
    document["nodes"][0]["config"]["required_columns"] = [
        "region",
        "revenue",
        *[f"column_{index}" for index in range(98)],
    ]
    assert linear_execution_issues(document) == ()
    assert report_editor_ready(document)


def test_filter_columns_resolve_exactly_without_unicode_trimming_or_path_interpretation() -> None:
    document = report()
    names = ["__proto__", "constructor", "a/b", "\ufeff", " region "]
    document["nodes"][0]["config"]["required_columns"] = [*names, "region", "revenue"]
    document["nodes"][1]["config"]["predicates"] = [
        {"column": name, "type": "text", "operator": "eq", "value": "North"} for name in names
    ]
    assert linear_execution_issues(document) == ()
    assert report_editor_ready(document)
    document["nodes"][0]["config"]["required_columns"].remove(" region ")
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


@pytest.mark.parametrize("missing", ["group", "metric"])
def test_reader_also_declares_the_first_aggregation_raw_columns(missing: str) -> None:
    document = report()
    node = document["nodes"][1]
    node["config"]["predicates"] = [
        {"column": "product", "type": "text", "operator": "eq", "value": "A"}
    ]
    document["nodes"][0]["config"]["required_columns"] = (
        ["product", "revenue"] if missing == "group" else ["product", "region"]
    )
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


@pytest.mark.parametrize("predicates", [None, [], {}, [None], [{"column": None}], [{}]])
def test_malformed_filter_column_declarations_fail_closed_without_crashing(predicates: Any) -> None:
    document = report()
    document["nodes"][1]["config"]["predicates"] = predicates
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


def test_unfiltered_execution_keeps_its_preexisting_generic_linear_profile() -> None:
    document = report(filtered=False)
    document["nodes"][0]["config"]["required_columns"] = ["region"]
    assert linear_execution_issues(document) == ()
    assert report_editor_ready(document)


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "AND"},
        {"expression": "private-expression"},
        {"predicates": [{"column": "region", "type": "text", "operator": "gt", "value": "North"}]},
        {
            "predicates": [
                {"column": "revenue", "type": "decimal", "operator": "gte", "value": "1e2"}
            ]
        },
        {
            "predicates": [
                {"column": "revenue", "type": "date", "operator": "gte", "value": "2026-01-01"}
            ]
        },
    ],
)
def test_filtered_editor_readiness_requires_the_closed_supported_configuration(
    changes: JsonObject,
) -> None:
    document = report()
    document["nodes"][1]["config"].update(changes)
    assert not report_editor_ready(document)


def test_filtered_editor_readiness_rejects_unknown_filter_versions() -> None:
    document = report()
    document["nodes"][1]["type_version"] = "9.9.9"
    assert not report_editor_ready(document)


def test_filter_never_makes_an_invalid_control_graph_executable_or_editor_ready() -> None:
    document = report()
    document["edges"].append({"from": "parse", "port": "success", "to": "pdf"})
    assert linear_execution_issues(document)
    assert not report_editor_ready(document)


def test_known_filter_contract_cannot_bypass_publication_profile_with_new_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifests = copy.deepcopy(validation.node_manifests())
    schema = json.loads((ROOT / "docs/contracts/table-filter-v1.schema.json").read_text())
    manifest = copy.deepcopy(manifests["table.aggregate", "1.0.0"])
    manifest.update(
        type="table.filter",
        type_version="1.0.0",
        input_schema=schema["$defs"]["input"],
        output_schema=schema["$defs"]["output"],
        config_schema=schema,
    )
    manifests["table.filter", "1.0.0"] = manifest
    monkeypatch.setattr(validation, "node_manifests", lambda: manifests)
    implementations = {
        key: InstalledImplementation(
            "a" * 64,
            {"template:sales_digest_v1": "b" * 64} if key[0] == "report.render_pdf" else {},
        )
        for key in manifests
    }
    document = admit_draft(report(), uuid4())
    assert publication_issues(document, implementations).valid
    document["nodes"][0]["config"]["required_columns"] = ["region"]
    issues = publication_issues(document, implementations)
    assert not issues.valid
    assert any(issue.code == "EXECUTION_PROFILE_UNSUPPORTED" for issue in issues.issues)
