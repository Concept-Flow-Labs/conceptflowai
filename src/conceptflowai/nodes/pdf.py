"""Fixed, deterministic PDF layout with literal text and embedded trusted fonts.

The renderer uses Canvas text primitives, never Paragraph/HTML markup or image
loaders. Source text cannot introduce links, scripts, file reads or network IO.
Unknown font glyphs and layout overflow fail explicitly rather than losing data.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import UTC, datetime
from functools import cache
from importlib.resources import files
from typing import Any
from uuid import UUID

import reportlab
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from conceptflowai.nodes.selection import validated_selection
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.workflows.documents import _bounded, _storage_json_size

_MAX_ROWS = 1000
_MAX_INLINE_BYTES = 262_144
_MAX_PDF_BYTES = 26_214_400
_MAX_CELL_CHARACTERS = 500
_METADATA_KEYS = {
    "source_file_name",
    "workflow_revision",
    "run_id",
    "run_started_at",
    "source_row_count",
    "currency",
    "data_period",
    "selection",
    "columns",
}
_REGULAR = "ConceptFlowVera"
_BOLD = "ConceptFlowVeraBold"
_REPORT_TITLE = "Workflow report"
_ASSET = files("conceptflowai.nodes").joinpath("assets", "sales_digest_v1.json")


@cache
def _template() -> dict[str, Any]:
    return json.loads(_ASSET.read_text())  # type: ignore[no-any-return]


def renderer_assets() -> dict[str, str]:
    """Hash the installed fixed layout, embedded fonts/license and renderer version."""
    fonts = files("reportlab").joinpath("fonts")
    result = {
        "template:sales_digest_v1": hashlib.sha256(_ASSET.read_bytes()).hexdigest(),
        "font:vera-regular": hashlib.sha256(fonts.joinpath("Vera.ttf").read_bytes()).hexdigest(),
        "font:vera-bold": hashlib.sha256(fonts.joinpath("VeraBd.ttf").read_bytes()).hexdigest(),
        "font-license:vera": hashlib.sha256(
            fonts.joinpath("bitstream-vera-license.txt").read_bytes()
        ).hexdigest(),
        "library:reportlab": hashlib.sha256(reportlab.Version.encode()).hexdigest(),
    }
    return result


@cache
def _fonts() -> tuple[TTFont, TTFont]:
    directory = files("reportlab").joinpath("fonts")
    regular = TTFont(_REGULAR, io.BytesIO(directory.joinpath("Vera.ttf").read_bytes()))
    bold = TTFont(_BOLD, io.BytesIO(directory.joinpath("VeraBd.ttf").read_bytes()))
    pdfmetrics.registerFont(regular)
    pdfmetrics.registerFont(bold)
    return regular, bold


def _text(value: Any, *, maximum: int = _MAX_CELL_CHARACTERS) -> str:
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise KernelError("PDF_INPUT_INVALID")
    text = str(value)
    if len(text) > maximum or any(
        ord(char) < 32 and char not in "\n\r\t" or ord(char) == 127 for char in text
    ):
        raise KernelError("PDF_TEXT_LIMIT_EXCEEDED")
    regular, bold = _fonts()
    if any(
        char not in "\n\r\t"
        and (
            not regular.face.charToGlyph.get(ord(char)) or not bold.face.charToGlyph.get(ord(char))
        )
        for char in text
    ):
        raise KernelError("PDF_TEXT_UNSUPPORTED")
    return text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)


def _wrapped(text: str, width: float, font: str, size: float) -> list[str]:
    """Wrap literal characters without interpreting markup or discarding content."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        current = ""
        for char in paragraph:
            if pdfmetrics.stringWidth(current + char, font, size) > width:
                if not current:
                    raise KernelError("PDF_LAYOUT_LIMIT_EXCEEDED")
                lines.append(current)
                current = char
            else:
                current += char
        lines.append(current)
    return lines


def _metadata(value: dict[str, Any]) -> dict[str, Any]:
    required = {"source_file_name", "workflow_revision", "run_id", "run_started_at"}
    selection: dict[str, Any] | None = None
    try:
        _bounded(value)
        if not isinstance(value, dict) or set(value) - _METADATA_KEYS or not required <= set(value):
            raise ValueError
        if not isinstance(value["source_file_name"], str) or not value["source_file_name"]:
            raise ValueError
        if (
            type(value["workflow_revision"]) is not int
            or not 1 <= value["workflow_revision"] <= 2_147_483_647
        ):
            raise ValueError
        if not isinstance(value["run_id"], str) or str(UUID(value["run_id"])) != value["run_id"]:
            raise ValueError
        instant = datetime.fromisoformat(value["run_started_at"])
        if instant.utcoffset() is None:
            raise ValueError
        runtime_text = instant.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        period = value.get("data_period", "all_rows")
        if period not in {"all_rows", "filtered_rows"}:
            raise ValueError
        if "source_row_count" in value and (
            type(value["source_row_count"]) is not int
            or not 0 <= value["source_row_count"] <= 10_000
        ):
            raise ValueError
        if period == "filtered_rows":
            if "source_row_count" not in value:
                raise ValueError
            selection = validated_selection(value.get("selection"), value["source_row_count"])
        elif "selection" in value:
            raise ValueError
        currency = value.get("currency")
        if currency is not None and (
            not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
        ):
            raise ValueError
    except (TypeError, ValueError, AttributeError, OverflowError):
        raise KernelError("PDF_METADATA_INVALID") from None
    result = dict(value)
    result["source_file_name"] = _text(result["source_file_name"], maximum=200)
    result["run_started_at"] = runtime_text
    result["_pdf_date"] = instant.astimezone(UTC).strftime("D:%Y%m%d%H%M%SZ")
    if selection is not None:
        result["selection"] = selection
    return result


def _columns(metrics: list[dict[str, Any]], metadata: dict[str, Any]) -> list[str]:
    expected = set(metrics[0]) if metrics else set()
    columns = metadata.get("columns", sorted(expected))
    if (
        not isinstance(columns, list)
        or not all(isinstance(name, str) and name for name in columns)
        or len(columns) != len(set(columns))
        or len(columns) > _template()["max_columns"]
        or (metrics and (not columns or set(columns) != expected))
    ):
        raise KernelError("PDF_COLUMNS_INVALID")
    for name in columns:
        _text(name, maximum=200)
    return columns


def render_report(metrics: list[dict[str, Any]], metadata: dict[str, Any]) -> bytes:
    """Render complete metrics using only the installed sales_digest_v1 layout."""
    try:
        _bounded(metrics)
        if (
            not isinstance(metrics, list)
            or len(metrics) > _MAX_ROWS
            or _storage_json_size(metrics) > _MAX_INLINE_BYTES
        ):
            raise ValueError
        if not all(isinstance(row, dict) for row in metrics):
            raise ValueError
        if metrics and any(set(row) != set(metrics[0]) for row in metrics):
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise KernelError("PDF_INPUT_INVALID") from None
    info = _metadata(metadata)
    if info.get("data_period") == "filtered_rows" and (
        not metrics
        or info["selection"]["matched_row_count"] == 0
        or len(metrics) > info["selection"]["matched_row_count"]
    ):
        raise KernelError("PDF_INPUT_INVALID")
    columns = _columns(metrics, info)
    rows = [[_text(row[name]) for name in columns] for row in metrics]
    layout = _template()
    page_width, page_height = landscape(A4)
    margin = float(layout["margin"])
    usable_width = page_width - 2 * margin
    padding = float(layout["cell_padding"])
    size, leading = float(layout["body_font_size"]), float(layout["body_leading"])
    header_size, header_leading = float(layout["header_font_size"]), float(layout["header_leading"])
    colors: dict[str, Color] = {name: HexColor(value) for name, value in layout["colors"].items()}
    column_width = usable_width / max(1, len(columns))
    headings = [_wrapped(name, column_width - 2 * padding, _BOLD, header_size) for name in columns]
    header_lines = max((len(lines) for lines in headings), default=1)
    if header_lines > layout["max_header_lines"]:
        raise KernelError("PDF_LAYOUT_LIMIT_EXCEEDED")
    header_height = header_lines * header_leading + 2 * padding
    top = page_height - 171
    bottom = margin + 19
    stream = io.BytesIO()
    document = Canvas(
        stream,
        pagesize=(page_width, page_height),
        pageCompression=1,
        invariant=1,
        pdfVersion=(1, 4),
    )

    def embedded_date(year: int, month: int, day: int, hour: int, minute: int, second: int) -> str:
        return str(info["_pdf_date"])

    document.setDateFormatter(embedded_date)
    document.setTitle(_REPORT_TITLE)
    document.setAuthor("ConceptFlowAI")
    document.setSubject("Deterministic grouped metrics")
    page_number = 0

    def start_page() -> float:
        nonlocal page_number
        page_number += 1
        if page_number > layout["max_pages"]:
            raise KernelError("PDF_LAYOUT_LIMIT_EXCEEDED")
        document.setFillColor(colors["accent"])
        document.rect(margin, page_height - 45, 36, 3, stroke=0, fill=1)
        document.setFont(_BOLD, 21)
        document.setFillColor(colors["ink"])
        document.drawString(margin, page_height - 77, _REPORT_TITLE)
        document.setFont(_REGULAR, 9)
        document.setFillColor(colors["muted"])
        subtitle = "Deterministic grouped metrics - all rows (no date filter)"
        if info.get("data_period") == "filtered_rows":
            selection = info["selection"]
            subtitle = (
                f"Filtered rows: {selection['matched_row_count']} of "
                f"{selection['input_row_count']}; no temporal filter"
            )
        document.drawString(margin, page_height - 96, subtitle)
        source = _wrapped("Source: " + info["source_file_name"], usable_width, _REGULAR, 9)
        if len(source) > 2:
            raise KernelError("PDF_LAYOUT_LIMIT_EXCEEDED")
        for index, line in enumerate(source):
            document.drawString(margin, page_height - 113 - index * 11, line)
        document.drawString(
            margin,
            page_height - 139,
            f"Workflow revision: {info['workflow_revision']}  |  Run: {info['run_id']}",
        )
        details = f"Run time: {info['run_started_at']}"
        if "source_row_count" in info:
            details += f"  |  Source rows: {info['source_row_count']}"
        details += f"  |  Groups: {len(metrics)}"
        if info.get("currency"):
            details += f"  |  Currency: {info['currency']}"
        document.drawString(margin, page_height - 153, details)
        document.setFillColor(colors["accent"])
        document.rect(margin, top - header_height, usable_width, header_height, stroke=0, fill=1)
        document.setFont(_BOLD, header_size)
        document.setFillColor(colors["white"])
        for col, lines in enumerate(headings):
            for index, line in enumerate(lines):
                document.drawString(
                    margin + col * column_width + padding,
                    top - padding - header_size - index * header_leading,
                    line,
                )
        return top - header_height

    def end_page() -> None:
        document.setStrokeColor(colors["grid"])
        document.line(margin, margin, page_width - margin, margin)
        document.setFillColor(colors["muted"])
        document.setFont(_REGULAR, 8)
        document.drawString(
            margin, margin - 15, "Source values preserved. No AI-generated commentary."
        )
        document.drawRightString(page_width - margin, margin - 15, f"Page {page_number}")
        document.showPage()

    y = start_page()
    if not rows:
        document.setFillColor(colors["ink"])
        document.setFont(_REGULAR, 10)
        document.drawString(margin + padding, y - 28, "No grouped data rows.")
    for row_index, row in enumerate(rows):
        cells = [_wrapped(value, column_width - 2 * padding, _REGULAR, size) for value in row]
        height = max((len(lines) for lines in cells), default=1) * leading + 2 * padding
        if height > top - header_height - bottom:
            raise KernelError("PDF_LAYOUT_LIMIT_EXCEEDED")
        if y - height < bottom:
            end_page()
            y = start_page()
        if row_index % 2 == 0:
            document.setFillColor(colors["tint"])
            document.rect(margin, y - height, usable_width, height, stroke=0, fill=1)
        document.setFillColor(colors["ink"])
        document.setFont(_REGULAR, size)
        for col, lines in enumerate(cells):
            for index, line in enumerate(lines):
                document.drawString(
                    margin + col * column_width + padding,
                    y - padding - size - index * leading,
                    line,
                )
        document.setStrokeColor(colors["grid"])
        document.setLineWidth(0.3)
        document.line(margin, y - height, page_width - margin, y - height)
        y -= height
    end_page()
    document.save()
    result = stream.getvalue()
    if len(result) > _MAX_PDF_BYTES:
        raise KernelError("OUTPUT_LIMIT_EXCEEDED")
    return result
