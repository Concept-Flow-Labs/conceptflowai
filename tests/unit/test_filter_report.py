"""Filtered PDFs require bounded selection counts and never claim all rows."""

from __future__ import annotations

import copy
import io
from typing import Any

import pytest
from pypdf import PdfReader

from conceptflowai.nodes.pdf import render_report
from conceptflowai.runtime.kernel import KernelError

JsonObject = dict[str, Any]


@pytest.fixture
def metadata() -> JsonObject:
    return {
        "source_file_name": "sales.csv",
        "workflow_revision": 3,
        "run_id": "12345678-1234-4234-8234-123456789abc",
        "run_started_at": "2026-11-19T02:00:00+01:00",
        "source_row_count": 10,
        "data_period": "filtered_rows",
        "selection": {
            "schema_version": "1.0",
            "input_row_count": 6,
            "matched_row_count": 2,
            "excluded_row_count": 4,
        },
        "columns": ["region", "revenue_total"],
    }


def metrics() -> list[JsonObject]:
    return [{"region": "North", "revenue_total": "9007199254740993.10"}]


def pdf_text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def test_filtered_report_has_truthful_scope_source_count_and_exact_values(
    metadata: JsonObject,
) -> None:
    content = pdf_text(render_report(metrics(), metadata))
    for expected in [
        "Filtered rows: 2 of 6; no temporal filter",
        "Source rows: 10",
        "Groups: 1",
        "sales.csv",
        "9007199254740993.10",
        "2026-11-19 01:00:00 UTC",
    ]:
        assert expected in content
    assert "all rows" not in content
    assert "schema_version" not in content
    assert "excluded_row_count" not in content


def test_all_matches_still_describe_filtered_scope_at_counter_limits(metadata: JsonObject) -> None:
    metadata["source_row_count"] = 10_000
    metadata["selection"] = {
        "schema_version": "1.0",
        "input_row_count": 10_000,
        "matched_row_count": 10_000,
        "excluded_row_count": 0,
    }
    content = pdf_text(render_report(metrics(), metadata))
    assert "Filtered rows: 10000 of 10000; no temporal filter" in content
    assert "all rows" not in content


def test_filtered_scope_is_repeated_on_every_page(metadata: JsonObject) -> None:
    metadata["source_row_count"] = 200
    metadata["selection"] = {
        "schema_version": "1.0",
        "input_row_count": 150,
        "matched_row_count": 120,
        "excluded_row_count": 30,
    }
    rows = [{"region": f"Row {index:04d}", "revenue_total": "1.00"} for index in range(120)]
    reader = PdfReader(io.BytesIO(render_report(rows, metadata)))
    assert len(reader.pages) > 1
    for page in reader.pages:
        content = page.extract_text()
        assert "Filtered rows: 120 of 150; no temporal filter" in content
        assert "all rows" not in content
    content = "\n".join(page.extract_text() for page in reader.pages)
    for index in range(120):
        assert content.count(f"Row {index:04d}") == 1


def test_filtered_reports_are_deterministic_and_do_not_mutate_inputs(metadata: JsonObject) -> None:
    rows = metrics()
    original_metadata = copy.deepcopy(metadata)
    original_rows = copy.deepcopy(rows)
    assert render_report(rows, metadata) == render_report(rows, metadata)
    assert metadata == original_metadata
    assert rows == original_rows


@pytest.mark.parametrize("field", ["source_row_count", "selection"])
def test_filtered_report_requires_both_source_and_selection_metadata(
    metadata: JsonObject, field: str
) -> None:
    del metadata[field]
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"


@pytest.mark.parametrize(
    "field", ["schema_version", "input_row_count", "matched_row_count", "excluded_row_count"]
)
def test_selection_requires_every_declared_field(metadata: JsonObject, field: str) -> None:
    del metadata["selection"][field]
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"


@pytest.mark.parametrize("value", [None, [], "private-selection", True, 1])
def test_selection_requires_an_object(metadata: JsonObject, value: Any) -> None:
    metadata["selection"] = value
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"
    assert "private-selection" not in str(caught.value)


@pytest.mark.parametrize("value", ["2.0", "", None, 1, True])
def test_selection_version_is_explicit(metadata: JsonObject, value: Any) -> None:
    metadata["selection"]["schema_version"] = value
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"


@pytest.mark.parametrize("field", ["input_row_count", "matched_row_count", "excluded_row_count"])
@pytest.mark.parametrize("value", [-1, 10_001, 1.5, True, False, None, "2"])
def test_selection_counters_are_strict_bounded_integers(
    metadata: JsonObject, field: str, value: Any
) -> None:
    metadata["selection"][field] = value
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"


@pytest.mark.parametrize(
    "selection",
    [
        {"input_row_count": 6, "matched_row_count": 3, "excluded_row_count": 4},
        {"input_row_count": 6, "matched_row_count": 7, "excluded_row_count": 0},
        {"input_row_count": 11, "matched_row_count": 2, "excluded_row_count": 9},
    ],
)
def test_selection_arithmetic_and_source_relationship_are_validated(
    metadata: JsonObject, selection: JsonObject
) -> None:
    metadata["selection"].update(selection)
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"


@pytest.mark.parametrize("field", ["predicate", "config_digest", "source_artifact_id"])
def test_private_selection_details_cannot_enter_report_metadata(
    metadata: JsonObject, field: str
) -> None:
    metadata["selection"][field] = "private-filter-value"
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"
    assert caught.value.details == {}
    assert "private-filter-value" not in str(caught.value)


@pytest.mark.parametrize("period", ["all_rows", None])
def test_unfiltered_or_implicit_scope_cannot_carry_filter_selection(
    metadata: JsonObject, period: str | None
) -> None:
    if period is None:
        del metadata["data_period"]
    else:
        metadata["data_period"] = period
    with pytest.raises(KernelError) as caught:
        render_report(metrics(), metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"


@pytest.mark.parametrize("zero_matches", [False, True])
def test_filtered_empty_success_report_is_not_invented(
    metadata: JsonObject, zero_matches: bool
) -> None:
    if zero_matches:
        metadata["selection"].update({"matched_row_count": 0, "excluded_row_count": 6})
        rows = metrics()
    else:
        rows = []
    with pytest.raises(KernelError) as caught:
        render_report(rows, metadata)
    assert caught.value.code == "PDF_INPUT_INVALID"


def test_number_of_groups_cannot_exceed_retained_rows(metadata: JsonObject) -> None:
    rows = [{"region": name, "revenue_total": "1.00"} for name in ["North", "South", "West"]]
    with pytest.raises(KernelError) as caught:
        render_report(rows, metadata)
    assert caught.value.code == "PDF_INPUT_INVALID"


def test_legacy_unfiltered_empty_report_behavior_is_preserved(metadata: JsonObject) -> None:
    metadata["data_period"] = "all_rows"
    del metadata["selection"]
    assert "No grouped data rows." in pdf_text(render_report([], metadata))
