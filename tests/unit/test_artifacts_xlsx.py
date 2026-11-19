from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import time
import warnings
import zipfile
from dataclasses import asdict
from datetime import datetime, timedelta
from datetime import time as daytime
from multiprocessing.connection import Connection
from typing import Any

import psutil
import pytest
from openpyxl import Workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904

from conceptflowai.artifacts import xlsx_isolation
from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.xlsx import XlsxLimits, inspect_xlsx, read_xlsx_sheet
from conceptflowai.artifacts.xlsx_parser import parse
from conceptflowai.artifacts.xlsx_preflight import MAIN_NS


@pytest.fixture
def workbook_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["region", "revenue"])
    sheet.append(["北", 0.1])
    sheet.append(["Süd", -3.2])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _save(workbook: Workbook) -> bytes:
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _zip(parts: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=compression) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    return output.getvalue()


def _changed(data: bytes, part: str, old: bytes, new: bytes) -> bytes:
    parts = _parts(data)
    assert old in parts[part]
    parts[part] = parts[part].replace(old, new)
    return _zip(parts)


def _parse(data: bytes, operation: str = "inspect", **options: Any) -> dict[str, Any]:
    limits = options.pop("limits", XlsxLimits())
    if operation == "read":
        options.setdefault("sheet_name", "Sales")
        options.setdefault("header_row", 1)
    return parse(operation, data, asdict(limits), options)


def _assert_rejected(data: bytes, code: str, **options: Any) -> None:
    with pytest.raises(ScanRejected) as caught:
        _parse(data, **options)
    assert caught.value.code == code


def test_real_spawn_inspection_and_explicit_read(workbook_bytes: bytes) -> None:
    result = inspect_xlsx(
        workbook_bytes,
        expected_size=len(workbook_bytes),
        expected_sha256=hashlib.sha256(workbook_bytes).hexdigest(),
    )
    assert result.policy == "xlsx-structural-v1"
    assert result.epoch == "1900"
    assert result.preview["default_sheet"] == "Sales"
    assert result.preview["sheets"][0]["sample_rows"][1]["cells"] == ["北", "0.1"]
    data = read_xlsx_sheet(workbook_bytes, "Sales")
    assert data.columns == ("region", "revenue")
    assert data.rows == (("北", "0.1"), ("Süd", "-3.2"))
    assert data.metadata["source_sha256"] == result.sha256
    assert "Süd" not in repr(data)
    assert "Süd" not in repr(result)


def test_size_digest_and_input_type_are_checked_before_spawn(workbook_bytes: bytes) -> None:
    for size, checksum, code in (
        (1, "0" * 64, "UPLOAD_SIZE_MISMATCH"),
        (len(workbook_bytes), "0" * 64, "UPLOAD_CHECKSUM_MISMATCH"),
    ):
        with pytest.raises(ScanRejected, match=code):
            inspect_xlsx(workbook_bytes, expected_size=size, expected_sha256=checksum)
    with pytest.raises(ScanRejected, match="FILE_TOO_LARGE"):
        read_xlsx_sheet(workbook_bytes, "Sales", XlsxLimits(max_bytes=1))
    with pytest.raises(TypeError):
        read_xlsx_sheet(bytearray(workbook_bytes), "Sales")  # type: ignore[arg-type]


@pytest.mark.parametrize("header", [0, 21, True, "1"])
def test_invalid_header_selection_is_rejected_without_spawn(
    workbook_bytes: bytes, header: Any
) -> None:
    with pytest.raises(ScanRejected, match="XLSX_HEADER_ROW_INVALID"):
        read_xlsx_sheet(workbook_bytes, "Sales", header_row=header)


@pytest.mark.parametrize(
    "changes",
    [
        {"max_bytes": 0},
        {"max_sheets": 21},
        {"memory_bytes": True},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": 31},
    ],
)
def test_limits_cannot_expand_the_trust_boundary(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        XlsxLimits(**changes)


def test_exact_raw_decimal_lexemes_override_binary_float_conversion(workbook_bytes: bytes) -> None:
    data = _changed(
        workbook_bytes,
        "xl/worksheets/sheet1.xml",
        b"<v>0.1</v>",
        b"<v>12345678901234567890.123456789012</v>",
    )
    assert _parse(data, "read")["rows"][0][1] == "12345678901234567890.123456789012"
    data = _changed(workbook_bytes, "xl/worksheets/sheet1.xml", b"<v>0.1</v>", b"<v>1.2500e-2</v>")
    assert _parse(data, "read")["rows"][0][1] == "0.0125"


@pytest.mark.parametrize(
    "number", [b"1e999999999", b"NaN", b"Infinity", b"1e31", b"0.0000000000001"]
)
def test_unbounded_or_nonfinite_numbers_make_sheet_ineligible(
    workbook_bytes: bytes, number: bytes
) -> None:
    data = _changed(
        workbook_bytes, "xl/worksheets/sheet1.xml", b"<v>0.1</v>", b"<v>" + number + b"</v>"
    )
    try:
        result = _parse(data)
    except ScanRejected as error:
        assert error.code == "XLSX_WORKBOOK_INVALID"
    else:
        assert result["preview"]["sheets"][0]["eligible"] is False
        assert result["preview"]["sheets"][0]["error_code"] == "XLSX_NUMBER_UNSUPPORTED"


def test_boolean_literal_formula_text_and_blank_rows_are_normalized() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["bool", "text"])
    sheet.append([True, "=SUM(1,2)"])
    sheet["B2"].data_type = "s"
    sheet.append([None, None])
    sheet.append([False, "<script>inert</script>"])
    data = _save(workbook)
    result = _parse(data, "read")
    assert result["rows"] == [["true", "=SUM(1,2)"], ["false", "<script>inert</script>"]]
    summary = _parse(data)["preview"]["sheets"][0]
    assert summary["physical_row_count"] == 4
    assert summary["sample_rows"][2] == {"row_number": 3, "cells": ["", ""]}
    assert summary["row_counts_after_header"]["1"] == 2
    assert summary["row_counts_after_header"]["3"] == 1


@pytest.mark.parametrize(
    "formula",
    [
        b"<f>1+1</f><v>2</v>",
        b'<f t="shared" si="0">1+1</f><v>2</v>',
        b'<f t="array" ref="B2:B3">1+1</f><v>2</v>',
        b'<f t="dataTable" ref="B2:B3"/><v>2</v>',
    ],
)
def test_all_real_formula_forms_are_rejected_even_with_cached_values(
    workbook_bytes: bytes, formula: bytes
) -> None:
    data = _changed(workbook_bytes, "xl/worksheets/sheet1.xml", b"<v>0.1</v>", formula)
    summary = _parse(data)["preview"]["sheets"][0]
    assert summary["eligible"] is False
    assert summary["error_code"] == "XLSX_FORMULA_UNSUPPORTED"
    _assert_rejected(data, "XLSX_FORMULA_UNSUPPORTED", operation="read")


def test_error_cells_are_ineligible_but_another_sheet_remains_selectable() -> None:
    workbook = Workbook()
    bad = workbook.active
    assert bad is not None
    bad.title = "Calculations"
    bad.append(["value"])
    bad.append(["#DIV/0!"])
    good = workbook.create_sheet("Sales")
    good.append(["value"])
    good.append([1])
    data = _save(workbook)
    result = _parse(data)
    assert result["preview"]["default_sheet"] == "Sales"
    assert result["preview"]["sheets"][0]["error_code"] == "XLSX_ERROR_CELL_UNSUPPORTED"
    assert _parse(data, "read")["rows"] == [["1"]]


def test_multiple_sheets_require_selection_and_hidden_sheet_is_not_default() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["value"])
    sheet.append([1])
    other = workbook.create_sheet("Other")
    other.append(["value"])
    other.append([2])
    data = _save(workbook)
    assert _parse(data)["preview"]["default_sheet"] is None
    _assert_rejected(data, "XLSX_SHEET_NOT_FOUND", operation="read", sheet_name="missing")
    other.sheet_state = "hidden"
    result = _parse(_save(workbook))
    assert result["preview"]["default_sheet"] == "Sales"
    assert result["preview"]["sheets"][1]["visible"] is False


def test_title_merge_before_header_is_allowed_and_data_merges_are_not() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["Revenue report"])
    sheet.merge_cells("A1:C1")
    sheet.append([None])
    sheet.append(["region", "revenue"])
    sheet.append(["North", 2])
    data = _save(workbook)
    result = _parse(data, "read", header_row=3)
    assert result["columns"] == ["region", "revenue"]
    assert result["rows"] == [["North", "2"]]
    summary = _parse(data)["preview"]["sheets"][0]
    assert summary["merged_ranges"] == [
        {"min_row": 1, "max_row": 1, "min_column": 1, "max_column": 3}
    ]
    _assert_rejected(data, "XLSX_MERGED_CELLS_UNSUPPORTED", operation="read")
    sheet.merge_cells("A4:B4")
    _assert_rejected(
        _save(workbook), "XLSX_MERGED_CELLS_UNSUPPORTED", operation="read", header_row=3
    )


@pytest.mark.parametrize("headers", [["a", "a"], ["a", " "], ["a" * 201], ["", "b"]])
def test_invalid_headers_are_rejected(headers: list[str]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(headers)
    sheet.append(["x"] * len(headers))
    _assert_rejected(_save(workbook), "XLSX_HEADER_INVALID", operation="read")


def test_header20_and_sparse_rows_have_exact_sample_and_counts() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet["A20"] = "value"
    sheet["A25"] = "row"
    data = _save(workbook)
    result = _parse(data, "read", header_row=20)
    assert result["rows"] == [["row"]]
    summary = _parse(data)["preview"]["sheets"][0]
    assert summary["physical_row_count"] == 25
    assert len(summary["sample_rows"]) == 20
    assert summary["sample_rows"][0]["cells"] == [""]
    assert summary["sample_rows"][19]["cells"] == ["value"]
    assert summary["row_counts_after_header"]["20"] == 1
    assert summary["truncated"] is True


def test_later_nonempty_column_beyond_header_is_not_discarded() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["value"])
    sheet.append(["x", "must not disappear"])
    _assert_rejected(_save(workbook), "XLSX_ROW_WIDTH_INVALID", operation="read")


def test_preview_limit_is_total_and_preserves_contiguous_physical_prefix() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["value"])
    sheet.append(["x" * 1000])
    sheet.append(["later"])
    result = _parse(_save(workbook), limits=XlsxLimits(preview_max_bytes=1024))
    preview = result["preview"]
    assert len(json.dumps(preview, ensure_ascii=False).encode()) <= 1024
    assert preview["sheets"][0]["sample_rows"] == [{"row_number": 1, "cells": ["value"]}]
    assert preview["sheets"][0]["truncated"] is True


def test_dates_are_naive_iso_and_follow_workbook_epoch() -> None:
    for epoch in (None, CALENDAR_MAC_1904):
        workbook = Workbook()
        if epoch is not None:
            workbook.epoch = epoch
        sheet = workbook.active
        assert sheet is not None
        sheet.title = "Sales"
        sheet.append(["date", "time"])
        sheet.append([datetime(2024, 2, 29, 10, 11, 12, 345000), daytime(8, 9, 10)])
        result = _parse(_save(workbook), "read")
        assert result["rows"] == [["2024-02-29T10:11:12.345000", "08:09:10"]]
        assert result["metadata"]["epoch"] == ("1904" if epoch else "1900")


def test_fictitious_excel_serial60_is_rejected_but_1904_epoch_is_valid() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["date"])
    sheet.append([60])
    sheet["A2"].number_format = "yyyy-mm-dd"
    _assert_rejected(_save(workbook), "XLSX_DATE_SERIAL_60_UNSUPPORTED", operation="read")
    workbook.epoch = CALENDAR_MAC_1904
    assert _parse(_save(workbook), "read")["rows"] == [["1904-03-01T00:00:00"]]


def test_durations_are_rejected_instead_of_implicitly_becoming_dates() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["duration"])
    sheet.append([timedelta(days=2, hours=3)])
    _assert_rejected(_save(workbook), "XLSX_DURATION_UNSUPPORTED", operation="read")


@pytest.mark.parametrize(
    "path",
    [
        "../escape.xml",
        "/absolute.xml",
        "xl/../escape.xml",
        "xl\\escape.xml",
        "xl/%77orkbook.xml",
        "XL/WORKBOOK.XML",
    ],
)
def test_unsafe_and_colliding_archive_names_are_rejected(workbook_bytes: bytes, path: str) -> None:
    parts = _parts(workbook_bytes)
    parts[path] = b"<root/>"
    _assert_rejected(_zip(parts), "XLSX_ARCHIVE_INVALID")


def test_duplicate_zip_members_and_crc_damage_are_rejected(workbook_bytes: bytes) -> None:
    output = io.BytesIO(workbook_bytes)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(output, "a") as archive:
            archive.writestr("xl/workbook.xml", _parts(workbook_bytes)["xl/workbook.xml"])
    _assert_rejected(output.getvalue(), "XLSX_ARCHIVE_INVALID")
    data = bytearray(_zip(_parts(workbook_bytes), compression=zipfile.ZIP_STORED))
    start = data.index(b"<worksheet")
    data[start] ^= 1
    _assert_rejected(bytes(data), "XLSX_ARCHIVE_INVALID")


@pytest.mark.parametrize(
    "part",
    [
        "xl/vbaProject.bin",
        "xl/activeX/control.bin",
        "xl/embeddings/object.bin",
        "xl/connections.xml",
        "xl/queryTables/query1.xml",
        "xl/externalLinks/externalLink1.xml",
    ],
)
def test_active_content_parts_are_globally_rejected(workbook_bytes: bytes, part: str) -> None:
    parts = _parts(workbook_bytes)
    parts[part] = b"payload"
    _assert_rejected(_zip(parts), "XLSX_ACTIVE_CONTENT_UNSUPPORTED")


def test_renamed_active_content_type_is_also_rejected(workbook_bytes: bytes) -> None:
    parts = _parts(workbook_bytes)
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>",
        (
            b'<Override PartName="/xl/innocent.xml" '
            b'ContentType="application/vnd.ms-office.vbaProject"/></Types>'
        ),
    )
    parts["xl/innocent.xml"] = b"<data/>"
    _assert_rejected(_zip(parts), "XLSX_ACTIVE_CONTENT_UNSUPPORTED")


def test_external_relationships_reject_data_but_inert_hyperlinks_are_allowed(
    workbook_bytes: bytes,
) -> None:
    parts = _parts(workbook_bytes)
    original = parts["xl/_rels/workbook.xml.rels"]
    suffix = (
        b'<Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        b'externalLink" Target="https://private.example/data" TargetMode="External" Id="evil"/>'
    )
    parts["xl/_rels/workbook.xml.rels"] = original.replace(
        b"</Relationships>", suffix + b"</Relationships>"
    )
    _assert_rejected(_zip(parts), "XLSX_ACTIVE_CONTENT_UNSUPPORTED")
    parts["xl/_rels/workbook.xml.rels"] = original.replace(
        b"</Relationships>",
        suffix.replace(b"externalLink", b"hyperlink").replace(b"External", b"EXTERNAL")
        + b"</Relationships>",
    )
    assert _parse(_zip(parts))["preview"]["sheets"][0]["eligible"] is True


def test_internal_relationship_cannot_escape_archive(workbook_bytes: bytes) -> None:
    data = _changed(
        workbook_bytes,
        "xl/_rels/workbook.xml.rels",
        b'Target="/xl/worksheets/sheet1.xml"',
        b'Target="../../private.xml"',
    )
    _assert_rejected(data, "XLSX_RELATIONSHIP_INVALID")


@pytest.mark.parametrize(
    "body",
    [
        b'<!DOCTYPE worksheet [<!ENTITY x "secret">]><worksheet/>',
        b'<!DOCTYPE worksheet SYSTEM "file:///private/secret"><worksheet/>',
    ],
)
def test_dtd_entities_and_external_xml_are_rejected_before_openpyxl(
    workbook_bytes: bytes, body: bytes
) -> None:
    parts = _parts(workbook_bytes)
    parts["xl/worksheets/sheet1.xml"] = body
    _assert_rejected(_zip(parts), "XLSX_XML_INVALID")


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"max_members": 1}, "XLSX_ARCHIVE_LIMIT_EXCEEDED"),
        ({"max_expanded_bytes": 10}, "XLSX_ARCHIVE_LIMIT_EXCEEDED"),
        ({"max_member_bytes": 10}, "XLSX_ARCHIVE_LIMIT_EXCEEDED"),
        ({"max_xml_depth": 2}, "XLSX_XML_LIMIT_EXCEEDED"),
        ({"max_xml_nodes": 2}, "XLSX_XML_LIMIT_EXCEEDED"),
        ({"max_styles": 1}, "XLSX_XML_LIMIT_EXCEEDED"),
    ],
)
def test_archive_and_xml_caps_are_independent(
    workbook_bytes: bytes, changes: dict[str, int], code: str
) -> None:
    _assert_rejected(workbook_bytes, code, limits=XlsxLimits(**changes))


def test_high_compression_ratio_is_rejected(workbook_bytes: bytes) -> None:
    parts = _parts(workbook_bytes)
    parts["docProps/padding.bin"] = b"x" * 100000
    _assert_rejected(_zip(parts), "XLSX_ARCHIVE_LIMIT_EXCEEDED")


def test_untrusted_dimensions_do_not_hide_data(workbook_bytes: bytes) -> None:
    data = _changed(workbook_bytes, "xl/worksheets/sheet1.xml", b'ref="A1:B3"', b'ref="A1:A1"')
    assert _parse(data, "read")["rows"] == [["北", "0.1"], ["Süd", "-3.2"]]


def test_duplicate_or_out_of_order_row_and_cell_coordinates_are_rejected(
    workbook_bytes: bytes,
) -> None:
    for old, new in ((b'r="B2"', b'r="A2"'), (b'<row r="3">', b'<row r="2">')):
        data = _changed(workbook_bytes, "xl/worksheets/sheet1.xml", old, new)
        _assert_rejected(data, "XLSX_CELL_COORDINATE_INVALID")


def test_sparse_huge_coordinates_and_column_limits_make_sheet_ineligible(
    workbook_bytes: bytes,
) -> None:
    data = _changed(
        workbook_bytes, "xl/worksheets/sheet1.xml", b'<row r="3">', b'<row r="1048576">'
    )
    assert _parse(data)["preview"]["sheets"][0]["error_code"] == "XLSX_ROW_LIMIT_EXCEEDED"
    result = _parse(workbook_bytes, limits=XlsxLimits(max_columns=1))
    assert result["preview"]["sheets"][0]["error_code"] == "XLSX_COLUMN_LIMIT_EXCEEDED"


def _stalled_child(connection: Connection, parent_pid: int) -> None:
    del connection, parent_pid
    time.sleep(10)


def _allocating_child(connection: Connection, parent_pid: int) -> None:
    del parent_pid
    connection.recv_bytes()
    connection.recv_bytes()
    allocated = bytearray(200 * 1024 * 1024)
    allocated[0] = 1
    time.sleep(10)


def test_real_parent_deadline_interrupts_blocked_ipc_and_reaps_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = {child.pid for child in multiprocessing.active_children()}
    monkeypatch.setattr(xlsx_isolation, "_child", _stalled_child)
    started = time.monotonic()
    with pytest.raises(ScanRejected, match="XLSX_TIMEOUT"):
        xlsx_isolation.run_parser(
            "inspect", b"x" * 1000000, asdict(XlsxLimits(timeout_seconds=0.2)), {}
        )
    assert time.monotonic() - started < 3
    assert {child.pid for child in multiprocessing.active_children()} == before


def test_real_parent_rss_limit_terminates_allocating_child(monkeypatch: pytest.MonkeyPatch) -> None:
    before = {child.pid for child in multiprocessing.active_children()}
    monkeypatch.setattr(xlsx_isolation, "_child", _allocating_child)
    with pytest.raises(ScanRejected, match="XLSX_MEMORY_LIMIT_EXCEEDED"):
        xlsx_isolation.run_parser(
            "inspect", b"x", asdict(XlsxLimits(memory_bytes=128 * 1024 * 1024)), {}
        )
    assert {child.pid for child in multiprocessing.active_children()} == before


def test_malformed_input_returns_fixed_error_without_raw_content() -> None:
    secret = b"private account number no parser body in diagnostics"
    with pytest.raises(ScanRejected) as caught:
        inspect_xlsx(
            secret, expected_size=len(secret), expected_sha256=hashlib.sha256(secret).hexdigest()
        )
    assert caught.value.code == "XLSX_ARCHIVE_INVALID"
    assert "private" not in str(caught.value)


def test_explicit_safe_zip_directories_are_accepted(workbook_bytes: bytes) -> None:
    parts = _parts(workbook_bytes)
    parts["xl/"] = b""
    assert _parse(_zip(parts))["preview"]["default_sheet"] == "Sales"


def test_content_type_selected_xml_is_preflighted_even_with_binary_extension(
    workbook_bytes: bytes,
) -> None:
    parts = _parts(workbook_bytes)
    parts["hidden.data"] = b'<!DOCTYPE sst [<!ENTITY x "unsafe">]><sst/>'
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>",
        b'<Override PartName="/hidden.data" '
        b'ContentType="application/vnd.openxmlformats-officedocument.'
        b'spreadsheetml.sharedStrings+xml"/></Types>',
    )
    _assert_rejected(_zip(parts), "XLSX_XML_INVALID")


def test_second_template_workbook_part_cannot_override_xlsx_admission(
    workbook_bytes: bytes,
) -> None:
    parts = _parts(workbook_bytes)
    parts["xl/alternative.xml"] = parts["xl/workbook.xml"]
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>",
        b'<Override PartName="/xl/alternative.xml" '
        b'ContentType="application/vnd.openxmlformats-officedocument.'
        b'spreadsheetml.template.main+xml"/></Types>',
    )
    _assert_rejected(_zip(parts), "XLSX_CONTENT_TYPE_UNSUPPORTED")


def test_iso_dates_are_accepted_without_timezone_guessing() -> None:
    workbook = Workbook()
    workbook.iso_dates = True
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["when"])
    sheet.append([datetime(2024, 2, 29, 10, 11, 12, 345000)])
    data = _save(workbook)
    assert _parse(data, "read")["rows"] == [["2024-02-29T10:11:12.345000"]]
    for suffix in (b"Z", b"+01:00", b"-03:30"):
        changed = _changed(
            data,
            "xl/worksheets/sheet1.xml",
            b"2024-02-29T10:11:12.345",
            b"2024-02-29T10:11:12.345" + suffix,
        )
        _assert_rejected(changed, "XLSX_DATE_UNSUPPORTED", operation="read")


def test_selected_row_and_cell_field_limits_are_enforced(workbook_bytes: bytes) -> None:
    _assert_rejected(
        workbook_bytes, "XLSX_ROW_LIMIT_EXCEEDED", operation="read", limits=XlsxLimits(max_rows=1)
    )
    _assert_rejected(
        workbook_bytes,
        "XLSX_FIELD_LIMIT_EXCEEDED",
        operation="read",
        limits=XlsxLimits(max_field_characters=3),
    )


def test_unused_oversized_shared_string_table_is_globally_bounded(workbook_bytes: bytes) -> None:
    parts = _parts(workbook_bytes)
    parts["shared.data"] = (
        f'<sst xmlns="{MAIN_NS}"><si><t>one</t></si><si><t>two</t></si></sst>'.encode()
    )
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>",
        b'<Override PartName="/shared.data" '
        b'ContentType="application/vnd.openxmlformats-officedocument.'
        b'spreadsheetml.sharedStrings+xml"/></Types>',
    )
    data = _zip(parts)
    _assert_rejected(data, "XLSX_XML_LIMIT_EXCEEDED", limits=XlsxLimits(max_shared_strings=1))
    _assert_rejected(
        data, "XLSX_ARCHIVE_LIMIT_EXCEEDED", limits=XlsxLimits(max_shared_strings_bytes=1)
    )


def test_rss_monitor_failure_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(pid: int) -> Any:
        raise psutil.AccessDenied(pid)

    monkeypatch.setattr(psutil, "Process", denied)
    with pytest.raises(ScanRejected, match="XLSX_RESOURCE_MONITOR_FAILED"):
        xlsx_isolation.run_parser("inspect", b"invalid", asdict(XlsxLimits()), {})


def test_peak_rss_guard_catches_a_spike_missed_by_parent_sampling(
    workbook_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    class MissedPeak:
        def __init__(self, pid: int) -> None:
            self.pid = pid

        def memory_info(self) -> Any:
            return type("Memory", (), {"rss": 1})()

    monkeypatch.setattr(psutil, "Process", MissedPeak)
    with pytest.raises(ScanRejected, match="XLSX_MEMORY_LIMIT_EXCEEDED"):
        # The independently measured child peak includes its real base RSS.
        xlsx_isolation.run_parser("inspect", workbook_bytes, asdict(XlsxLimits(memory_bytes=1)), {})


def test_rows_outside_single_sheet_data_cannot_bypass_coordinate_checks(
    workbook_bytes: bytes,
) -> None:
    for extra in (
        (
            b'<sheetData><row r="2"><c r="A2" t="inlineStr">'
            b"<is><t>hidden</t></is></c></row></sheetData>"
        ),
        b'<extLst><row r="2"><c r="A2" t="inlineStr"><is><t>hidden</t></is></c></row></extLst>',
    ):
        data = _changed(
            workbook_bytes, "xl/worksheets/sheet1.xml", b"</worksheet>", extra + b"</worksheet>"
        )
        _assert_rejected(data, "XLSX_WORKSHEET_INVALID")


def test_duplicate_merge_containers_cannot_hide_data_merge(workbook_bytes: bytes) -> None:
    data = _changed(
        workbook_bytes,
        "xl/worksheets/sheet1.xml",
        b"</worksheet>",
        b'<mergeCells/><mergeCells><mergeCell ref="A2:B2"/></mergeCells></worksheet>',
    )
    _assert_rejected(data, "XLSX_WORKSHEET_INVALID")


@pytest.mark.parametrize("kind", ["macrosheet", "intlmacrosheet", "dialogsheet"])
def test_aliased_unreferenced_macro_and_dialog_parts_are_globally_rejected(
    workbook_bytes: bytes, kind: str
) -> None:
    parts = _parts(workbook_bytes)
    parts["xl/innocent.bin"] = parts["xl/worksheets/sheet1.xml"]
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>",
        (
            '<Override PartName="/xl/innocent.bin" '
            f'ContentType="application/vnd.ms-excel.{kind}+xml"/></Types>'
        ).encode(),
    )
    _assert_rejected(_zip(parts), "XLSX_ACTIVE_CONTENT_UNSUPPORTED")


@pytest.mark.parametrize("index", ["-1", "1", "+0", "0.0", "999999999999999999999999999999"])
def test_shared_string_indices_are_explicitly_bounded_and_nonnegative(
    workbook_bytes: bytes, index: str
) -> None:
    parts = _parts(workbook_bytes)
    parts["xl/sharedStrings.xml"] = f'<sst xmlns="{MAIN_NS}"><si><t>region</t></si></sst>'.encode()
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>",
        b'<Override PartName="/xl/sharedStrings.xml" '
        b'ContentType="application/vnd.openxmlformats-officedocument.'
        b'spreadsheetml.sharedStrings+xml"/></Types>',
    )
    parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace(
        b"</Relationships>",
        b'<Relationship Id="strings" '
        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        b'Target="/xl/sharedStrings.xml"/></Relationships>',
    )
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
        b'<c r="A1" t="inlineStr"><is><t>region</t></is></c>',
        f'<c r="A1" t="s"><v>{index}</v></c>'.encode(),
    )
    data = _zip(parts)
    _assert_rejected(data, "XLSX_SHARED_STRING_INDEX_INVALID", operation="read")
    assert _parse(data)["preview"]["sheets"][0]["error_code"] == "XLSX_SHARED_STRING_INDEX_INVALID"
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
        f'<c r="A1" t="s"><v>{index}</v></c>'.encode(), b'<c r="A1" t="s"><v>0</v></c>'
    )
    assert _parse(_zip(parts), "read")["columns"] == ["region", "revenue"]


def test_complete_preview_constraints_include_late_width_and_effective_row_cap() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["a", "b"])
    sheet.append(["value", "other"])
    sheet["C25"] = "late unheaded value"
    data = _save(workbook)
    preview = _parse(data, limits=XlsxLimits(max_rows=5))["preview"]
    summary = preview["sheets"][0]
    assert preview["max_rows"] == 5
    assert summary["max_data_column_after_header"]["1"] == 3
    assert summary["max_data_column_after_header"]["20"] == 3
    assert summary["row_counts_after_header"]["1"] == 2
    assert len(summary["sample_rows"]) == 20
    _assert_rejected(data, "XLSX_ROW_WIDTH_INVALID", operation="read")
    sheet["C25"] = None
    for row in range(2, 8):
        sheet.cell(row, 1, "row")
    data = _save(workbook)
    preview = _parse(data, limits=XlsxLimits(max_rows=5))["preview"]
    assert preview["max_rows"] == 5
    assert preview["sheets"][0]["row_counts_after_header"]["1"] == 6
    _assert_rejected(
        data, "XLSX_ROW_LIMIT_EXCEEDED", operation="read", limits=XlsxLimits(max_rows=5)
    )
