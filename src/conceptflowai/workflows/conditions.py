"""Bounded, typed condition contracts and a pure interpreter without code evaluation."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

JsonObject = dict[str, Any]
SchemaResolver = Callable[[JsonObject, str, bool], JsonObject | None]
ConditionIssue = tuple[str, str, str]
MAX_CONDITION_DEPTH = 8
MAX_CONDITION_NODES = 100
MAX_SAFE_INTEGER = 9_007_199_254_740_991
MISSING = object()
_COMPARISONS = {"eq", "ne", "lt", "lte", "gt", "gte", "contains"}


class ConditionError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if type(value) in {int, float}:
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "invalid"


def _safe_numbers(value: Any, depth: int = 0) -> bool:
    if depth > 32:
        return False
    if type(value) in {int, float}:
        return abs(value) <= MAX_SAFE_INTEGER and (type(value) is int or math.isfinite(value))
    if value is None or type(value) in {str, bool}:
        return True
    if type(value) is list:
        return all(_safe_numbers(child, depth + 1) for child in value)
    if type(value) is dict:
        return all(
            type(key) is str and _safe_numbers(child, depth + 1) for key, child in value.items()
        )
    return False


def _compatible(left: JsonObject, right: JsonObject) -> bool:
    a, b = left.get("type"), right.get("type")
    if a in {"integer", "number"} and b in {"integer", "number"}:
        return True
    if a != b or a is None:
        return False
    if a == "array":
        return _compatible(left.get("items", {}), right.get("items", {}))
    return True


def _common_schema(schemas: list[JsonObject]) -> JsonObject:
    if not schemas:
        return {}
    if all(schema.get("type") in {"integer", "number"} for schema in schemas):
        return {"type": "number" if any(s["type"] == "number" for s in schemas) else "integer"}
    if all(schema.get("type") == "array" for schema in schemas):
        return {"type": "array", "items": _common_schema([s.get("items", {}) for s in schemas])}
    return schemas[0] if all(schema == schemas[0] for schema in schemas) else {}


def literal_schema(value: Any) -> JsonObject:
    """Describe only JSON types; bounds/values do not coerce a condition operand."""
    kind = _kind(value)
    if kind == "number" and type(value) is int:
        return {"type": "integer"}
    if kind == "array":
        return {"type": "array", "items": _common_schema([literal_schema(item) for item in value])}
    return {"type": kind}


def _binding_shape(value: JsonObject) -> bool:
    source = value.get("source")
    fields = {
        "literal": {"source", "value"},
        "input": {"source", "pointer"},
        "node": {"source", "node_id", "pointer"},
        "system": {"source", "key"},
        "iteration": {"source", "pointer"},
    }
    if not isinstance(source, str) or source not in fields:
        return False
    expected = fields[source]
    if "optional" in value or "default" in value:
        if source not in {"input", "node"} or value.get("optional") is not True:
            return False
        expected = expected | {"optional", "default"}
    if set(value) != expected:
        return False
    if "pointer" in expected and (
        not isinstance(value["pointer"], str)
        or len(value["pointer"]) > 1000
        or re.fullmatch(r"(?:/(?:[^~/]|~[01])*)*", value["pointer"]) is None
    ):
        return False
    if source == "node" and (
        not isinstance(value["node_id"], str)
        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,99}", value["node_id"]) is None
    ):
        return False
    return source != "system" or (
        isinstance(value["key"], str) and value["key"] in {"run_id", "scheduled_occurrence_time"}
    )


def condition_issues(
    condition: Any, path: str, resolve_schema: SchemaResolver, *, allow_untyped: bool = False
) -> list[ConditionIssue]:
    """Check shape, work bounds, declared bindings and operator operand types."""
    issues: list[ConditionIssue] = []
    count = 0

    def problem(code: str, at: str, message: str) -> None:
        issues.append((code, at, message))

    def operand(value: Any, at: str, existence: bool = False) -> JsonObject | None:
        if not isinstance(value, dict) or not _binding_shape(value):
            problem("INVALID_CONDITION", at, "Condition operands must be declared data bindings.")
            return None
        if value.get("source") == "literal" and not _safe_numbers(value.get("value")):
            problem(
                "CONDITION_NUMBER_INVALID",
                at,
                "Condition numbers must be finite and within the shared safe integer range.",
            )
            return None
        if value.get("optional") is True and not _safe_numbers(value["default"]):
            problem(
                "CONDITION_NUMBER_INVALID",
                at + "/default",
                "Condition defaults must use finite numbers within the shared safe range.",
            )
            return None
        return resolve_schema(value, at, existence)

    def walk(value: Any, at: str, depth: int) -> None:
        nonlocal count
        count += 1
        if depth > MAX_CONDITION_DEPTH or count > MAX_CONDITION_NODES:
            problem("CONDITION_LIMIT_EXCEEDED", at, "Use at most 100 condition nodes and 8 levels.")
            return
        if not isinstance(value, dict):
            problem("INVALID_CONDITION", at, "Use a supported typed condition object.")
            return
        op = value.get("op")
        if not isinstance(op, str):
            problem("INVALID_CONDITION", at, "The condition operator must be a supported name.")
            return
        if op in {"and", "or"}:
            args = value.get("args")
            if (
                set(value) != {"op", "args"}
                or not isinstance(args, list)
                or not 2 <= len(args) <= 20
            ):
                problem("INVALID_CONDITION", at, "Boolean groups require 2–20 conditions.")
                return
            for index, child in enumerate(args):
                walk(child, f"{at}/args/{index}", depth + 1)
        elif op == "not":
            if set(value) != {"op", "arg"}:
                problem("INVALID_CONDITION", at, "Negation requires exactly one condition.")
            else:
                walk(value["arg"], at + "/arg", depth + 1)
        elif op == "exists":
            if set(value) != {"op", "value"}:
                problem("INVALID_CONDITION", at, "Existence requires one declared binding.")
            else:
                operand(value["value"], at + "/value", True)
        elif isinstance(op, str) and op in _COMPARISONS:
            if set(value) != {"op", "left", "right"}:
                problem("INVALID_CONDITION", at, "Comparisons require left and right bindings.")
                return
            left = operand(value["left"], at + "/left")
            right = operand(value["right"], at + "/right")
            if left is None or right is None:
                return
            if allow_untyped and (not left.get("type") or not right.get("type")):
                return
            valid = False
            if op in {"eq", "ne"}:
                valid = _compatible(left, right)
                # Empty arrays are compatible with an explicitly typed array.
                if left.get("type") == right.get("type") == "array":
                    valid = valid or not left.get("items") or not right.get("items")
            elif op == "contains":
                valid = left.get("type") == right.get("type") == "string" or (
                    left.get("type") == "array" and _compatible(left.get("items", {}), right)
                )
            else:
                valid = left.get("type") in {"number", "integer"} and right.get("type") in {
                    "number",
                    "integer",
                }
            if not valid:
                problem(
                    "CONDITION_TYPE_MISMATCH",
                    at,
                    "Use matching condition types; ordered comparisons require numbers.",
                )
        else:
            problem("INVALID_CONDITION", at, "The condition operator is not supported.")

    walk(condition, path, 1)
    return issues


def _equal(left: Any, right: Any) -> bool:
    if _kind(left) != _kind(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def select_case(value: Any, cases: list[JsonObject]) -> str:
    """Match an exact JSON scalar and keep booleans distinct from numbers."""
    if value is MISSING:
        raise ConditionError("CONDITION_VALUE_MISSING")
    if not _safe_numbers(value):
        raise ConditionError("CONDITION_NUMBER_INVALID")
    if _kind(value) not in {"string", "number", "boolean", "null"}:
        raise ConditionError("CONDITION_TYPE_MISMATCH")
    for case in cases:
        if _equal(value, case["value"]):
            return str(case["port"])
    return "default"


def evaluate_condition(condition: Any, resolve: Callable[[JsonObject], Any]) -> bool:
    """Interpret a validated AST; callers supply data only, never executable expressions.

    A resolver returns MISSING for declared but absent values. Defaults apply only
    to absence, not to explicit null, malformed values or arbitrary exceptions.
    """
    checked = condition_issues(
        condition,
        "/condition",
        lambda binding, _path, _exists: (
            literal_schema(binding.get("value")) if binding.get("source") == "literal" else {}
        ),
        allow_untyped=True,
    )
    if checked:
        raise ConditionError(checked[0][0])

    def operand(binding: JsonObject) -> Any:
        value = binding["value"] if binding["source"] == "literal" else resolve(binding)
        if value is MISSING and binding.get("optional") is True:
            value = binding["default"]
        if value is not MISSING and not _safe_numbers(value):
            raise ConditionError("CONDITION_NUMBER_INVALID")
        return value

    def walk(value: JsonObject) -> bool:
        op = value["op"]
        if op == "and":
            return all(walk(child) for child in value["args"])
        if op == "or":
            return any(walk(child) for child in value["args"])
        if op == "not":
            return not walk(value["arg"])
        if op == "exists":
            return operand(value["value"]) is not MISSING
        left, right = operand(value["left"]), operand(value["right"])
        if left is MISSING or right is MISSING:
            raise ConditionError("CONDITION_VALUE_MISSING")
        a, b = _kind(left), _kind(right)
        if op in {"eq", "ne"}:
            if a != b:
                raise ConditionError("CONDITION_TYPE_MISMATCH")
            result = _equal(left, right)
            return result if op == "eq" else not result
        if op == "contains":
            if a == b == "string":
                return right in left
            if a == "array":
                if any(_kind(item) != b for item in left):
                    raise ConditionError("CONDITION_TYPE_MISMATCH")
                return any(_equal(item, right) for item in left)
            raise ConditionError("CONDITION_TYPE_MISMATCH")
        if a != "number" or b != "number":
            raise ConditionError("CONDITION_TYPE_MISMATCH")
        if op == "lt":
            return bool(left < right)
        if op == "lte":
            return bool(left <= right)
        if op == "gt":
            return bool(left > right)
        return bool(left >= right)

    return walk(condition)
