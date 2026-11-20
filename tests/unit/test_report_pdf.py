"""Fixed report content, active-content rejection by construction and page bounds."""

import io
import re
from typing import Any, cast
from uuid import uuid4

import pytest
from pypdf import PdfReader
from pypdf.generic import DictionaryObject

from conceptflowai.nodes.pdf import render_report, renderer_assets
from conceptflowai.runtime.kernel import KernelError


@pytest.fixture
def metadata() -> dict[str, Any]:
    return {
        "source_file_name": "sales.csv",
        "workflow_revision": 3,
        "run_id": str(uuid4()),
        "run_started_at": "2026-11-19T02:00:00+01:00",
        "source_row_count": 6,
        "data_period": "all_rows",
        "columns": ["region", "revenue_total"],
    }


def text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def test_valid_report_has_exact_values_provenance_embedded_fonts_and_no_active_content(
    metadata: dict[str, Any],
) -> None:
    data = render_report(
        [
            {"revenue_total": "12345678901234567890.10", "region": "North"},
            {"revenue_total": "-0.30", "region": "South"},
        ],
        metadata,
    )
    reader = PdfReader(io.BytesIO(data))
    assert data.startswith(b"%PDF-1.4")
    assert len(reader.pages) == 1
    content = text(data)
    for expected in [
        "Workflow report",
        "sales.csv",
        "Workflow revision: 3",
        metadata["run_id"],
        "2026-11-19 01:00:00 UTC",
        "all rows (no date filter)",
        "12345678901234567890.10",
        "-0.30",
        "Source rows: 6",
        "Groups: 2",
        "No AI-generated commentary.",
    ]:
        assert expected in content
    root = cast(DictionaryObject, reader.trailer["/Root"])
    for key in ["/OpenAction", "/AA", "/AcroForm", "/Names"]:
        assert key not in root
    for page in reader.pages:
        assert "/Annots" not in page
        fonts = cast(DictionaryObject, cast(DictionaryObject, page["/Resources"])["/Font"])
        assert any(
            font.get_object().get("/FontDescriptor", {}).get("/FontFile2") is not None
            for font in fonts.values()
        )
    assert reader.metadata is not None and reader.metadata.title == "Workflow report"
    assert reader.metadata.creation_date is not None
    assert reader.metadata.creation_date.isoformat() == "2026-11-19T01:00:00+00:00"


def test_same_input_is_byte_reproducible(metadata: dict[str, Any]) -> None:
    rows = [{"region": "North", "revenue_total": "0.30"}]
    assert render_report(rows, metadata) == render_report(rows, metadata)


def test_metadata_columns_preserve_requested_order_after_canonical_json_sorting(
    metadata: dict[str, Any],
) -> None:
    content = text(render_report([{"revenue_total": "1.00", "region": "North"}], metadata))
    assert content.index("region") < content.index("revenue_total")
    metadata.pop("columns")
    metadata["columns"] = ["revenue_total", "region"]
    content = text(render_report([{"region": "North", "revenue_total": "1.00"}], metadata))
    assert content.index("revenue_total") < content.index("region")


def test_html_urls_javascript_and_pdf_operators_are_literal_text(metadata: dict[str, Any]) -> None:
    malicious = "<script>alert(1)</script> https://example.test /JavaScript (x) \\"
    data = render_report([{"region": malicious, "revenue_total": "1.00"}], metadata)
    content = text(data)
    assert "<script>alert(1)</script>" in content
    assert "https://example.test" in content
    assert "/JavaScript" in content
    assert b"/JavaScript" not in data  # Compressed Tj text is not a catalog action.
    reader = PdfReader(io.BytesIO(data))
    assert "/Annots" not in reader.pages[0]
    assert "/OpenAction" not in cast(DictionaryObject, reader.trailer["/Root"])


def test_latin_unicode_and_explicit_currency_are_preserved(metadata: dict[str, Any]) -> None:
    metadata["currency"] = "EUR"
    content = text(render_report([{"region": "São José", "revenue_total": "123.45"}], metadata))
    assert "São José" in content and "Currency: EUR" in content


def test_currency_is_never_inferred(metadata: dict[str, Any]) -> None:
    content = text(render_report([{"region": "North", "revenue_total": "1.00"}], metadata))
    assert "Currency:" not in content


def test_long_table_paginates_with_repeated_headers_and_no_lost_rows(
    metadata: dict[str, Any],
) -> None:
    rows = [{"region": f"Row {i:04d}", "revenue_total": f"{i}.01"} for i in range(120)]
    metadata["source_row_count"] = 120
    data = render_report(rows, metadata)
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) > 1
    for number, page in enumerate(reader.pages, 1):
        content = page.extract_text()
        assert "Workflow report" in content and "revenue_total" in content
        assert f"Page {number}" in content
    content = text(data)
    for i in range(120):
        assert content.count(f"Row {i:04d}") == 1


def test_empty_metrics_render_explicit_empty_state(metadata: dict[str, Any]) -> None:
    content = text(render_report([], metadata))
    assert "No grouped data rows." in content and "Groups: 0" in content


@pytest.mark.parametrize(
    "rows",
    [
        [{"region": "North", "revenue_total": 0.1}],
        [{"region": "North", "revenue_total": None}],
        [{"region": "North", "revenue_total": True}],
        [{"region": "North", "revenue_total": {"hidden": "content"}}],
        [{"region": "North", "revenue_total": "1"}, {"region": "South"}],
        [{"region": "North", "revenue_total": "1"}] * 1001,
        [{}],
    ],
)
def test_invalid_metric_shapes_and_values_fail_safely(
    metadata: dict[str, Any],
    rows: list[dict[str, Any]],
) -> None:
    with pytest.raises(KernelError):
        render_report(rows, metadata)


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_file_name", ""),
        ("source_file_name", "x" * 201),
        ("source_file_name", "bad\x00name.csv"),
        ("workflow_revision", 0),
        ("workflow_revision", True),
        ("run_id", "not-a-uuid"),
        ("run_started_at", "2026-11-19"),
        ("run_started_at", "invalid"),
        ("run_started_at", "0001-01-01T00:00:00+01:00"),
        ("data_period", "last month"),
        ("source_row_count", -1),
        ("source_row_count", 10001),
        ("currency", "infer"),
        ("columns", ["missing"]),
        ("columns", ["region", "region"]),
        ("password", "private-secret"),
    ],
)
def test_metadata_is_explicit_and_bounded(
    metadata: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    metadata[field] = value
    with pytest.raises(KernelError) as caught:
        render_report([{"region": "North", "revenue_total": "1"}], metadata)
    assert "private-secret" not in str(caught.value)


def test_unsupported_glyph_fails_instead_of_rendering_missing_boxes(
    metadata: dict[str, Any],
) -> None:
    with pytest.raises(KernelError) as caught:
        render_report([{"region": "東京", "revenue_total": "1.00"}], metadata)
    assert caught.value.code == "PDF_TEXT_UNSUPPORTED"


def test_oversized_cells_and_unrenderable_column_counts_fail(metadata: dict[str, Any]) -> None:
    with pytest.raises(KernelError):
        render_report([{"region": "x" * 501, "revenue_total": "1"}], metadata)
    many = {f"column_{number}": "data" for number in range(13)}
    metadata["columns"] = list(many)
    with pytest.raises(KernelError) as caught:
        render_report([many], metadata)
    assert caught.value.code == "PDF_COLUMNS_INVALID"


def test_multiline_cells_preserve_their_contents(metadata: dict[str, Any]) -> None:
    content = text(
        render_report([{"region": "North\nRegional", "revenue_total": "1.00"}], metadata)
    )
    assert "North" in content and "Regional" in content


def test_renderer_asset_digests_include_the_template_fonts_license_and_version() -> None:
    assets = renderer_assets()
    assert {
        "template:sales_digest_v1",
        "font:vera-regular",
        "font:vera-bold",
        "font-license:vera",
        "library:reportlab",
    } <= set(assets)
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in assets.values())
    assert assets == renderer_assets()


def test_row_height_overflow_fails_instead_of_clipping(metadata: dict[str, Any]) -> None:
    row = {f"c{index}": "W" * 500 for index in range(12)}
    metadata["columns"] = list(row)
    with pytest.raises(KernelError) as caught:
        render_report([row], metadata)
    assert caught.value.code == "PDF_LAYOUT_LIMIT_EXCEEDED"


def test_missing_metadata_and_nonfinite_json_fail_safely(metadata: dict[str, Any]) -> None:
    metadata.pop("run_id")
    with pytest.raises(KernelError) as caught:
        render_report([], metadata)
    assert caught.value.code == "PDF_METADATA_INVALID"
    with pytest.raises(KernelError):
        render_report([{"value": float("inf")}], {})


def test_mutating_callers_does_not_modify_input_data(metadata: dict[str, Any]) -> None:
    rows = [{"region": "North", "revenue_total": "0.30"}]
    original = {**metadata}
    render_report(rows, metadata)
    assert metadata == original
    assert rows == [{"region": "North", "revenue_total": "0.30"}]
