"""Maintained openpyxl reader plus narrow exact-value OOXML crosschecks.

This module is imported only inside the credential-scrubbed parser child.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import load_workbook
from openpyxl.cell.read_only import EmptyCell, ReadOnlyCell
from openpyxl.utils.datetime import CALENDAR_MAC_1904

from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.xlsx import XLSX_SCAN_POLICY, XlsxLimits
from conceptflowai.artifacts.xlsx_preflight import (
    MAIN_NS,
    Archive,
    SheetPart,
    coordinate,
    plain_range,
)


@dataclass
class SheetInfo:
    part: SheetPart
    rows: int
    columns: int
    cells: dict[tuple[int, int], tuple[str, str | None]]
    merges: list[dict[str, int]]
    error: str | None = None


def _sheet_info(archive: Archive, part: SheetPart, limits: XlsxLimits) -> SheetInfo:
    root = archive.xml(part.path)
    if root.tag != f"{{{MAIN_NS}}}worksheet":
        raise ScanRejected("XLSX_WORKSHEET_INVALID")
    info = SheetInfo(part, 0, 0, {}, [])
    containers = root.findall(f"{{{MAIN_NS}}}sheetData")
    if len(containers) > 1:
        raise ScanRejected("XLSX_WORKSHEET_INVALID")
    sheet_data = containers[0] if containers else None
    expected_rows = list(sheet_data) if sheet_data is not None else []
    expected_cells = [cell for row in expected_rows for cell in row]
    if (
        list(root.iter(f"{{{MAIN_NS}}}row")) != expected_rows
        or list(root.iter(f"{{{MAIN_NS}}}c")) != expected_cells
    ):
        raise ScanRejected("XLSX_WORKSHEET_INVALID")
    previous_row = 0
    if sheet_data is not None:
        for row in sheet_data:
            if row.tag != f"{{{MAIN_NS}}}row":
                raise ScanRejected("XLSX_WORKSHEET_INVALID")
            try:
                number = int(row.get("r", ""))
            except ValueError:
                raise ScanRejected("XLSX_CELL_COORDINATE_INVALID") from None
            if number <= previous_row:
                raise ScanRejected("XLSX_CELL_COORDINATE_INVALID")
            previous_row = number
            info.rows = number
            if number > limits.max_rows + 20:
                info.error = "XLSX_ROW_LIMIT_EXCEEDED"
                break
            previous_column = 0
            for cell in row:
                if cell.tag != f"{{{MAIN_NS}}}c":
                    raise ScanRejected("XLSX_WORKSHEET_INVALID")
                cell_row, column = coordinate(cell.get("r", ""))
                if cell_row != number or column <= previous_column:
                    raise ScanRejected("XLSX_CELL_COORDINATE_INVALID")
                previous_column = column
                info.columns = max(info.columns, column)
                if column > limits.max_columns:
                    info.error = "XLSX_COLUMN_LIMIT_EXCEEDED"
                    continue
                kind = cell.get("t", "n")
                values = cell.findall(f"{{{MAIN_NS}}}v")
                if len(values) > 1:
                    raise ScanRejected("XLSX_WORKSHEET_INVALID")
                value = values[0].text if values else None
                if (
                    kind == "s"
                    and value is not None
                    and (
                        len(value) > 10
                        or re.fullmatch(r"[0-9]+", value) is None
                        or int(value) >= archive.shared_string_count
                    )
                ):
                    info.error = "XLSX_SHARED_STRING_INDEX_INVALID"
                if kind == "n" and value is not None:
                    try:
                        _decimal(value)
                    except ScanRejected as error:
                        info.error = error.code
                if cell.find(f"{{{MAIN_NS}}}f") is not None:
                    info.error = "XLSX_FORMULA_UNSUPPORTED"
                elif kind == "e":
                    info.error = "XLSX_ERROR_CELL_UNSUPPORTED"
                elif kind not in {"n", "b", "s", "str", "inlineStr", "d"}:
                    info.error = "XLSX_CELL_TYPE_UNSUPPORTED"
                info.cells[(number, column)] = (kind, value)
    merge_containers = root.findall(f"{{{MAIN_NS}}}mergeCells")
    if list(root.iter(f"{{{MAIN_NS}}}mergeCells")) != merge_containers or len(merge_containers) > 1:
        raise ScanRejected("XLSX_WORKSHEET_INVALID")
    merges = merge_containers[0] if merge_containers else None
    if merges is not None:
        for item in merges:
            if len(info.merges) >= limits.max_merged_ranges:
                info.error = "XLSX_MERGED_RANGE_LIMIT_EXCEEDED"
                break
            info.merges.append(plain_range(item.get("ref", "")))
    if not info.rows or not info.columns:
        info.error = info.error or "XLSX_SHEET_EMPTY"
    return info


def _decimal(value: str) -> Decimal:
    # Bound lexemes before Decimal expansion (e.g. 1e999999999).
    if (
        len(value) > 128
        or re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value) is None
    ):
        raise ScanRejected("XLSX_NUMBER_UNSUPPORTED")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ScanRejected("XLSX_NUMBER_UNSUPPORTED") from None
    if not number.is_finite():
        raise ScanRejected("XLSX_NUMBER_UNSUPPORTED")
    exponent = number.as_tuple().exponent
    if not isinstance(exponent, int) or abs(exponent) > 128:
        raise ScanRejected("XLSX_NUMBER_UNSUPPORTED")
    return number


def _number(value: str) -> str:
    number = _decimal(value)
    if number == 0:
        return "0"
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    unsigned = text.lstrip("-")
    integer, _, fraction = unsigned.partition(".")
    if len(integer.lstrip("0")) > 30 or len(fraction) > 12:
        raise ScanRejected("XLSX_NUMBER_UNSUPPORTED")
    return text


def _normalize(
    cell: ReadOnlyCell | EmptyCell,
    raw: tuple[str, str | None] | None,
    epoch: str,
    limits: XlsxLimits,
) -> str:
    if (
        raw is not None
        and raw[0] == "d"
        and raw[1] is not None
        and not re.fullmatch(
            r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?)?|[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?)",
            raw[1],
        )
    ):
        raise ScanRejected("XLSX_DATE_UNSUPPORTED")
    value = cell.value
    if value is None:
        return ""
    if cell.data_type == "f":
        raise ScanRejected("XLSX_FORMULA_UNSUPPORTED")
    if cell.data_type == "e":
        raise ScanRejected("XLSX_ERROR_CELL_UNSUPPORTED")
    if isinstance(value, bool):
        if raw is None or raw[1] not in {"0", "1"}:
            raise ScanRejected("XLSX_CELL_TYPE_UNSUPPORTED")
        result = "true" if value else "false"
    elif isinstance(value, datetime | date | time):
        if isinstance(value, datetime | time) and value.tzinfo is not None:
            raise ScanRejected("XLSX_DATE_UNSUPPORTED")
        if raw is not None and raw[0] == "n" and raw[1] is not None:
            serial = _decimal(raw[1])
            if epoch == "1900" and 60 <= serial < 61:
                raise ScanRejected("XLSX_DATE_SERIAL_60_UNSUPPORTED")
        result = value.isoformat()
    elif isinstance(value, timedelta):
        raise ScanRejected("XLSX_DURATION_UNSUPPORTED")
    elif isinstance(value, int | float):
        if raw is None or raw[0] != "n" or raw[1] is None:
            raise ScanRejected("XLSX_NUMBER_UNSUPPORTED")
        result = _number(raw[1])
    elif isinstance(value, str):
        result = value
    else:
        raise ScanRejected("XLSX_CELL_TYPE_UNSUPPORTED")
    if len(result) > limits.max_field_characters:
        raise ScanRejected("XLSX_FIELD_LIMIT_EXCEEDED")
    if any(ord(char) < 32 and char not in "\t\r\n" or ord(char) == 127 for char in result):
        raise ScanRejected("XLSX_TEXT_UNSUPPORTED")
    return result


def _rows(worksheet: Any, info: SheetInfo, epoch: str, limits: XlsxLimits) -> list[list[str]]:
    worksheet.reset_dimensions()
    rows: list[list[str]] = []
    for row_number, row in enumerate(
        worksheet.iter_rows(min_row=1, max_row=info.rows, max_col=info.columns), start=1
    ):
        rows.append(
            [
                _normalize(cell, info.cells.get((row_number, column)), epoch, limits)
                for column, cell in enumerate(row, start=1)
            ]
        )
    return rows


def _encoded_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def _preview(sheets: list[tuple[SheetInfo, list[list[str]]]], limits: XlsxLimits) -> dict[str, Any]:
    preview: dict[str, Any] = {
        "format": "xlsx",
        "sheets": [],
        "default_sheet": None,
        "max_rows": limits.max_rows,
    }
    for info, rows in sheets:
        suffix_counts = [0] * (len(rows) + 1)
        suffix_widths = [0] * (len(rows) + 1)
        for index in range(len(rows) - 1, -1, -1):
            width = next(
                (column for column in range(len(rows[index]), 0, -1) if rows[index][column - 1]),
                0,
            )
            suffix_counts[index] = suffix_counts[index + 1] + bool(width)
            suffix_widths[index] = max(suffix_widths[index + 1], width)
        summary: dict[str, Any] = {
            "name": info.part.name,
            "visible": info.part.visible,
            "physical_row_count": info.rows,
            "column_count": info.columns,
            "sample_rows": [],
            "truncated": len(rows) > limits.preview_rows,
            "eligible": info.error is None,
            "row_counts_after_header": {
                str(header): suffix_counts[min(header, len(rows))] for header in range(1, 21)
            },
            "max_data_column_after_header": {
                str(header): suffix_widths[min(header, len(rows))] for header in range(1, 21)
            },
        }
        if info.merges:
            summary["merged_ranges"] = info.merges
        if info.error:
            summary["error_code"] = info.error
        preview["sheets"].append(summary)
    visible = [info.part.name for info, _ in sheets if info.error is None and info.part.visible]
    if len(visible) == 1:
        preview["default_sheet"] = visible[0]
    if _encoded_size(preview) > limits.preview_max_bytes:
        raise ScanRejected("XLSX_PREVIEW_LIMIT_EXCEEDED")
    # Fair deterministic round-robin prefix: do not let the first wide sheet
    # prevent every later sheet's header from being offered for selection.
    for number in range(limits.preview_rows):
        for summary, (_, rows) in zip(preview["sheets"], sheets, strict=True):
            if number >= len(rows):
                continue
            samples = summary["sample_rows"]
            if len(samples) != number:
                summary["truncated"] = True
                continue
            samples.append({"row_number": number + 1, "cells": rows[number]})
            if _encoded_size(preview) > limits.preview_max_bytes:
                samples.pop()
                summary["truncated"] = True
    return preview


def _read(
    info: SheetInfo, rows: list[list[str]], data: bytes, epoch: str, header: int, limits: XlsxLimits
) -> dict[str, Any]:
    if info.error:
        raise ScanRejected(info.error)
    if any(item["max_row"] >= header for item in info.merges):
        raise ScanRejected("XLSX_MERGED_CELLS_UNSUPPORTED")
    if header > len(rows):
        raise ScanRejected("XLSX_HEADER_ROW_UNAVAILABLE")
    columns = list(rows[header - 1])
    while columns and columns[-1] == "":
        columns.pop()
    if (
        not columns
        or any(not value.strip() or len(value) > 200 for value in columns)
        or len(set(columns)) != len(columns)
    ):
        raise ScanRejected("XLSX_HEADER_INVALID")
    accepted: list[list[str]] = []
    for row in rows[header:]:
        if not any(row):
            continue
        if any(row[len(columns) :]):
            raise ScanRejected("XLSX_ROW_WIDTH_INVALID")
        accepted.append(row[: len(columns)])
        if len(accepted) > limits.max_rows:
            raise ScanRejected("XLSX_ROW_LIMIT_EXCEEDED")
    result = {
        "columns": columns,
        "rows": accepted,
        "metadata": {
            "source_sha256": hashlib.sha256(data).hexdigest(),
            "source_size_bytes": len(data),
            "sheet_name": info.part.name,
            "header_row": header,
            "row_count": len(accepted),
            "epoch": epoch,
            "normalization": "xlsx-stored-values-v1",
            "scan_policy": XLSX_SCAN_POLICY,
        },
    }
    if _encoded_size(result) > limits.max_bytes:
        raise ScanRejected("XLSX_OUTPUT_LIMIT_EXCEEDED")
    return result


def parse(
    operation: str, data: bytes, raw_limits: dict[str, Any], options: dict[str, Any]
) -> dict[str, Any]:
    limits = XlsxLimits(**raw_limits)
    archive = Archive(data, limits)
    workbook = None
    try:
        workbook = load_workbook(
            io.BytesIO(data),
            read_only=True,
            data_only=False,
            keep_links=False,
            keep_vba=False,
            rich_text=False,
        )
        epoch = "1904" if workbook.epoch == CALENDAR_MAC_1904 else "1900"
        selected = options.get("sheet_name")
        if operation == "read" and selected not in {part.name for part in archive.sheets}:
            raise ScanRejected("XLSX_SHEET_NOT_FOUND")
        sheets: list[tuple[SheetInfo, list[list[str]]]] = []
        for part in archive.sheets:
            if operation == "read" and part.name != selected:
                continue
            info = _sheet_info(archive, part, limits)
            rows: list[list[str]] = []
            if info.error is None:
                try:
                    rows = _rows(workbook[part.name], info, epoch, limits)
                except ScanRejected as error:
                    info.error = error.code
                except (ValueError, TypeError, KeyError, IndexError, OverflowError):
                    info.error = "XLSX_CELL_VALUE_INVALID"
            if operation == "read":
                return _read(info, rows, data, epoch, options["header_row"], limits)
            sheets.append((info, rows))
        return {"preview": _preview(sheets, limits), "epoch": epoch}
    except ScanRejected:
        raise
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, SyntaxError):
        raise ScanRejected("XLSX_WORKBOOK_INVALID") from None
    finally:
        if workbook is not None:
            workbook.close()
        archive.close()
