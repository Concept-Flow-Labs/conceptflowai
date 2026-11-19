"""Bounded, isolated XLSX inspection and explicit worksheet ingestion.

The child is trusted parser code, not an arbitrary-code sandbox. Linux address
limits supplement a parent wall/RSS watchdog; on macOS RSS sampling can briefly
overshoot its termination threshold. Peak-RSS admission prevents accepting that
result. Archive limits apply independently of process limits.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any

from conceptflowai.artifacts.scan import ScanRejected

XLSX_SCAN_POLICY = "xlsx-structural-v1"


@dataclass(frozen=True)
class XlsxLimits:
    max_bytes: int = 26_214_400
    max_rows: int = 10_000
    max_columns: int = 200
    max_field_characters: int = 10_000
    preview_rows: int = 20
    preview_max_bytes: int = 65_536
    max_members: int = 1024
    max_sheets: int = 20
    max_expanded_bytes: int = 104_857_600
    max_member_bytes: int = 33_554_432
    max_shared_strings_bytes: int = 16_777_216
    max_compression_ratio: int = 100
    max_xml_depth: int = 32
    max_xml_nodes: int = 2_000_000
    max_shared_strings: int = 200_000
    max_styles: int = 4096
    max_merged_ranges: int = 128
    timeout_seconds: float = 30
    memory_bytes: int = 536_870_912

    def __post_init__(self) -> None:
        ceilings = {
            "max_bytes": 26_214_400,
            "max_rows": 10_000,
            "max_columns": 200,
            "max_field_characters": 10_000,
            "preview_rows": 20,
            "preview_max_bytes": 65_536,
            "max_members": 1024,
            "max_sheets": 20,
            "max_expanded_bytes": 104_857_600,
            "max_member_bytes": 33_554_432,
            "max_shared_strings_bytes": 16_777_216,
            "max_compression_ratio": 100,
            "max_xml_depth": 32,
            "max_xml_nodes": 2_000_000,
            "max_shared_strings": 200_000,
            "max_styles": 4096,
            "max_merged_ranges": 128,
            "memory_bytes": 536_870_912,
        }
        for name, ceiling in ceilings.items():
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError(f"invalid XLSX limit: {name}")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not 0 < self.timeout_seconds <= 30
        ):
            raise ValueError("invalid XLSX timeout")


@dataclass(frozen=True)
class WorkbookInspection:
    sha256: str
    size_bytes: int
    preview: dict[str, Any] = field(repr=False)
    epoch: str = "1900"
    policy: str = XLSX_SCAN_POLICY


@dataclass(frozen=True)
class WorksheetData:
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...] = field(repr=False)
    metadata: dict[str, Any] = field(repr=False)


def inspect_xlsx(
    data: bytes,
    *,
    expected_size: int,
    expected_sha256: str,
    limits: XlsxLimits | None = None,
) -> WorkbookInspection:
    bounds = limits or XlsxLimits()
    _check_data(data, bounds)
    if len(data) != expected_size:
        raise ScanRejected("UPLOAD_SIZE_MISMATCH")
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ScanRejected("UPLOAD_CHECKSUM_MISMATCH")
    result = _run("inspect", data, bounds)
    return WorkbookInspection(digest, len(data), result["preview"], result["epoch"])


def read_xlsx_sheet(
    data: bytes,
    sheet_name: str,
    limits: XlsxLimits | None = None,
    *,
    header_row: int = 1,
) -> WorksheetData:
    bounds = limits or XlsxLimits()
    _check_data(data, bounds)
    if type(header_row) is not int or not 1 <= header_row <= 20:
        raise ScanRejected("XLSX_HEADER_ROW_INVALID")
    if not isinstance(sheet_name, str) or not sheet_name or len(sheet_name) > 31:
        raise ScanRejected("XLSX_SHEET_SELECTION_INVALID")
    result = _run("read", data, bounds, sheet_name=sheet_name, header_row=header_row)
    return WorksheetData(
        tuple(result["columns"]), tuple(tuple(row) for row in result["rows"]), result["metadata"]
    )


def _check_data(data: bytes, limits: XlsxLimits) -> None:
    if type(data) is not bytes:
        raise TypeError("XLSX input must be bytes")
    if len(data) > limits.max_bytes:
        raise ScanRejected("FILE_TOO_LARGE")


def _run(operation: str, data: bytes, limits: XlsxLimits, **options: Any) -> dict[str, Any]:
    from conceptflowai.artifacts.xlsx_isolation import run_parser

    return run_parser(operation, data, asdict(limits), options)
