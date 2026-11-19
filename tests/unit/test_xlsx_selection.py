"""API worksheet selection uses retained inspection facts, never source decompression."""

from __future__ import annotations

import copy
import io
import zipfile
from dataclasses import asdict
from typing import Any

import pytest
from openpyxl import Workbook

from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.worksheet_preview import worksheet_preview
from conceptflowai.artifacts.xlsx import XlsxLimits
from conceptflowai.artifacts.xlsx_parser import parse


def workbook_data(
    *,
    header: int = 1,
    rows: int = 4,
    gaps: bool = False,
    title_merge: bool = False,
    trailing_empty: bool = False,
    late_width: bool = False,
    extra_sheet: bool = False,
) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Sales"
    if header > 1:
        sheet.cell(1, 1, "PRIVATE_WORKBOOK_TITLE")
        if title_merge:
            sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=2)
    sheet.cell(header, 1, "region")
    sheet.cell(header, 2, "revenue")
    if trailing_empty:
        sheet.cell(header, 3, "")
    for index in range(rows):
        number = header + 1 + index * (2 if gaps else 1)
        sheet.cell(number, 1, "PRIVATE_ROW_" + str(index))
        sheet.cell(number, 2, index + 1)
    if late_width:
        sheet.cell(header + rows, 3, "UNHEADED_VALUE")
    if extra_sheet:
        extra = book.create_sheet("PRIVATE_UNSELECTED_SHEET")
        extra.append(["private_header"])
        extra.append(["PRIVATE_UNSELECTED_VALUE"])
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def inspection(data: bytes, limits: XlsxLimits | None = None) -> dict[str, Any]:
    return parse("inspect", data, asdict(limits or XlsxLimits()), {})["preview"]  # type: ignore[no-any-return]


def actual_selection(data: bytes, header: int, limits: XlsxLimits | None = None) -> dict[str, Any]:
    return parse(
        "read", data, asdict(limits or XlsxLimits()), {"sheet_name": "Sales", "header_row": header}
    )


@pytest.mark.parametrize("header", [1, 2, 20])
@pytest.mark.parametrize("gaps", [False, True])
def test_retained_selection_matches_actual_header_rows_and_nonempty_data_count(
    header: int, gaps: bool
) -> None:
    data = workbook_data(header=header, gaps=gaps, title_merge=header > 1, trailing_empty=True)
    preview = inspection(data)
    saved = copy.deepcopy(preview)
    selected = worksheet_preview(preview, "Sales", header)
    actual = actual_selection(data, header)
    assert selected["columns"] == actual["columns"] == ["region", "revenue"]
    assert selected["row_count"] == actual["metadata"]["row_count"] == 4
    assert selected["rows"] == actual["rows"][: len(selected["rows"])]
    assert selected["header_row"] == header and selected["sheet_name"] == "Sales"
    assert selected["truncated"] is (len(selected["rows"]) < 4)
    assert preview == saved
    assert preview["max_rows"] == 10_000
    assert preview["sheets"][0]["max_data_column_after_header"][str(header)] == 2


def test_real_inspection_count_exceeds_retained_sample_without_claiming_sample_count_is_total() -> (
    None
):
    data = workbook_data(rows=30, gaps=True)
    preview = inspection(data)
    selected = worksheet_preview(preview, "Sales", 1)
    actual = actual_selection(data, 1)
    assert selected["row_count"] == actual["metadata"]["row_count"] == 30
    assert len(selected["rows"]) < 30 and selected["truncated"]


def test_missing_header_sample_is_unavailable_without_decompressing_source() -> None:
    data = workbook_data(header=20, title_merge=True)
    preview = inspection(data)
    preview["sheets"][0]["sample_rows"] = [
        row for row in preview["sheets"][0]["sample_rows"] if row["row_number"] != 20
    ]
    assert actual_selection(data, 20)["columns"] == ["region", "revenue"]
    with pytest.raises(ScanRejected, match="XLSX_HEADER_ROW_UNAVAILABLE"):
        worksheet_preview(preview, "Sales", 20)


def test_merge_touching_selected_header_is_rejected_consistently() -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["region", "revenue"])
    sheet.append(["North", 1])
    sheet.merge_cells("A1:B1")
    output = io.BytesIO()
    book.save(output)
    data = output.getvalue()
    preview = inspection(data)
    with pytest.raises(ScanRejected, match="XLSX_MERGED_CELLS_UNSUPPORTED"):
        worksheet_preview(preview, "Sales", 1)
    with pytest.raises(ScanRejected, match="XLSX_MERGED_CELLS_UNSUPPORTED"):
        actual_selection(data, 1)


def test_late_unheaded_value_outside_samples_is_rejected_using_inspection_metadata() -> None:
    data = workbook_data(rows=24, late_width=True)
    preview = inspection(data)
    assert all(row["row_number"] < 25 for row in preview["sheets"][0]["sample_rows"])
    assert preview["sheets"][0]["max_data_column_after_header"]["1"] == 3
    with pytest.raises(ScanRejected, match="XLSX_ROW_WIDTH_INVALID"):
        worksheet_preview(preview, "Sales", 1)
    with pytest.raises(ScanRejected, match="XLSX_ROW_WIDTH_INVALID"):
        actual_selection(data, 1)


def test_effective_parser_row_limit_applies_to_selected_header_without_source_io() -> None:
    limits = XlsxLimits(max_rows=2)
    data = workbook_data(rows=3)
    preview = inspection(data, limits)
    assert preview["max_rows"] == 2
    assert preview["sheets"][0]["row_counts_after_header"]["1"] == 3
    with pytest.raises(ScanRejected, match="XLSX_ROW_LIMIT_EXCEEDED"):
        worksheet_preview(preview, "Sales", 1)
    with pytest.raises(ScanRejected, match="XLSX_ROW_LIMIT_EXCEEDED"):
        actual_selection(data, 1, limits)


def test_selection_path_never_opens_archive_or_calls_openpyxl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openpyxl

    import conceptflowai.artifacts.xlsx_parser as parser_module

    preview = inspection(workbook_data(header=2))

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Selection must use retained metadata only")

    monkeypatch.setattr(zipfile, "ZipFile", forbidden)
    monkeypatch.setattr(openpyxl, "load_workbook", forbidden)
    monkeypatch.setattr(parser_module, "parse", forbidden)
    selected = worksheet_preview(preview, "Sales", 2)
    assert selected["columns"] == ["region", "revenue"] and selected["row_count"] == 4


@pytest.mark.parametrize(
    "name,value",
    [
        ("max_rows", None),
        ("max_rows", True),
        ("max_rows", float("nan")),
        ("max_rows", 0),
        ("max_rows", 10_001),
        ("max_data_column_after_header", True),
        ("max_data_column_after_header", float("inf")),
        ("max_data_column_after_header", -1),
        ("row_counts_after_header", True),
        ("row_counts_after_header", float("nan")),
    ],
)
def test_invalid_retained_bounds_fail_with_classified_rejection(name: str, value: Any) -> None:
    preview = inspection(workbook_data())
    if name == "max_rows":
        preview[name] = value
    else:
        preview["sheets"][0][name]["1"] = value
    with pytest.raises(ScanRejected):
        worksheet_preview(preview, "Sales", 1)


@pytest.mark.parametrize(
    "invalid_header", [[[], "revenue"], [{}, "revenue"], [None, "revenue"], [1, "revenue"]]
)
def test_malformed_retained_header_types_do_not_raise_unclassified_type_errors(
    invalid_header: list[Any],
) -> None:
    preview = inspection(workbook_data())
    preview["sheets"][0]["sample_rows"][0]["cells"] = invalid_header
    with pytest.raises(ScanRejected):
        worksheet_preview(preview, "Sales", 1)
