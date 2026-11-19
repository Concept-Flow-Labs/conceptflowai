"""Known-value and malformed-input checks for the pure report table profile."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.nodes.tables import (
    TableError,
    aggregate_table,
    deserialize_table,
    parse_csv,
    serialize_table,
    table_preview,
)
from conceptflowai.workflows.documents import canonical_hash, canonical_json

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json"


def configuration(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(FIXTURE.read_text())
    config: dict[str, Any] = copy.deepcopy(document["nodes"][1]["config"])
    config.update(changes)
    return config


def parsed(
    data: bytes = (
        b"region,product,revenue\nNorth,Widget,0.10\nNorth,Widget,0.20\nSouth,Return,-1.25\n"
    ),
) -> dict[str, Any]:
    return parse_csv(data, ["region", "product", "revenue"], 10_000)


def test_csv_preserves_string_cells_explicit_schema_source_and_roundtrip() -> None:
    table = parsed()
    assert table["columns"] == [
        {"name": name, "type": "string", "nullable": False}
        for name in ("region", "product", "revenue")
    ]
    assert table["rows"][0] == ["North", "Widget", "0.10"]
    assert table["row_count"] == 3
    assert table["schema_fingerprint"] == canonical_hash(table["columns"])
    assert table["metadata"]["data_period"] == "all_rows"
    assert table["metadata"]["source_row_count"] == 3
    assert deserialize_table(serialize_table(table)) == table


def test_exact_golden_totals_include_refunds_and_duplicate_rows() -> None:
    table, metrics = aggregate_table(parsed(), configuration())
    assert metrics == [
        {"region": "North", "revenue_total": "0.30"},
        {"region": "South", "revenue_total": "-1.25"},
    ]
    assert table["columns"][-1] == {
        "name": "revenue_total",
        "type": "decimal",
        "nullable": False,
        "scale": 2,
    }
    duplicate = parsed(b"region,product,revenue\nNorth,A,2.00\nNorth,A,2.00\n")
    assert aggregate_table(duplicate, configuration())[1] == [
        {"region": "North", "revenue_total": "4.00"}
    ]


@pytest.mark.parametrize(
    "operation,expected",
    [("sum", "3.00"), ("min", "1.00"), ("max", "2.00"), ("average", "1.50"), ("count", 2)],
)
def test_all_declared_metric_operations(operation: str, expected: str | int) -> None:
    table = parsed(b"region,product,revenue\nNorth,A,1.00\nNorth,B,2.00\n")
    result = aggregate_table(
        table,
        configuration(metrics=[{"column": "revenue", "operation": operation, "output": "value"}]),
    )[1]
    assert result == [{"region": "North", "value": expected}]


def test_count_uses_nonempty_text_column_without_numeric_guessing() -> None:
    table = parsed(b'region,product,revenue\nNorth,=SUM(A1),1\nNorth,"<b>text</b>",2\n')
    result = aggregate_table(
        table,
        configuration(metrics=[{"column": "product", "operation": "count", "output": "products"}]),
    )[1]
    assert result == [{"region": "North", "products": 2}]


def test_repeating_average_is_not_silently_rounded() -> None:
    table = parsed(b"region,product,revenue\nA,x,1\nA,x,0\nA,x,0\n")
    with pytest.raises(TableError) as caught:
        aggregate_table(
            table,
            configuration(
                metrics=[{"column": "revenue", "operation": "average", "output": "average"}]
            ),
        )
    assert caught.value.code == "DECIMAL_AVERAGE_INEXACT"


def test_exact_precision_is_independent_of_decimal_default_context() -> None:
    from decimal import localcontext

    table = parsed(
        b"region,product,revenue\nA,x,999999999999999999999999999999.123456789012\nA,x,0.000000000001\n"
    )
    with localcontext() as context:
        context.prec = 6
        metrics = aggregate_table(table, configuration())[1]
    assert metrics[0]["revenue_total"] == "999999999999999999999999999999.123456789013"


@pytest.mark.parametrize(
    "number",
    [
        "NaN",
        "Infinity",
        "-Infinity",
        "1e2",
        "1,25",
        "$1.25",
        " 1.25",
        "1.25 ",
        ".25",
        "1.",
        "١٢",
        "secret-value",
    ],
)
def test_invalid_numeric_values_return_codes_without_private_values(number: str) -> None:
    data = f'region,product,revenue\nA,x,"{number}"\n'.encode()
    with pytest.raises(TableError) as caught:
        aggregate_table(parsed(data), configuration())
    assert caught.value.code == "DECIMAL_VALUE_INVALID"
    assert caught.value.row == 2 and caught.value.column == 3
    assert number not in str(caught.value)


@pytest.mark.parametrize("number", ["1" * 31, "0." + "1" * 13])
def test_numeric_resource_bounds(number: str) -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table(parsed(f"region,product,revenue\nA,x,{number}\n".encode()), configuration())
    assert caught.value.code == "DECIMAL_VALUE_LIMIT_EXCEEDED"


@pytest.mark.parametrize(
    "data,code",
    [
        (b"", "CSV_EMPTY"),
        (b"region,region,revenue\nA,A,1\n", "CSV_HEADER_INVALID"),
        (b"region,,revenue\nA,x,1\n", "CSV_HEADER_INVALID"),
        (b"region,product,revenue\nA,x\n", "CSV_ROW_WIDTH_INVALID"),
        (b"region,product,revenue\nA,x,\xff\n", "CSV_ENCODING_INVALID"),
        (b"region,product,revenue\nA,x,1\0\n", "FILE_CONTENT_UNSUPPORTED"),
        (b"%PDF-1.7\n", "FILE_CONTENT_UNSUPPORTED"),
        (b'region,product,revenue\nA,x,"unfinished\n', "CSV_MALFORMED"),
        (b"region,product,other\nA,x,1\n", "CSV_REQUIRED_COLUMN_MISSING"),
    ],
)
def test_csv_malformed_cases(data: bytes, code: str) -> None:
    with pytest.raises(TableError) as caught:
        parsed(data)
    assert caught.value.code == code


def test_bom_crlf_quoted_delimiter_blank_lines_and_unicode_are_preserved() -> None:
    table = parsed('\ufeffregion,product,revenue\r\n"Nörth,West","α\nβ",0.50\r\n\r\n'.encode())
    assert table["rows"] == [["Nörth,West", "α\nβ", "0.50"]]


def test_empty_cells_and_header_only_have_distinct_valid_parse_results() -> None:
    assert parsed(b"region,product,revenue\n")["rows"] == []
    table = parsed(b"region,product,revenue\nA,x,\n")
    assert table["rows"][0][-1] == ""
    with pytest.raises(TableError) as caught:
        aggregate_table(table, configuration())
    assert caught.value.code == "METRIC_VALUE_MISSING"
    with pytest.raises(TableError) as caught:
        aggregate_table(parsed(b"region,product,revenue\n"), configuration())
    assert caught.value.code == "TABLE_EMPTY"


@pytest.mark.parametrize("value", ["", " ", "\t"])
def test_empty_grouping_values_fail_instead_of_becoming_unknown(value: str) -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table(
            parsed(f'region,product,revenue\n"{value}",x,1\n'.encode()), configuration()
        )
    assert caught.value.code == "GROUP_VALUE_INVALID"


def test_row_limit_and_late_invalid_rows_are_enforced_after_preview() -> None:
    data = b"region,product,revenue\n" + b"A,x,1\n" * 21 + b"A,x\n"
    with pytest.raises(TableError) as caught:
        parse_csv(data, ["region"], 100)
    assert caught.value.code == "CSV_ROW_WIDTH_INVALID"
    with pytest.raises(TableError) as caught:
        parse_csv(b"a\n1\n2\n", ["a"], 1)
    assert caught.value.code == "CSV_ROW_LIMIT_EXCEEDED"


@pytest.mark.parametrize(
    "changes",
    [
        {"group_by": ["missing"]},
        {"metrics": [{"column": "missing", "operation": "sum", "output": "total"}]},
        {"metrics": [{"column": "revenue", "operation": "sum", "output": "region"}]},
        {
            "metrics": [
                {"column": "revenue", "operation": "sum", "output": "x"},
                {"column": "revenue", "operation": "count", "output": "x"},
            ]
        },
    ],
)
def test_unknown_columns_and_colliding_metric_names_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table(parsed(), configuration(**changes))
    assert caught.value.code == "AGGREGATE_COLUMN_INVALID"


def test_output_group_and_complete_inline_limits_reject_without_truncation() -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table(parsed(), configuration(max_output_rows=1))
    assert caught.value.code == "OUTPUT_ROW_LIMIT_EXCEEDED"
    with pytest.raises(TableError) as caught:
        aggregate_table(parsed(), configuration(), inline_max_bytes=100)
    assert caught.value.code == "OUTPUT_LIMIT_EXCEEDED"


def test_preview_is_a_bounded_prefix_and_complete_metrics_are_separate() -> None:
    table, metrics = aggregate_table(parsed(), configuration())
    preview = table_preview(table, max_rows=1)
    assert preview["row_count"] == 2 and preview["truncated"] is True
    assert preview["rows"] == [["North", "0.30"]]
    assert len(metrics) == 2 and len(table["rows"]) == 2
    assert len(canonical_json(preview)) <= 65536


def test_preview_marks_cell_truncation_and_never_mutates_source() -> None:
    table = parsed(("region,product,revenue\nA," + "x" * 600 + ",1\n").encode())
    preview = table_preview(table)
    assert preview["truncated"] is True and len(preview["rows"][0][1]) == 500
    assert len(table["rows"][0][1]) == 600


def test_currency_metadata_and_explicit_currency_grouping_prevent_mixing() -> None:
    single = parse_csv(
        b"region,revenue,currency\nA,1.00,USD\nA,2.00,USD\n", ["region", "revenue"], 100
    )
    assert aggregate_table(single, configuration())[0]["metadata"]["currency"] == "USD"
    mixed = parse_csv(
        b"region,revenue,currency\nA,1.00,USD\nA,2.00,EUR\n", ["region", "revenue"], 100
    )
    with pytest.raises(TableError) as caught:
        aggregate_table(mixed, configuration())
    assert caught.value.code == "MIXED_CURRENCIES"
    metrics = aggregate_table(mixed, configuration(group_by=["region", "currency"]))[1]
    assert metrics == [
        {"region": "A", "currency": "EUR", "revenue_total": "2.00"},
        {"region": "A", "currency": "USD", "revenue_total": "1.00"},
    ]


def test_deterministic_group_sorting_and_all_input_objects_are_detached() -> None:
    source = parsed()
    original = copy.deepcopy(source)
    first, metrics = aggregate_table(source, configuration())
    second, _ = aggregate_table(source, configuration())
    assert serialize_table(first) == serialize_table(second)
    assert source == original
    metrics[0]["region"] = "mutated"
    assert first["rows"][0][0] == "North"


@pytest.mark.parametrize(
    "change",
    [
        {"row_count": True},
        {"schema_fingerprint": "0" * 64},
        {"rows": [[None, "x", "1"]]},
        {"rows": [[False, "x", "1"]]},
        {"table_schema_version": "2.0"},
        {"metadata": {"bad": float("inf")}},
    ],
)
def test_typed_table_profile_rejects_invalid_wire_data(change: dict[str, Any]) -> None:
    table = parsed(b"region,product,revenue\nA,x,1\n")
    table.update(change)
    with pytest.raises(TableError):
        serialize_table(table)


@pytest.mark.parametrize("data", [b'{"x":1,"x":2}', b'{"x":NaN}', b"[[[[", b"\xff"])
def test_table_decoder_rejects_duplicate_nonfinite_and_invalid_json(data: bytes) -> None:
    with pytest.raises(TableError):
        deserialize_table(data)


def test_zero_values_preserve_declared_decimal_scale() -> None:
    table = parsed(b"region,product,revenue\nA,x,0.00\nA,x,1.2\n")
    assert aggregate_table(table, configuration())[1] == [{"region": "A", "revenue_total": "1.20"}]
    zero = parsed(b"region,product,revenue\nA,x,-0.00\nA,x,0.00\n")
    assert aggregate_table(zero, configuration())[1][0]["revenue_total"] == "0.00"
    average = configuration(
        metrics=[{"column": "revenue", "operation": "average", "output": "mean"}]
    )
    assert aggregate_table(zero, average)[1][0]["mean"] == "0.00"


def test_generated_decimal_tables_can_be_aggregated_without_reinterpreting_strings() -> None:
    first, _ = aggregate_table(parsed(), configuration())
    second, metrics = aggregate_table(
        first,
        configuration(metrics=[{"column": "revenue_total", "operation": "sum", "output": "total"}]),
    )
    assert metrics == [{"region": "North", "total": "0.30"}, {"region": "South", "total": "-1.25"}]
    assert deserialize_table(serialize_table(second)) == second


def test_result_metadata_does_not_alias_config_lists() -> None:
    config = configuration()
    table, _ = aggregate_table(parsed(), config)
    config["group_by"].append("changed")
    assert table["metadata"]["group_by"] == ["region"]


def test_chained_aggregation_preserves_original_source_count() -> None:
    first, _ = aggregate_table(parsed(), configuration())
    second, _ = aggregate_table(
        first,
        configuration(metrics=[{"column": "revenue_total", "operation": "sum", "output": "total"}]),
    )
    assert second["metadata"]["source_row_count"] == 3
    assert second["metadata"]["input_row_count"] == 2


@pytest.mark.parametrize("required", [[], ["a", "a"], [""], ["a" * 201]])
def test_invalid_required_column_declarations(required: list[str]) -> None:
    with pytest.raises(TableError) as caught:
        parse_csv(b"a\n1\n", required, 100)
    assert caught.value.code == "CSV_REQUIRED_COLUMNS_INVALID"


@pytest.mark.parametrize("limit", [0, 10001, True])
def test_invalid_parser_row_limits(limit: int) -> None:
    with pytest.raises(TableError) as caught:
        parse_csv(b"a\n1\n", ["a"], limit)
    assert caught.value.code == "CSV_ROW_LIMIT_INVALID"


def test_parse_rejects_headers_outside_typed_profile_name_bounds() -> None:
    with pytest.raises(TableError) as caught:
        parse_csv(("a," + "b" * 201 + "\n1,2\n").encode(), ["a"], 100)
    assert caught.value.code == "CSV_HEADER_INVALID"


@pytest.mark.parametrize("currency", ["usd", "", " ", "US", "USD/EUR"])
def test_currency_codes_remain_explicit_and_are_not_inferred(currency: str) -> None:
    table = parse_csv(
        f"region,revenue,currency\nA,1,{currency}\n".encode(), ["region", "revenue"], 100
    )
    with pytest.raises(TableError) as caught:
        aggregate_table(table, configuration())
    assert caught.value.code == "CURRENCY_VALUE_INVALID"


def test_preview_budget_retains_only_prefix_but_validates_all_source_data() -> None:
    table = parsed(("region,product,revenue\n" + "A," + "x" * 200 + ",1\n").encode())
    preview = table_preview(table, max_bytes=500)
    assert len(canonical_json(preview)) <= 500
    assert preview["truncated"] is True and preview["rows"] == []
    damaged = copy.deepcopy(table)
    damaged["rows"][0][-1] = None
    with pytest.raises(TableError):
        table_preview(damaged, max_rows=0)


def test_table_payload_size_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("conceptflowai.nodes.tables.MAX_TABLE_BYTES", 100)
    with pytest.raises(TableError) as caught:
        parsed()
    assert caught.value.code == "TABLE_LIMIT_EXCEEDED"
