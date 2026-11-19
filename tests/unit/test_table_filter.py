"""Row-level acceptance for the deterministic table.filter interpreter."""

from __future__ import annotations

import copy
import json
from decimal import Inexact, Rounded, localcontext
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.nodes import filtering, handlers, registry
from conceptflowai.nodes.filtering import filter_table
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.nodes.tables import (
    TableError,
    aggregate_table,
    deserialize_table,
    serialize_table,
)
from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.validation import node_manifests

JsonObject = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
CONFIG_CASES: list[JsonObject] = json.loads(
    (ROOT / "docs/contracts/table-filter-v1.cases.json").read_text()
)["cases"]
AGGREGATE_CONFIG: JsonObject = json.loads(
    (ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json").read_text()
)["nodes"][1]["config"]


def string_column(name: str) -> JsonObject:
    return {"name": name, "type": "string", "nullable": False}


def table(
    rows: list[list[Any]],
    *,
    columns: list[JsonObject] | None = None,
    metadata: JsonObject | None = None,
) -> JsonObject:
    selected = (
        columns if columns is not None else [string_column("region"), string_column("revenue")]
    )
    result: JsonObject = {
        "table_schema_version": "1.0",
        "columns": copy.deepcopy(selected),
        "rows": copy.deepcopy(rows),
        "row_count": len(rows),
        "schema_fingerprint": canonical_hash(selected),
        "metadata": copy.deepcopy(metadata)
        if metadata is not None
        else {"data_period": "all_rows"},
    }
    serialize_table(result)
    return result


def text(value: str = "North", *, column: str = "region", operator: str = "eq") -> JsonObject:
    return {"column": column, "type": "text", "operator": operator, "value": value}


def number(value: str = "10", *, column: str = "revenue", operator: str = "gte") -> JsonObject:
    return {"column": column, "type": "decimal", "operator": operator, "value": value}


def configuration(*predicates: JsonObject, mode: str = "all") -> JsonObject:
    return {"mode": mode, "predicates": list(predicates or (text(),))}


@pytest.mark.parametrize("case", CONFIG_CASES, ids=lambda case: case["id"])
def test_interpreter_admits_exactly_the_shared_configuration_contract(case: JsonObject) -> None:
    config = copy.deepcopy(case["config"])
    if not case["valid"]:
        with pytest.raises(TableError) as caught:
            filter_table(table([]), config)
        assert caught.value.code == "FILTER_CONFIG_INVALID"
        assert caught.value.details == {}
        return
    names = list(dict.fromkeys(predicate["column"] for predicate in config["predicates"]))
    source = table([], columns=[string_column(name) for name in names])
    result = filter_table(source, config)
    assert result.table["rows"] == []
    assert result.input_row_count == result.matched_row_count == result.excluded_row_count == 0
    assert result.retained_row_ordinals == ()


@pytest.mark.parametrize(
    "operator,value,expected",
    [
        ("eq", "North", (1,)),
        ("ne", "North", (2, 3, 4, 5)),
        ("contains", "orth", (1, 2, 3)),
        ("contains", ".*", (5,)),
        ("contains", "", (1, 2, 3, 4, 5)),
        ("eq", " North ", (3,)),
    ],
)
def test_text_comparisons_are_literal_case_sensitive_and_do_not_trim(
    operator: str, value: str, expected: tuple[int, ...]
) -> None:
    source = table([[cell, "unused"] for cell in ["North", "north", " North ", "South", ".*"]])
    result = filter_table(source, configuration(text(value, operator=operator)))
    assert result.retained_row_ordinals == expected
    assert result.table["rows"] == [source["rows"][ordinal - 1] for ordinal in expected]


@pytest.mark.parametrize("value,ordinal", [("", 1), (" ", 2), ("0", 3), ("false", 4)])
def test_empty_whitespace_zero_and_false_text_are_distinct(value: str, ordinal: int) -> None:
    source = table([[cell, "unused"] for cell in ["", " ", "0", "false"]])
    result = filter_table(source, configuration(text(value)))
    assert result.retained_row_ordinals == (ordinal,)
    assert result.table["rows"] == [[value, "unused"]]


def test_unicode_is_not_normalized_casefolded_or_counted_as_utf16_units() -> None:
    column = "🧪" * 200
    value = "🧪" * 10_000
    source = table([[value]], columns=[string_column(column)])
    assert filter_table(source, configuration(text(value, column=column))).matched_row_count == 1
    source = table([[value, "unused"] for value in ["é", "e\u0301", "É"]])
    assert filter_table(source, configuration(text("é"))).retained_row_ordinals == (1,)


@pytest.mark.parametrize("column", ["__proto__", "constructor", "a/b", "~column", " region "])
def test_column_names_are_exact_declared_names_not_paths_or_properties(column: str) -> None:
    source = table([["North"]], columns=[string_column(column)])
    result = filter_table(source, configuration(text(column=column)))
    assert result.table["columns"] == source["columns"]
    assert result.retained_row_ordinals == (1,)


@pytest.mark.parametrize("mode,expected", [("all", (2,)), ("any", (1, 2, 3))])
def test_all_and_any_combine_explicit_domains(mode: str, expected: tuple[int, ...]) -> None:
    source = table([["North", "9"], ["North", "10"], ["South", "10"], ["South", "0"]])
    result = filter_table(source, configuration(text(), number(), mode=mode))
    assert result.retained_row_ordinals == expected
    assert result.input_row_count == 4
    assert result.matched_row_count == len(expected)
    assert result.excluded_row_count == 4 - len(expected)


@pytest.mark.parametrize(
    "operator,expected",
    [
        ("eq", (3, 4, 6)),
        ("ne", (1, 2, 5)),
        ("lt", (1, 2)),
        ("lte", (1, 2, 3, 4, 6)),
        ("gt", (5,)),
        ("gte", (3, 4, 5, 6)),
    ],
)
def test_all_decimal_operators_use_numeric_not_lexical_comparison(
    operator: str, expected: tuple[int, ...]
) -> None:
    source = table([["North", value] for value in ["-1", "0", "10", "10.00", "20", "+10.0"]])
    assert (
        filter_table(source, configuration(number(operator=operator))).retained_row_ordinals
        == expected
    )


def test_decimal_comparison_is_exact_beyond_js_safe_integer_and_ambient_precision() -> None:
    source = table(
        [
            ["North", value]
            for value in ["9007199254740993.10", "9007199254740993.11", "9007199254740993.09"]
        ]
    )
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        result = filter_table(source, configuration(number("9007199254740993.10", operator="eq")))
    assert result.retained_row_ordinals == (1,)
    assert result.table["rows"] == [["North", "9007199254740993.10"]]


def test_decimal_equalities_ignore_scale_and_signed_zero_without_rewriting_cells() -> None:
    values = ["0", "+0.00", "-0.000", "000.0", "1"]
    source = table([["North", value] for value in values])
    result = filter_table(source, configuration(number("-0.0000", operator="eq")))
    assert result.retained_row_ordinals == (1, 2, 3, 4)
    assert [row[1] for row in result.table["rows"]] == values[:4]


def test_raw_decimal_conversion_accepts_30_integer_digits_and_12_fractional_digits() -> None:
    value = "9" * 30 + "." + "1" * 12
    source = table([["North", value]])
    result = filter_table(source, configuration(number(value, operator="eq")))
    assert result.table["rows"] == source["rows"]


def test_raw_leading_zeros_do_not_consume_significant_integer_digits() -> None:
    source = table([["North", "0" * 1000 + "1.0"]])
    assert filter_table(source, configuration(number("1", operator="eq"))).matched_row_count == 1


@pytest.mark.parametrize("value", ["1" * 31, "0." + "1" * 13])
def test_raw_decimal_conversion_enforces_import_bounds_with_safe_locations(value: str) -> None:
    with pytest.raises(TableError) as caught:
        filter_table(table([["North", value]]), configuration(number()))
    assert caught.value.code == "DECIMAL_VALUE_LIMIT_EXCEEDED"
    assert caught.value.details == {"row": 2, "column": 2}


def test_typed_decimal_uses_declared_40_digit_25_scale_profile() -> None:
    value = "9" * 40 + "." + "1" * 25
    columns = [
        string_column("region"),
        {"name": "revenue", "type": "decimal", "nullable": False, "scale": 25},
    ]
    source = table([["North", value]], columns=columns)
    result = filter_table(source, configuration(number(value, operator="eq")))
    assert result.table["columns"] == columns
    assert result.table["rows"] == [["North", value]]
    assert result.retained_row_ordinals == (1,)


def test_typed_decimal_is_not_rejected_by_raw_30_digit_12_scale_limits() -> None:
    value = "1" * 31 + "." + "2" * 13
    columns = [
        string_column("region"),
        {"name": "revenue", "type": "decimal", "nullable": False, "scale": 13},
    ]
    assert (
        filter_table(
            table([["North", value]], columns=columns), configuration(number())
        ).matched_row_count
        == 1
    )


@pytest.mark.parametrize(
    "operator,value,expected", [("eq", "0.00", (1,)), ("gte", "2", (2, 3)), ("eq", "10000", (3,))]
)
def test_typed_integer_counts_compare_exactly_as_numbers(
    operator: str, value: str, expected: tuple[int, ...]
) -> None:
    columns = [string_column("region"), {"name": "count", "type": "integer", "nullable": False}]
    source = table([["North", value] for value in [0, 2, 10_000]], columns=columns)
    result = filter_table(source, configuration(number(value, column="count", operator=operator)))
    assert result.retained_row_ordinals == expected
    assert all(type(row[1]) is int for row in result.table["rows"])


@pytest.mark.parametrize(
    "column_type,cell,extra", [("integer", 1, {}), ("decimal", "1.00", {"scale": 2})]
)
def test_text_comparison_rejects_numeric_column_storage_types(
    column_type: str, cell: Any, extra: JsonObject
) -> None:
    columns = [{"name": "private_column", "type": column_type, "nullable": False, **extra}]
    with pytest.raises(TableError) as caught:
        filter_table(table([[cell]], columns=columns), configuration(text(column="private_column")))
    assert caught.value.code == "FILTER_COLUMN_TYPE_INVALID"
    assert caught.value.row is None
    assert caught.value.column == 1
    assert "private_column" not in str(caught.value)


@pytest.mark.parametrize("mode,text_value", [("all", "South"), ("any", "North")])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("value", ["", " ", "\t", "private-invalid-cell", "1e2", "1\n"])
def test_boolean_guards_or_predicate_order_never_hide_invalid_numeric_cells(
    mode: str, text_value: str, reverse: bool, value: str
) -> None:
    predicates = [text(text_value), number()]
    if reverse:
        predicates.reverse()
    source = table([["North", value]])
    original = copy.deepcopy(source)
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(*predicates, mode=mode))
    assert caught.value.code == "DECIMAL_VALUE_INVALID"
    assert caught.value.details == {"row": 2, "column": 2}
    assert source == original
    if value.strip():
        assert value not in repr(caught.value)


def test_invalid_later_row_is_checked_beyond_preview_and_after_earlier_nonmatches() -> None:
    source = table([["South", "1"] for _ in range(30)] + [["South", "private-late-cell"]])
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(text(), number()))
    assert caught.value.code == "DECIMAL_VALUE_INVALID"
    assert caught.value.details == {"row": 32, "column": 2}
    assert "private-late-cell" not in str(caught.value)


def test_all_referenced_conversions_finish_before_any_predicate_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def matched(_value: Any, _predicate: Any) -> bool:
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr(filtering, "_matches", matched)
    source = table([["North", "1"], ["North", "2"], ["North", "private-late-cell"]])
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(text(), number(), mode="any"))
    assert caught.value.code == "DECIMAL_VALUE_INVALID"
    assert caught.value.details == {"row": 4, "column": 2}
    assert calls == 0


def test_first_invalid_conversion_is_selected_in_row_then_predicate_order() -> None:
    columns = [string_column("first"), string_column("second")]
    source = table([["private-a", "1"], ["1", "private-b"]], columns=columns)
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(number(column="second"), number(column="first")))
    assert caught.value.details == {"row": 2, "column": 1}
    source = table([["private-a", "private-b"]], columns=columns)
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(number(column="second"), number(column="first")))
    assert caught.value.details == {"row": 2, "column": 2}


def test_only_referenced_numeric_columns_are_converted() -> None:
    source = table([["North", "private-not-a-number"], ["South", ""]])
    result = filter_table(source, configuration(text()))
    assert result.table["rows"] == [["North", "private-not-a-number"]]


@pytest.mark.parametrize("rows", [[], [["North", "1"]]])
def test_unknown_column_fails_even_for_empty_input_without_an_invented_location(
    rows: list[list[str]],
) -> None:
    with pytest.raises(TableError) as caught:
        filter_table(table(rows), configuration(text(column="private_missing")))
    assert caught.value.code == "FILTER_COLUMN_MISSING"
    assert caught.value.details == {}
    assert "private_missing" not in str(caught.value)


@pytest.mark.parametrize("match", [True, False])
def test_zero_row_or_zero_match_results_are_valid_tables_without_synthetic_metrics(
    match: bool,
) -> None:
    source = table([] if match else [["South", "1"]])
    result = filter_table(source, configuration(text()))
    assert result.table["rows"] == []
    assert result.table["row_count"] == result.matched_row_count == 0
    assert result.input_row_count == result.excluded_row_count == (0 if match else 1)
    assert result.retained_row_ordinals == ()
    assert deserialize_table(serialize_table(result.table)) == result.table
    with pytest.raises(TableError) as caught:
        aggregate_table(result.table, copy.deepcopy(AGGREGATE_CONFIG))
    assert caught.value.code == "TABLE_EMPTY"


def test_stable_duplicates_schema_cells_metadata_and_all_input_objects_are_detached() -> None:
    source = table(
        [["North", "+001.00"], ["South", "0"], ["North", "+001.00"]],
        metadata={
            "data_period": "all_rows",
            "source_row_count": 3,
            "nested": {"values": ["private-source"]},
        },
    )
    config = configuration(text())
    original_source, original_config = copy.deepcopy(source), copy.deepcopy(config)
    result = filter_table(source, config)
    second = filter_table(source, config)
    assert source == original_source and config == original_config
    assert result.retained_row_ordinals == (1, 3)
    assert result.table["rows"] == [["North", "+001.00"], ["North", "+001.00"]]
    assert result.table["columns"] == source["columns"]
    assert result.table["schema_fingerprint"] == source["schema_fingerprint"]
    assert result.table["metadata"] == {**source["metadata"], "data_period": "filtered_rows"}
    assert serialize_table(result.table) == serialize_table(second.table)
    result.table["rows"][0][0] = "changed"
    result.table["columns"][0]["name"] = "changed"
    result.table["metadata"]["nested"]["values"].append("changed")
    assert source == original_source and second.table["rows"][0][0] == "North"
    assert result.table["rows"][1][0] == "North"
    config["predicates"][0]["value"] = "changed"
    assert second.table["rows"][0][0] == "North"


def test_counts_come_from_actual_rows_not_free_form_source_metadata() -> None:
    source = table(
        [["North", "1"], ["South", "2"]], metadata={"source_row_count": 500, "input_row_count": 999}
    )
    result = filter_table(source, configuration(text()))
    assert (result.input_row_count, result.matched_row_count, result.excluded_row_count) == (
        2,
        1,
        1,
    )
    assert result.table["metadata"]["source_row_count"] == 500
    assert result.retained_row_ordinals == (1,)


def test_scope_is_filtered_even_when_every_row_matches() -> None:
    source = table([["North", "1"]])
    result = filter_table(source, configuration(text()))
    assert result.table["metadata"]["data_period"] == "filtered_rows"
    assert source["metadata"]["data_period"] == "all_rows"


def test_result_repr_does_not_disclose_cells_metadata_or_retained_ordinals() -> None:
    result = filter_table(
        table([["private-cell", "1"]], metadata={"private": "private-metadata"}),
        configuration(text("private-cell")),
    )
    rendered = repr(result)
    assert "private-cell" not in rendered and "private-metadata" not in rendered
    assert "retained_row_ordinals" not in rendered and "table=" not in rendered


@pytest.mark.parametrize(
    "changes",
    [
        {"row_count": True},
        {"row_count": 999},
        {"schema_fingerprint": "0" * 64},
        {"rows": [[None, "1"]]},
        {"rows": [[False, "1"]]},
        {"rows": [["North"]]},
        {"table_schema_version": "2.0"},
        {"metadata": {"private": float("inf")}},
    ],
)
def test_complete_table_structure_is_validated_before_filtering(changes: JsonObject) -> None:
    source = table([["South", "1"]])
    source.update(changes)
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(text()))
    assert caught.value.code == "TABLE_PROFILE_INVALID"


def test_later_structural_failure_precedes_earlier_numeric_conversion_failure() -> None:
    source = table([["North", "private-number"], ["South", "1"]])
    source["rows"][1][1] = None
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(number()))
    assert caught.value.code == "TABLE_PROFILE_INVALID"


def test_invalid_configuration_precedes_invalid_table_and_never_discloses_values() -> None:
    source = table([["North", "1"]])
    source["rows"][0][0] = None
    config = configuration(text())
    config["expression"] = "private-executable-expression"
    with pytest.raises(TableError) as caught:
        filter_table(source, config)
    assert caught.value.code == "FILTER_CONFIG_INVALID"
    assert caught.value.details == {}
    assert "private-executable-expression" not in str(caught.value)


def test_work_limit_is_checked_before_comparisons_even_for_false_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(filtering, "MAX_PREDICATE_EVALUATIONS", 3)
    source = table([["South", "1"], ["South", "2"]])
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(text(), number()))
    assert caught.value.code == "FILTER_WORK_LIMIT_EXCEEDED"
    assert caught.value.details == {}


def test_maximum_rows_and_predicate_work_is_accepted_without_truncation() -> None:
    source = table([["North", "1"] for _ in range(10_000)])
    result = filter_table(source, configuration(*(text() for _ in range(20))))
    assert result.input_row_count == result.matched_row_count == result.table["row_count"] == 10_000
    assert result.excluded_row_count == 0
    assert result.retained_row_ordinals == tuple(range(1, 10_001))


def test_input_artifact_byte_limit_is_not_bypassed(monkeypatch: pytest.MonkeyPatch) -> None:
    source = table([["North", "1"]])
    monkeypatch.setattr(
        "conceptflowai.nodes.tables.MAX_TABLE_BYTES", len(serialize_table(source)) - 1
    )
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(text()))
    assert caught.value.code == "TABLE_LIMIT_EXCEEDED"


def test_output_artifact_scope_overhead_is_rechecked_against_byte_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = table([["North", "1"]])
    monkeypatch.setattr("conceptflowai.nodes.tables.MAX_TABLE_BYTES", len(serialize_table(source)))
    with pytest.raises(TableError) as caught:
        filter_table(source, configuration(text()))
    assert caught.value.code == "TABLE_LIMIT_EXCEEDED"


def test_installed_filter_has_one_explicit_version_and_a_trusted_handler() -> None:
    assert {version for kind, version in node_manifests() if kind == "table.filter"} == {"1.0.0"}
    assert {
        version
        for kind, version in installed_kernel().installed_implementations()
        if kind == "table.filter"
    } == {"1.0.0"}
    assert registry._installed_entries()["table.filter", "1.0.0"].handler is handlers.filter_rows
