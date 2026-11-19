"""Selected worksheet previews derived from retained bounded samples only."""

from typing import Any

from conceptflowai.artifacts.scan import ScanRejected


def worksheet_preview(
    preview: dict[str, Any], sheet_name: str, header_row: int = 1
) -> dict[str, Any]:
    if type(header_row) is not int or not 1 <= header_row <= 20:
        raise ScanRejected("XLSX_HEADER_ROW_INVALID")
    try:
        return _selected(preview, sheet_name, header_row)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise ScanRejected("XLSX_PREVIEW_INVALID") from None


def _selected(preview: dict[str, Any], sheet_name: str, header_row: int) -> dict[str, Any]:
    sheets = preview["sheets"]
    maximum = preview["max_rows"]
    if (
        not isinstance(sheets, list)
        or len(sheets) > 20
        or any(not isinstance(sheet, dict) for sheet in sheets)
        or type(maximum) is not int
        or not 1 <= maximum <= 10_000
    ):
        raise ValueError
    matches = [sheet for sheet in sheets if sheet.get("name") == sheet_name]
    if preview.get("format") != "xlsx" or len(matches) != 1:
        raise ScanRejected("XLSX_SHEET_NOT_FOUND")
    sheet = matches[0]
    if sheet.get("eligible") is not True:
        raise ScanRejected("XLSX_SHEET_UNSUPPORTED")
    merges = sheet.get("merged_ranges", [])
    if not isinstance(merges, list) or len(merges) > 128:
        raise ValueError
    for merged in merges:
        if (
            not isinstance(merged, dict)
            or any(
                type(merged.get(key)) is not int
                for key in ("min_row", "max_row", "min_column", "max_column")
            )
            or not 1 <= merged["min_row"] <= merged["max_row"] <= 10_020
            or not 1 <= merged["min_column"] <= merged["max_column"] <= 200
        ):
            raise ValueError
        if merged["max_row"] >= header_row:
            raise ScanRejected("XLSX_MERGED_CELLS_UNSUPPORTED")
    samples: dict[int, list[str]] = {}
    retained = sheet["sample_rows"]
    if not isinstance(retained, list) or len(retained) > 20:
        raise ValueError
    for row in retained:
        number, cells = row["row_number"], row["cells"]
        if (
            type(number) is not int
            or not 1 <= number <= 20
            or number in samples
            or not isinstance(cells, list)
            or len(cells) > 200
        ):
            raise ValueError
        if any(not isinstance(cell, str) or len(cell) > 10_000 for cell in cells):
            if number == header_row:
                raise ScanRejected("XLSX_HEADER_INVALID")
            raise ValueError
        samples[number] = cells
    if header_row not in samples:
        raise ScanRejected("XLSX_HEADER_ROW_UNAVAILABLE")
    columns = list(samples[header_row])
    while columns and columns[-1] == "":
        columns.pop()
    if (
        not 1 <= len(columns) <= 200
        or len(set(columns)) != len(columns)
        or any(not name.strip() or len(name) > 200 for name in columns)
    ):
        raise ScanRejected("XLSX_HEADER_INVALID")
    width = sheet["max_data_column_after_header"][str(header_row)]
    if type(width) is not int or not 0 <= width <= 200:
        raise ValueError
    if width > len(columns):
        raise ScanRejected("XLSX_ROW_WIDTH_INVALID")
    count = sheet["row_counts_after_header"][str(header_row)]
    if type(count) is not int or count < 0:
        raise ValueError
    if count > maximum:
        raise ScanRejected("XLSX_ROW_LIMIT_EXCEEDED")
    rows = []
    for number, cells in sorted(samples.items()):
        if number <= header_row or not any(cells):
            continue
        if any(cells[len(columns) :]):
            raise ScanRejected("XLSX_ROW_WIDTH_INVALID")
        rows.append([*cells[: len(columns)], *([""] * max(0, len(columns) - len(cells)))])
    if count < len(rows):
        raise ValueError
    return {
        "format": "xlsx",
        "sheet_name": sheet_name,
        "header_row": header_row,
        "columns": columns,
        "rows": rows,
        "row_count": count,
        "truncated": bool(sheet.get("truncated")) or count > len(rows),
    }
