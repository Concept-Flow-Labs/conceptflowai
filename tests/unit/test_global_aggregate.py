"""Versioned global totals and explicit nonempty-count semantics."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.nodes import handlers, registry
from conceptflowai.nodes.tables import (
    TABLE_MEDIA_TYPE,
    TableError,
    aggregate_table,
    aggregate_table_v1_1,
    deserialize_table,
    parse_csv,
    serialize_table,
)
from conceptflowai.runtime.context import ArtifactData, ArtifactIO
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.runtime.worker import ProcessExecutor
from conceptflowai.workflows.documents import publication_snapshot

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json"


def definition() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(FIXTURE.read_text()))


def configuration(**changes: Any) -> dict[str, Any]:
    config = copy.deepcopy(definition()["nodes"][1]["config"])
    config.update(changes)
    return cast(dict[str, Any], config)


def parsed(
    data: bytes = b"region,product,revenue\nNorth,A,0.10\nSouth,B,0.20\n",
) -> dict[str, Any]:
    return parse_csv(data, ["region", "product", "revenue"], 10_000)


def metric(operation: str, column: str = "revenue", output: str = "value") -> dict[str, str]:
    return {"column": column, "operation": operation, "output": output}


@pytest.mark.parametrize(
    "operation,expected",
    [("sum", "0.30"), ("count", 2), ("min", "0.10"), ("max", "0.20"), ("average", "0.15")],
)
def test_global_metrics_form_one_row_without_synthetic_group_columns(
    operation: str, expected: str | int
) -> None:
    source = parsed()
    before = copy.deepcopy(source)
    config = configuration(group_by=[], metrics=[metric(operation)])
    table, metrics = aggregate_table_v1_1(source, config)
    assert metrics == [{"value": expected}]
    assert table["rows"] == [[expected]] and table["row_count"] == 1
    assert [column["name"] for column in table["columns"]] == ["value"]
    assert table["metadata"]["group_by"] == []
    assert table["metadata"]["input_row_count"] == 2
    assert source == before and config["group_by"] == []
    assert deserialize_table(serialize_table(table)) == table


def test_legacy_version_rejects_both_new_features() -> None:
    for config in (
        configuration(group_by=[]),
        configuration(metrics=[metric("count_nonempty")]),
    ):
        with pytest.raises(TableError) as caught:
            aggregate_table(parsed(), config)
        assert caught.value.code == "AGGREGATE_CONFIG_INVALID"


@pytest.mark.parametrize("groups", [[], ["region"]])
def test_nonempty_count_skips_blank_strings_and_counts_zero_false_and_text(
    groups: list[str],
) -> None:
    source = parsed(b'region,product,revenue\nA,x,\nA,x," \t "\nA,x,0\nA,x,false\nA,x,text\n')
    table, metrics = aggregate_table_v1_1(
        source, configuration(group_by=groups, metrics=[metric("count_nonempty")])
    )
    assert metrics == [{**({"region": "A"} if groups else {}), "value": 3}]
    assert table["columns"][-1] == {"name": "value", "type": "integer", "nullable": False}
    assert table["metadata"]["source_row_count"] == 5


@pytest.mark.parametrize("groups", [[], ["region"]])
def test_all_blank_nonempty_counts_preserve_group_with_integer_zero(groups: list[str]) -> None:
    table, metrics = aggregate_table_v1_1(
        parsed(b'region,product,revenue\nA,x,\nA,x," "\n'),
        configuration(group_by=groups, metrics=[metric("count_nonempty")]),
    )
    assert metrics == [{**({"region": "A"} if groups else {}), "value": 0}]
    assert table["row_count"] == 1 and type(table["rows"][0][-1]) is int


def test_generated_integer_zero_is_a_nonempty_value() -> None:
    first, _ = aggregate_table_v1_1(
        parsed(b"region,product,revenue\nA,x,\n"),
        configuration(metrics=[metric("count_nonempty", output="present")]),
    )
    assert first["rows"] == [["A", 0]]
    _, metrics = aggregate_table_v1_1(
        first,
        configuration(group_by=[], metrics=[metric("count_nonempty", column="present")]),
    )
    assert metrics == [{"value": 1}]


def test_nonempty_count_does_not_change_an_independent_average_denominator() -> None:
    _, metrics = aggregate_table_v1_1(
        parsed(b"region,product,revenue\nA,,0.10\nA,present,0.20\n"),
        configuration(metrics=[metric("count_nonempty", "product", "present"), metric("average")]),
    )
    assert metrics == [{"region": "A", "present": 1, "value": "0.15"}]


@pytest.mark.parametrize("calculate", [aggregate_table, aggregate_table_v1_1])
def test_existing_count_still_rejects_blank_cells(calculate: Any) -> None:
    with pytest.raises(TableError) as caught:
        calculate(
            parsed(b"region,product,revenue\nA,x,\n"),
            configuration(metrics=[metric("count")]),
        )
    assert caught.value.code == "METRIC_VALUE_MISSING"
    assert caught.value.details == {"row": 2, "column": 3}


@pytest.mark.parametrize("operation", ["sum", "min", "max", "average", "count"])
def test_nonempty_count_does_not_clean_rows_for_another_metric(operation: str) -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(
            parsed(b"region,product,revenue\nA,x,\n"),
            configuration(metrics=[metric("count_nonempty", output="present"), metric(operation)]),
        )
    assert caught.value.code == "METRIC_VALUE_MISSING"


@pytest.mark.parametrize("change", [{"rows": [["A", "x", None]]}, {"rows": [["A", "x"]]}])
def test_null_and_structurally_missing_cells_remain_invalid(change: dict[str, Any]) -> None:
    source = parsed(b"region,product,revenue\nA,x,1\n")
    source.update(change)
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(source, configuration(metrics=[metric("count_nonempty")]))
    assert caught.value.code == "TABLE_PROFILE_INVALID"


@pytest.mark.parametrize("operation", ["sum", "count", "count_nonempty", "min", "max", "average"])
def test_global_empty_source_keeps_explicit_failure(operation: str) -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(
            parsed(b"region,product,revenue\n"),
            configuration(group_by=[], metrics=[metric(operation)]),
        )
    assert caught.value.code == "TABLE_EMPTY"


@pytest.mark.parametrize("operation", ["sum", "count_nonempty"])
def test_global_currency_isolation_applies_to_all_metrics(operation: str) -> None:
    source = parse_csv(
        b"region,revenue,currency\nA,1.00,USD\nB,2.00,EUR\n", ["region", "revenue"], 100
    )
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(source, configuration(group_by=[], metrics=[metric(operation)]))
    assert caught.value.code == "MIXED_CURRENCIES"


def test_global_single_currency_metadata_and_exact_large_values_are_preserved() -> None:
    source = parse_csv(
        b"region,revenue,currency\nA,9007199254740993.10,USD\nB,-0.10,USD\n",
        ["region", "revenue"],
        100,
    )
    table, metrics = aggregate_table_v1_1(source, configuration(group_by=[]))
    assert metrics == [{"revenue_total": "9007199254740993.00"}]
    assert table["metadata"]["currency"] == "USD"


def test_new_count_still_rejects_blank_grouping_values() -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(
            parsed(b"region,product,revenue\n,x,\n"),
            configuration(metrics=[metric("count_nonempty")]),
        )
    assert caught.value.code == "GROUP_VALUE_INVALID"


def test_global_limits_reject_instead_of_truncating_or_rounding() -> None:
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(parsed(), configuration(group_by=[]), inline_max_bytes=1)
    assert caught.value.code == "OUTPUT_LIMIT_EXCEEDED"
    with pytest.raises(TableError) as caught:
        aggregate_table_v1_1(
            parsed(b"region,product,revenue\nA,x,1\nA,x,0\nA,x,0\n"),
            configuration(group_by=[], metrics=[metric("average")]),
        )
    assert caught.value.code == "DECIMAL_AVERAGE_INEXACT"


def artifact_context(table: dict[str, Any]) -> tuple[NodeContext, Mock, str, str]:
    source_id, result_id = str(uuid4()), str(uuid4())
    io = Mock(spec=ArtifactIO)
    io.read.return_value = ArtifactData(
        source_id, TABLE_MEDIA_TYPE, "table-json-v1", "source-table.json", serialize_table(table)
    )
    io.write.return_value = result_id
    return (
        NodeContext(uuid4(), uuid4(), uuid4(), uuid4(), artifacts=cast(ArtifactIO, io)),
        io,
        source_id,
        result_id,
    )


def test_new_handler_stages_complete_metrics_with_bounded_preview() -> None:
    context, io, source_id, result_id = artifact_context(parsed())
    result = handlers.aggregate_v1_1(
        {"table_artifact": source_id}, configuration(group_by=[], preview_rows=0), context
    )
    assert result == {"table_artifact": result_id, "metrics": [{"revenue_total": "0.30"}]}
    io.read.assert_called_once_with(source_id)
    args = io.write.call_args.args
    assert args[:3] == ("table", TABLE_MEDIA_TYPE, "aggregate-table.json")
    stored = deserialize_table(args[3])
    assert stored["rows"] == [["0.30"]]
    assert args[4]["rows"] == [] and args[4]["row_count"] == 1
    assert args[4]["truncated"] is True


def test_new_handler_rejects_wrong_profile_before_decoding() -> None:
    context, io, source_id, _ = artifact_context(parsed())
    io.read.return_value = ArtifactData(source_id, TABLE_MEDIA_TYPE, "csv-upload-v1", "x", b"x")
    with pytest.raises(KernelError) as caught:
        handlers.aggregate_v1_1({"table_artifact": source_id}, configuration(group_by=[]), context)
    assert caught.value.code == "TYPED_TABLE_REQUIRED"
    io.write.assert_not_called()


def test_new_installed_handler_executes_under_trusted_child_protocol() -> None:
    context, io, source_id, result_id = artifact_context(
        parsed(b"region,product,revenue\nA,,0.10\nB,present,0.20\n")
    )
    document = definition()
    aggregate = document["nodes"][1]
    aggregate["type_version"] = "1.1.0"
    aggregate["config"] = configuration(
        group_by=[],
        metrics=[metric("sum", output="total"), metric("count_nonempty", "product", "present")],
    )
    kernel = registry.installed_kernel()
    snapshot = publication_snapshot(document, 1, kernel.installed_implementations())
    assert (
        next(pin for pin in snapshot.pinned_dependencies if pin["type"] == "table.aggregate")[
            "type_version"
        ]
        == "1.1.0"
    )
    result = ProcessExecutor().run(
        kernel,
        document,
        aggregate["id"],
        {"table_artifact": source_id},
        context,
        timeout_seconds=15,
        heartbeat=lambda: True,
        heartbeat_seconds=0.1,
        shutdown_grace_seconds=0.1,
        artifact_io=cast(ArtifactIO, io),
    )
    assert result == {"table_artifact": result_id, "metrics": [{"total": "0.30", "present": 1}]}
    assert deserialize_table(io.write.call_args.args[3])["rows"] == [["0.30", 1]]
