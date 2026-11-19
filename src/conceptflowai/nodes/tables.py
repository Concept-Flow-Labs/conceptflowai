"""Bounded string-table CSV parsing and exact base-ten grouped calculations.

The CSV profile is UTF-8 comma CSV with a first-row header. It never infers
numeric/date/currency values. Metric configuration explicitly selects decimal
conversion: signed ASCII digits with an optional fractional part, at most 30
integer digits and 12 input fractional digits. Averages must have a finite exact
decimal representation; repeating averages fail rather than silently round.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from decimal import Decimal, Inexact, InvalidOperation, localcontext
from typing import Any, Literal

from jsonschema import Draft202012Validator

from conceptflowai.artifacts.scan import ScanRejected, scan_csv
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.workflows.documents import (
    _bounded,
    _storage_json_size,
    canonical_hash,
    canonical_json,
)
from conceptflowai.workflows.validation import node_manifests

JsonObject = dict[str, Any]
TABLE_MEDIA_TYPE = "application/vnd.conceptflowai.table+json"
TABLE_SCHEMA_VERSION = "1.0"
MAX_TABLE_BYTES = 26_214_400
MAX_ROWS = 10_000
MAX_COLUMNS = 200
MAX_FIELD_CHARACTERS = 10_000
MAX_DECIMAL_INTEGER_DIGITS = 30
MAX_DECIMAL_SCALE = 12
MAX_RESULT_SCALE = 25
MAX_RESULT_INTEGER_DIGITS = 40
DECIMAL_PRECISION = 80
_DECIMAL = re.compile(r"^[+-]?[0-9]+(?:\.[0-9]+)?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


class TableError(KernelError):
    """Safe fixed code and optional numeric location, never a private cell value."""

    def __init__(self, code: str, *, row: int | None = None, column: int | None = None) -> None:
        super().__init__(
            code,
            details={
                key: value
                for key, value in {"row": row, "column": column}.items()
                if value is not None
            },
        )
        self.row, self.column = row, column


def _schema_fingerprint(columns: list[JsonObject]) -> str:
    return canonical_hash(columns)


def _table(columns: list[JsonObject], rows: list[list[Any]], metadata: JsonObject) -> JsonObject:
    result: JsonObject = {
        "table_schema_version": TABLE_SCHEMA_VERSION,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "schema_fingerprint": _schema_fingerprint(columns),
        "metadata": metadata,
    }
    serialize_table(result)
    return result


def parse_csv(data: bytes, required_columns: list[str], max_rows: int) -> JsonObject:
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
        raise TableError("CSV_ROW_LIMIT_INVALID")
    if (
        not required_columns
        or len(required_columns) > 100
        or any(not isinstance(name, str) or not 1 <= len(name) <= 200 for name in required_columns)
        or len(set(required_columns)) != len(required_columns)
    ):
        raise TableError("CSV_REQUIRED_COLUMNS_INVALID")
    try:
        result = scan_csv(
            data,
            expected_size=len(data),
            expected_sha256=hashlib.sha256(data).hexdigest(),
            max_rows=max_rows,
            max_columns=MAX_COLUMNS,
            max_field_characters=MAX_FIELD_CHARACTERS,
        )
    except ScanRejected as error:
        raise TableError(error.code) from None
    # The same strict dialect/parser bounds are used after the structural scan.
    # Scan first so invalid content beyond any preview cannot become table data.
    previous = csv.field_size_limit(MAX_FIELD_CHARACTERS)
    try:
        reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        names = next(reader)
        if any(len(name) > 200 for name in names):
            raise TableError("CSV_HEADER_INVALID")
        if not set(required_columns).issubset(names):
            raise TableError("CSV_REQUIRED_COLUMN_MISSING")
        rows: list[list[Any]] = [row for row in reader if row]
    except (csv.Error, UnicodeDecodeError, StopIteration):
        raise TableError("CSV_MALFORMED") from None
    finally:
        csv.field_size_limit(previous)
    columns = [{"name": name, "type": "string", "nullable": False} for name in names]
    return _table(
        columns,
        rows,
        {
            "source_sha256": result.sha256,
            "source_size_bytes": result.size_bytes,
            "source_row_count": len(rows),
            "data_period": "all_rows",
        },
    )


def parse_xlsx(
    data: bytes,
    required_columns: list[str],
    max_rows: int,
    sheet_name: str,
    header_row: int,
) -> JsonObject:
    from conceptflowai.artifacts.xlsx import XlsxLimits, read_xlsx_sheet

    try:
        result = read_xlsx_sheet(
            data,
            sheet_name,
            XlsxLimits(max_rows=max_rows),
            header_row=header_row,
        )
    except ScanRejected as error:
        raise TableError(error.code) from None
    if not set(required_columns).issubset(result.columns):
        raise TableError("XLSX_REQUIRED_COLUMN_MISSING")
    rows: list[list[Any]] = [list(row) for row in result.rows]
    return _table(
        [{"name": name, "type": "string", "nullable": False} for name in result.columns],
        rows,
        {
            **result.metadata,
            "source_row_count": len(rows),
            "data_period": "all_rows",
            "source_format": "xlsx",
        },
    )


def _decimal(value: str, *, row: int, column: int) -> Decimal:
    if not _DECIMAL.fullmatch(value):
        raise TableError("DECIMAL_VALUE_INVALID", row=row, column=column)
    integer, _, fraction = value.lstrip("+-").partition(".")
    if (
        len(integer.lstrip("0") or "0") > MAX_DECIMAL_INTEGER_DIGITS
        or len(fraction) > MAX_DECIMAL_SCALE
    ):
        raise TableError("DECIMAL_VALUE_LIMIT_EXCEEDED", row=row, column=column)
    return Decimal(value)


def _validate_table(value: Any) -> JsonObject:
    try:
        _bounded(value)
        if (
            not isinstance(value, dict)
            or set(value)
            != {
                "table_schema_version",
                "columns",
                "rows",
                "row_count",
                "schema_fingerprint",
                "metadata",
            }
            or value["table_schema_version"] != TABLE_SCHEMA_VERSION
            or not isinstance(value["columns"], list)
            or not 1 <= len(value["columns"]) <= MAX_COLUMNS
            or not isinstance(value["rows"], list)
            or len(value["rows"]) > MAX_ROWS
            or type(value["row_count"]) is not int
            or value["row_count"] != len(value["rows"])
            or not isinstance(value["metadata"], dict)
        ):
            raise ValueError
        names: list[str] = []
        for column in value["columns"]:
            if (
                not isinstance(column, dict)
                or not {"name", "type", "nullable"}.issubset(column)
                or set(column) - {"name", "type", "nullable", "scale"}
                or not isinstance(column["name"], str)
                or not 1 <= len(column["name"]) <= 200
                or not column["name"].strip()
                or column["nullable"] is not False
                or column["type"] not in {"string", "decimal", "integer"}
                or (
                    column["type"] == "decimal"
                    and (
                        type(column.get("scale")) is not int
                        or not 0 <= column["scale"] <= MAX_RESULT_SCALE
                    )
                )
                or (column["type"] != "decimal" and "scale" in column)
            ):
                raise ValueError
            names.append(column["name"])
        if len(set(names)) != len(names):
            raise ValueError
        if not isinstance(value["schema_fingerprint"], str) or not _SHA256.fullmatch(
            value["schema_fingerprint"]
        ):
            raise ValueError
        if value["schema_fingerprint"] != _schema_fingerprint(value["columns"]):
            raise ValueError
        for row in value["rows"]:
            if not isinstance(row, list) or len(row) != len(names):
                raise ValueError
            for column, cell in zip(value["columns"], row, strict=True):
                if column["type"] == "integer":
                    if type(cell) is not int or not 0 <= cell <= MAX_ROWS:
                        raise ValueError
                elif not isinstance(cell, str) or len(cell) > MAX_FIELD_CHARACTERS:
                    raise ValueError
                elif column["type"] == "decimal":
                    if not _DECIMAL.fullmatch(cell):
                        raise ValueError
                    _, _, fraction = cell.lstrip("+-").partition(".")
                    integer = cell.lstrip("+-").partition(".")[0]
                    if (
                        len(fraction) != column["scale"]
                        or len(integer.lstrip("0") or "0") > MAX_RESULT_INTEGER_DIGITS
                        or len(cell) > 80
                    ):
                        raise ValueError
        if len(canonical_json(value)) > MAX_TABLE_BYTES:
            raise TableError("TABLE_LIMIT_EXCEEDED")
    except TableError:
        raise
    except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
        raise TableError("TABLE_PROFILE_INVALID") from None
    return value


def serialize_table(table: JsonObject) -> bytes:
    return canonical_json(_validate_table(table))


def _unique_object(pairs: list[tuple[str, Any]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError


def deserialize_table(data: bytes) -> JsonObject:
    if len(data) > MAX_TABLE_BYTES:
        raise TableError("TABLE_LIMIT_EXCEEDED")
    try:
        document = json.loads(
            data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
    except (ValueError, TypeError, RecursionError):
        raise TableError("TABLE_PROFILE_INVALID") from None
    return copy.deepcopy(_validate_table(document))


@dataclass
class _Group:
    row_count: int
    values: list[Decimal | int | None]


def _text(value: Decimal, scale: int) -> str:
    if value == 0:
        value = abs(value)
    return format(value.quantize(Decimal(1).scaleb(-scale)), "f")


def aggregate_table(
    table: JsonObject, config: JsonObject, inline_max_bytes: int = 262_144
) -> tuple[JsonObject, list[JsonObject]]:
    return _aggregate_table(table, config, inline_max_bytes, type_version="1.0.0")


def aggregate_table_v1_1(
    table: JsonObject, config: JsonObject, inline_max_bytes: int = 262_144
) -> tuple[JsonObject, list[JsonObject]]:
    """Explicit global totals and nonempty counts, preserving strict legacy count."""
    return _aggregate_table(table, config, inline_max_bytes, type_version="1.1.0")


def _aggregate_table(
    table: JsonObject,
    config: JsonObject,
    inline_max_bytes: int,
    *,
    type_version: Literal["1.0.0", "1.1.0"],
) -> tuple[JsonObject, list[JsonObject]]:
    table = _validate_table(table)
    if type(inline_max_bytes) is not int or not 1 <= inline_max_bytes <= 262_144:
        raise TableError("INLINE_LIMIT_INVALID")
    schema = node_manifests()["table.aggregate", type_version]["config_schema"]
    if not Draft202012Validator(schema).is_valid(config):
        raise TableError("AGGREGATE_CONFIG_INVALID")
    names = [column["name"] for column in table["columns"]]
    group_by: list[str] = config["group_by"]
    metrics: list[JsonObject] = config["metrics"]
    outputs = [metric["output"] for metric in metrics]
    if (
        len(set(outputs)) != len(outputs)
        or set(outputs).intersection(group_by)
        or not set(group_by).issubset(names)
        or any(metric["column"] not in names for metric in metrics)
    ):
        raise TableError("AGGREGATE_COLUMN_INVALID")
    if not table["rows"]:
        raise TableError("TABLE_EMPTY")
    indexes = {name: index for index, name in enumerate(names)}
    currency: str | None = None
    if "currency" in indexes:
        currencies = {row[indexes["currency"]] for row in table["rows"]}
        if any(not isinstance(code, str) or not _CURRENCY.fullmatch(code) for code in currencies):
            raise TableError("CURRENCY_VALUE_INVALID")
        if len(currencies) > 1 and "currency" not in group_by:
            raise TableError("MIXED_CURRENCIES")
        currency = next(iter(currencies)) if len(currencies) == 1 else None
    groups: dict[tuple[str | int, ...], _Group] = {}
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        context.traps[Inexact] = True
        context.traps[InvalidOperation] = True
        try:
            for number, row in enumerate(table["rows"], start=2):
                key = tuple(row[indexes[name]] for name in group_by)
                if any(isinstance(value, str) and not value.strip() for value in key):
                    raise TableError("GROUP_VALUE_INVALID", row=number)
                group = groups.get(key)
                if group is None:
                    if len(groups) >= config["max_output_rows"]:
                        raise TableError("OUTPUT_ROW_LIMIT_EXCEEDED")
                    group = _Group(
                        0,
                        [
                            0 if metric["operation"] in {"count", "count_nonempty"} else None
                            for metric in metrics
                        ],
                    )
                    groups[key] = group
                group.row_count += 1
                for index, metric in enumerate(metrics):
                    column_index = indexes[metric["column"]]
                    cell = row[column_index]
                    operation = metric["operation"]
                    if operation == "count_nonempty" and isinstance(cell, str) and not cell.strip():
                        continue
                    if cell is None or isinstance(cell, str) and not cell.strip():
                        raise TableError(
                            "METRIC_VALUE_MISSING", row=number, column=column_index + 1
                        )
                    previous = group.values[index]
                    if operation in {"count", "count_nonempty"}:
                        group.values[index] = int(previous or 0) + 1
                        continue
                    column_type = table["columns"][column_index]["type"]
                    value = (
                        _decimal(cell, row=number, column=column_index + 1)
                        if column_type == "string"
                        else Decimal(cell)
                    )
                    if operation in {"sum", "average"}:
                        group.values[index] = (
                            previous if previous is not None else Decimal(0)
                        ) + value
                    elif operation == "min":
                        group.values[index] = value if previous is None else min(previous, value)
                    elif operation == "max":
                        group.values[index] = value if previous is None else max(previous, value)
            ordered = sorted(groups)
            result_rows: list[list[Any]] = []
            for key in ordered:
                group = groups[key]
                values: list[Any] = list(key)
                for metric, result_value in zip(metrics, group.values, strict=True):
                    if metric["operation"] == "average":
                        try:
                            result_value = Decimal(
                                result_value if result_value is not None else 0
                            ) / Decimal(group.row_count)
                        except Inexact:
                            raise TableError("DECIMAL_AVERAGE_INEXACT") from None
                    values.append(result_value)
                result_rows.append(values)
            columns = [copy.deepcopy(table["columns"][indexes[name]]) for name in group_by]
            for offset, metric in enumerate(metrics, start=len(group_by)):
                if metric["operation"] in {"count", "count_nonempty"}:
                    columns.append({"name": metric["output"], "type": "integer", "nullable": False})
                else:
                    scale = max(max(0, -row[offset].as_tuple().exponent) for row in result_rows)
                    if scale > MAX_RESULT_SCALE:
                        raise TableError("DECIMAL_RESULT_LIMIT_EXCEEDED")
                    columns.append(
                        {
                            "name": metric["output"],
                            "type": "decimal",
                            "nullable": False,
                            "scale": scale,
                        }
                    )
                    for row in result_rows:
                        if row[offset].adjusted() >= MAX_RESULT_INTEGER_DIGITS:
                            raise TableError("DECIMAL_RESULT_LIMIT_EXCEEDED")
                        row[offset] = _text(row[offset], scale)
        except (Inexact, InvalidOperation, OverflowError):
            raise TableError("DECIMAL_RESULT_LIMIT_EXCEEDED") from None
    metadata = copy.deepcopy(table["metadata"])
    metadata.update(
        input_row_count=table["row_count"],
        group_by=list(group_by),
        decimal_policy="exact-base10-v1",
    )
    if currency is not None:
        metadata["currency"] = currency
    result = _table(columns, result_rows, metadata)
    records = [
        dict(zip([column["name"] for column in columns], row, strict=True)) for row in result_rows
    ]
    # The complete node output includes a UUID reference plus this array. Reserve
    # room for that reference and enclosing object rather than testing array only.
    if _storage_json_size({"table_artifact": "0" * 36, "metrics": records}) > inline_max_bytes:
        raise TableError("OUTPUT_LIMIT_EXCEEDED")
    return result, records


def table_preview(table: JsonObject, max_rows: int = 20, max_bytes: int = 65_536) -> JsonObject:
    table = _validate_table(table)
    if (
        type(max_rows) is not int
        or not 0 <= max_rows <= 100
        or type(max_bytes) is not int
        or not 256 <= max_bytes <= 262144
    ):
        raise TableError("PREVIEW_LIMIT_INVALID")
    preview: JsonObject = {
        "columns": copy.deepcopy(table["columns"]),
        "rows": [],
        "row_count": table["row_count"],
        "truncated": False,
        "schema_fingerprint": table["schema_fingerprint"],
    }
    if len(canonical_json(preview)) > max_bytes:
        raise TableError("TABLE_HEADER_LIMIT_EXCEEDED")
    for row in table["rows"][:max_rows]:
        candidate = [value[:500] if isinstance(value, str) else value for value in row]
        preview["rows"].append(candidate)
        if len(canonical_json(preview)) > max_bytes:
            preview["rows"].pop()
            break
        if candidate != row:
            preview["truncated"] = True
    preview["truncated"] = preview["truncated"] or len(preview["rows"]) < table["row_count"]
    return preview
