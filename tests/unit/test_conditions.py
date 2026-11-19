"""Typed condition validation and pure evaluation preserve JSON types and absence."""

from __future__ import annotations

from typing import Any

import pytest

from conceptflowai.workflows.conditions import (
    MAX_SAFE_INTEGER,
    MISSING,
    ConditionError,
    condition_issues,
    evaluate_condition,
    literal_schema,
)


def literal(value: Any) -> dict[str, Any]:
    return {"source": "literal", "value": value}


def compare(op: str, left: Any, right: Any) -> dict[str, Any]:
    return {"op": op, "left": literal(left), "right": literal(right)}


def no_values(_binding: dict[str, Any]) -> Any:
    raise AssertionError("Literal conditions cannot resolve external data")


def issues(condition: Any) -> set[str]:
    return {
        code
        for code, _, _ in condition_issues(
            condition,
            "/condition",
            lambda binding, _path, _exists: literal_schema(binding.get("value")),
        )
    }


@pytest.mark.parametrize(
    "op,left,right,expected",
    [
        ("eq", 1, 1.0, True),
        ("ne", "1", "2", True),
        ("lt", -1, 0, True),
        ("lte", 1, 1.0, True),
        ("gt", 0.25, 0.1, True),
        ("gte", 1, 2, False),
        ("contains", "North/West", "West", True),
        ("contains", [1, 1.0, 2], 1.0, True),
        ("contains", [{"n": 1}], {"n": 1.0}, True),
        ("eq", {"n": True}, {"n": 1}, False),
        ("eq", [True, {"nested": False}], [1, {"nested": 0}], False),
        ("eq", None, None, True),
        ("eq", [], [], True),
    ],
)
def test_supported_comparisons_are_strict_and_deterministic(
    op: str, left: Any, right: Any, expected: bool
) -> None:
    condition = compare(op, left, right)
    assert not issues(condition)
    assert evaluate_condition(condition, no_values) is expected


@pytest.mark.parametrize(
    "op,left,right",
    [
        ("eq", True, 1),
        ("gt", "10", "2"),
        ("lt", None, 0),
        ("contains", ["1", 1], 1),
        ("contains", [], 1),
        ("contains", "abc", 1),
    ],
)
def test_invalid_operand_types_never_coerce(op: str, left: Any, right: Any) -> None:
    condition = compare(op, left, right)
    assert "CONDITION_TYPE_MISMATCH" in issues(condition)
    with pytest.raises(ConditionError, match="CONDITION_TYPE_MISMATCH"):
        evaluate_condition(condition, no_values)


@pytest.mark.parametrize(
    "value", [MAX_SAFE_INTEGER + 1, 10**1000, 1e20, float("inf"), float("nan")]
)
def test_unsafe_condition_numbers_are_rejected_including_nested_literals(value: Any) -> None:
    condition = compare("eq", {"n": value}, {"n": value})
    assert issues(condition) == {"CONDITION_NUMBER_INVALID"}
    with pytest.raises(ConditionError, match="CONDITION_NUMBER_INVALID"):
        evaluate_condition(condition, no_values)


def test_missing_and_null_are_distinct_and_defaults_only_replace_absence() -> None:
    binding = {"source": "input", "pointer": "/value", "optional": True, "default": "fallback"}
    condition = {"op": "eq", "left": binding, "right": literal("fallback")}
    assert evaluate_condition(condition, lambda _binding: MISSING)
    with pytest.raises(ConditionError, match="CONDITION_TYPE_MISMATCH"):
        evaluate_condition(condition, lambda _binding: None)
    condition = {"op": "eq", "left": {"source": "input", "pointer": "/value"}, "right": literal(1)}
    with pytest.raises(ConditionError, match="CONDITION_VALUE_MISSING"):
        evaluate_condition(condition, lambda _binding: MISSING)


def test_existence_uses_presence_and_preserves_null() -> None:
    condition = {"op": "exists", "value": {"source": "input", "pointer": "/optional"}}
    assert evaluate_condition(condition, lambda _binding: None)
    assert not evaluate_condition(condition, lambda _binding: MISSING)
    calls: list[bool] = []

    def resolve_schema(_binding: dict[str, Any], _path: str, existence: bool) -> dict[str, Any]:
        calls.append(existence)
        return {"type": "string"}

    assert not condition_issues(condition, "/condition", resolve_schema)
    assert calls == [True]


def test_boolean_operators_short_circuit_without_external_effects() -> None:
    absent = {"op": "eq", "left": {"source": "input", "pointer": "/absent"}, "right": literal(0)}
    yes = compare("eq", 1, 1)
    no = compare("eq", 1, 2)
    assert evaluate_condition({"op": "or", "args": [yes, absent]}, no_values)
    assert not evaluate_condition({"op": "and", "args": [no, absent]}, no_values)
    assert evaluate_condition({"op": "not", "arg": no}, no_values)


@pytest.mark.parametrize(
    "condition",
    [
        {"op": "eval", "code": "__import__('os')"},
        {"op": "and", "args": []},
        {"op": "not", "arg": True},
        {"op": "eq", "left": literal(1)},
        {"op": ["eq"], "left": literal(1), "right": literal(1)},
        {"op": "exists", "value": {"source": "system", "key": []}},
        {"op": "exists", "value": {"source": "input", "pointer": "/x", "optional": True}},
        {"op": "exists", "value": {"source": "system", "key": "api_key"}},
        {"op": "exists", "value": {"source": "input", "pointer": "/bad~2key"}},
    ],
)
def test_invalid_shapes_and_executable_fields_are_never_interpreted(condition: Any) -> None:
    assert "INVALID_CONDITION" in issues(condition)
    with pytest.raises(ConditionError, match="INVALID_CONDITION"):
        evaluate_condition(condition, no_values)


def test_depth_and_total_work_limits_are_checked_before_short_circuiting() -> None:
    deep = compare("eq", 1, 1)
    for _ in range(8):
        deep = {"op": "not", "arg": deep}
    assert "CONDITION_LIMIT_EXCEEDED" in issues(deep)
    with pytest.raises(ConditionError, match="CONDITION_LIMIT_EXCEEDED"):
        evaluate_condition(deep, no_values)
    wide = {"op": "or", "args": [{"op": "or", "args": [compare("eq", 1, 1)] * 20}] * 5}
    assert "CONDITION_LIMIT_EXCEEDED" in issues(wide)


def test_literal_and_resolver_objects_cannot_run_python_comparison_methods() -> None:
    class Untrusted:
        def __eq__(self, _other: object) -> bool:
            raise AssertionError("Python object comparison must never execute")

    with pytest.raises(ConditionError, match="CONDITION_NUMBER_INVALID"):
        evaluate_condition(compare("eq", Untrusted(), Untrusted()), no_values)
    recursive: list[Any] = []
    recursive.append(recursive)
    with pytest.raises(ConditionError):
        evaluate_condition(compare("eq", recursive, recursive), no_values)


def test_optional_numeric_defaults_share_the_condition_portability_limit() -> None:
    condition = {
        "op": "gt",
        "left": {
            "source": "input",
            "pointer": "/n",
            "optional": True,
            "default": MAX_SAFE_INTEGER + 1,
        },
        "right": literal(0),
    }
    assert "CONDITION_NUMBER_INVALID" in issues(condition)
    with pytest.raises(ConditionError, match="CONDITION_NUMBER_INVALID"):
        evaluate_condition(condition, lambda _binding: MISSING)


def test_declared_typed_empty_array_membership_is_false_without_implicit_literal_type() -> None:
    condition = {
        "op": "contains",
        "left": {"source": "input", "pointer": "/items"},
        "right": literal(1),
    }
    assert not evaluate_condition(condition, lambda _binding: [])


def test_known_invalid_literal_types_are_rejected_even_in_unselected_boolean_arm() -> None:
    condition = {"op": "and", "args": [compare("eq", 0, 1), compare("gt", "2", 1)]}
    with pytest.raises(ConditionError, match="CONDITION_TYPE_MISMATCH"):
        evaluate_condition(condition, no_values)
