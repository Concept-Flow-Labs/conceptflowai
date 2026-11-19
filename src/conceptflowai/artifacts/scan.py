"""Bounded CSV structural validation; this is not an antivirus engine."""

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from typing import Any

SCAN_POLICY = "csv-structural-v1"


class ScanRejected(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ScanResult:
    sha256: str
    size_bytes: int
    preview: dict[str, Any]
    policy: str = SCAN_POLICY


def scan_csv(
    data: bytes,
    *,
    expected_size: int,
    expected_sha256: str,
    max_bytes: int = 26_214_400,
    max_rows: int = 10_000,
    max_columns: int = 200,
    max_field_characters: int = 10_000,
    preview_rows: int = 20,
    preview_max_bytes: int = 65_536,
) -> ScanResult:
    if len(data) > max_bytes:
        raise ScanRejected("FILE_TOO_LARGE")
    if len(data) != expected_size:
        raise ScanRejected("UPLOAD_SIZE_MISMATCH")
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ScanRejected("UPLOAD_CHECKSUM_MISMATCH")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ScanRejected("CSV_ENCODING_INVALID") from None
    if not text.strip():
        raise ScanRejected("CSV_EMPTY")
    if any(ord(char) < 32 and char not in "\t\r\n" or ord(char) == 127 for char in text):
        raise ScanRejected("FILE_CONTENT_UNSUPPORTED")
    if text.lstrip().lower().startswith(("<!doctype", "<html", "<svg", "<?xml", "%pdf-")):
        raise ScanRejected("FILE_CONTENT_UNSUPPORTED")
    # This process is a single-purpose worker. Restore the parser's global bound
    # after use so callers cannot accidentally inherit a looser field limit.
    previous = csv.field_size_limit(max_field_characters)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        columns = next(reader, [])
        if (
            not columns
            or any(not column.strip() for column in columns)
            or len(set(columns)) != len(columns)
        ):
            raise ScanRejected("CSV_HEADER_INVALID")
        if len(columns) > max_columns:
            raise ScanRejected("CSV_COLUMN_LIMIT_EXCEEDED")
        rows: list[list[str]] = []
        row_count = 0
        truncated = False
        preview_full = False
        preview: dict[str, Any] = {
            "columns": columns,
            "rows": rows,
            "row_count": 0,
            "truncated": False,
        }
        if len(json.dumps(preview, ensure_ascii=False).encode()) > preview_max_bytes - 64:
            raise ScanRejected("CSV_HEADER_TOO_LARGE")
        for row in reader:
            if not row:  # Empty physical lines are not data rows.
                continue
            row_count += 1
            if row_count > max_rows:
                raise ScanRejected("CSV_ROW_LIMIT_EXCEEDED")
            if len(row) != len(columns):
                raise ScanRejected("CSV_ROW_WIDTH_INVALID")
            if len(rows) < preview_rows and not preview_full:
                candidate = [value[:500] for value in row]
                cell_truncated = any(len(value) > 500 for value in row)
                rows.append(candidate)
                preview["row_count"] = row_count
                preview["truncated"] = truncated or cell_truncated
                if len(json.dumps(preview, ensure_ascii=False).encode()) > preview_max_bytes - 64:
                    rows.pop()
                    truncated = True
                    preview_full = True
                else:
                    truncated |= cell_truncated
            else:
                truncated = True
        preview["row_count"] = row_count
        preview["truncated"] = truncated
        return ScanResult(digest, len(data), preview)
    except csv.Error:
        raise ScanRejected("CSV_MALFORMED") from None
    finally:
        csv.field_size_limit(previous)
