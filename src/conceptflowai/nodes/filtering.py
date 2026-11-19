"""Pure table.filter 1.0.0 interpretation, independent of node installation.

The active registry deliberately does not import this module. Row ordinals refer
to the immediate input table, not physical file lines or verified source lineage.
The future artifact broker must establish provenance and authorization itself.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from conceptflowai.nodes.tables import (
    _DECIMAL,
    MAX_FIELD_CHARACTERS,
    MAX_RESULT_INTEGER_DIGITS,
    MAX_RESULT_SCALE,
    TableError,
    _decimal,
    _validate_table,
)
from conceptflowai.workflows.documents import _bounded, _storage_json_size
from conceptflowai.workflows.validation import MAX_DOCUMENT_BYTES

JsonObject = dict[str, Any]
MAX_PREDICATES = 20
MAX_PREDICATE_EVALUATIONS = 200_000
MAX_CONSTANT_CHARACTERS = 80
_COLUMN_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d\u001c\u001d\u001e\u001f\u0020"
    "\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)
_TEXT_OPERATORS = frozenset({"eq", "ne", "contains"})
_DECIMAL_OPERATORS = frozenset({"eq", "ne", "lt", "lte", "gt", "gte"})


@dataclass(frozen=True)
class FilterResult:
    """Detached data and derived counts; no artifact-access or lineage grant."""

    table: JsonObject = field(repr=False)
    input_row_count: int
    matched_row_count: int
    excluded_row_count: int
    retained_row_ordinals: tuple[int, ...] = field(repr=False)


@dataclass(frozen=True)
class _Predicate:
    column: str = field(repr=False)
    domain: str
    operator: str
    constant: str | Decimal = field(repr=False)


@dataclass(frozen=True)
class _BoundPredicate:
    predicate: _Predicate
    column_index: int
    column_type: str


def _constant(value: str) -> Decimal:
    if len(value) > MAX_CONSTANT_CHARACTERS or not _DECIMAL.fullmatch(value):
        raise ValueError
    integer, _, fraction = value.lstrip("+-").partition(".")
    if (
        len(integer.lstrip("0") or "0") > MAX_RESULT_INTEGER_DIGITS
        or len(fraction) > MAX_RESULT_SCALE
    ):
        raise ValueError
    return Decimal(value)


def _configuration(config: Any) -> tuple[str, tuple[_Predicate, ...]]:
    """Validate the inactive contract without depending on unpackaged docs assets."""
    try:
        if (
            not isinstance(config, dict)
            or len(config) != 2
            or set(config) != {"mode", "predicates"}
            or not isinstance(config["mode"], str)
            or config["mode"] not in {"all", "any"}
            or not isinstance(config["predicates"], list)
            or not 1 <= len(config["predicates"]) <= MAX_PREDICATES
        ):
            raise ValueError
        predicates: list[_Predicate] = []
        for predicate in config["predicates"]:
            if (
                not isinstance(predicate, dict)
                or len(predicate) != 4
                or set(predicate) != {"column", "type", "operator", "value"}
                or any(not isinstance(value, str) for value in predicate.values())
                or not 1 <= len(predicate["column"]) <= 200
                or not predicate["column"].strip(_COLUMN_WHITESPACE)
            ):
                raise ValueError
            domain = predicate["type"]
            operator = predicate["operator"]
            value = predicate["value"]
            if domain == "text":
                if operator not in _TEXT_OPERATORS or len(value) > MAX_FIELD_CHARACTERS:
                    raise ValueError
                constant: str | Decimal = value
            elif domain == "decimal" and operator in _DECIMAL_OPERATORS:
                constant = _constant(value)
            else:
                raise ValueError
            predicates.append(_Predicate(predicate["column"], domain, operator, constant))
        _bounded(config)
        if _storage_json_size(config) > MAX_DOCUMENT_BYTES:
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError, InvalidOperation):
        raise TableError("FILTER_CONFIG_INVALID") from None
    return config["mode"], tuple(predicates)


def _bind_columns(
    table: JsonObject, predicates: tuple[_Predicate, ...]
) -> tuple[_BoundPredicate, ...]:
    columns = {column["name"]: index for index, column in enumerate(table["columns"])}
    bound: list[_BoundPredicate] = []
    for predicate in predicates:
        if predicate.column not in columns:
            raise TableError("FILTER_COLUMN_MISSING")
        index = columns[predicate.column]
        column_type = table["columns"][index]["type"]
        if predicate.domain == "text" and column_type != "string":
            raise TableError("FILTER_COLUMN_TYPE_INVALID", column=index + 1)
        bound.append(_BoundPredicate(predicate, index, column_type))
    return tuple(bound)


def _converted_rows(
    table: JsonObject, bound: tuple[_BoundPredicate, ...]
) -> list[list[str | Decimal]]:
    converted: list[list[str | Decimal]] = []
    for number, row in enumerate(table["rows"], start=2):
        values: list[str | Decimal] = []
        for item in bound:
            cell = row[item.column_index]
            if item.predicate.domain == "text":
                value: str | Decimal = cast(str, cell)
            elif item.column_type == "string":
                value = _decimal(cell, row=number, column=item.column_index + 1)
            else:
                value = Decimal(cell)
            values.append(value)
        converted.append(values)
    return converted


def _matches(value: str | Decimal, predicate: _Predicate) -> bool:
    constant = predicate.constant
    if isinstance(constant, str):
        text = cast(str, value)
        if predicate.operator == "contains":
            return constant in text
        return text == constant if predicate.operator == "eq" else text != constant
    number = cast(Decimal, value)
    if predicate.operator == "eq":
        return number == constant
    if predicate.operator == "ne":
        return number != constant
    if predicate.operator == "lt":
        return number < constant
    if predicate.operator == "lte":
        return number <= constant
    if predicate.operator == "gt":
        return number > constant
    return number >= constant


def filter_table(table: JsonObject, config: JsonObject) -> FilterResult:
    """Validate all referenced cells, then select stable rows without coercion.

    Error row numbers count a logical header as row 1, matching other table
    operations. Metadata is copied with a filtered-scope marker; it is not
    verified provenance. No artifact is read, staged, promoted or authorized.
    """
    mode, predicates = _configuration(config)
    table = _validate_table(table)
    bound = _bind_columns(table, predicates)
    if table["row_count"] * len(bound) > MAX_PREDICATE_EVALUATIONS:
        raise TableError("FILTER_WORK_LIMIT_EXCEEDED")
    converted = _converted_rows(table, bound)
    selected: list[int] = []
    for ordinal, values in enumerate(converted, start=1):
        matches = (
            _matches(value, item.predicate) for value, item in zip(values, bound, strict=True)
        )
        if all(matches) if mode == "all" else any(matches):
            selected.append(ordinal)
    filtered = {
        "table_schema_version": table["table_schema_version"],
        "columns": copy.deepcopy(table["columns"]),
        "rows": [list(table["rows"][ordinal - 1]) for ordinal in selected],
        "row_count": len(selected),
        "schema_fingerprint": table["schema_fingerprint"],
        "metadata": copy.deepcopy(table["metadata"]),
    }
    filtered["metadata"]["data_period"] = "filtered_rows"
    _validate_table(filtered)
    return FilterResult(
        filtered,
        table["row_count"],
        len(selected),
        table["row_count"] - len(selected),
        tuple(selected),
    )
