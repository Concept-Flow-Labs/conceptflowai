"""Installed pure report nodes using only the scoped node artifact capability."""

from typing import Any, Literal

from conceptflowai.artifacts.formats import XLSX_MEDIA_TYPE, XLSX_UPLOAD_PROFILE
from conceptflowai.runtime.context import ArtifactIO
from conceptflowai.runtime.kernel import KernelError, NodeContext

TABLE_MEDIA_TYPE = "application/vnd.conceptflowai.table+json"
PDF_MEDIA_TYPE = "application/pdf"


def _io(context: NodeContext) -> ArtifactIO:
    context.checkpoint()
    if context.artifacts is None:
        raise KernelError("ARTIFACT_IO_UNAVAILABLE")
    return context.artifacts


def read_csv(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    from conceptflowai.nodes.tables import parse_csv, serialize_table, table_preview

    io = _io(context)
    source = io.read(inputs["artifact_id"])
    if source.media_type != "text/csv" or source.profile != "csv-upload-v1":
        raise KernelError("CSV_SOURCE_REQUIRED")
    table = parse_csv(source.data, config["required_columns"], config["max_rows"])
    table["metadata"]["source_file_name"] = source.file_name
    table["metadata"]["source_artifact_id"] = source.artifact_id
    context.checkpoint()
    identifier = io.write(
        "table", TABLE_MEDIA_TYPE, "parsed-table.json", serialize_table(table), table_preview(table)
    )
    return {"table_artifact": identifier}


def read_xlsx(
    inputs: dict[str, Any],
    config: dict[str, Any],
    context: NodeContext,
) -> dict[str, Any]:
    from conceptflowai.nodes.tables import parse_xlsx, serialize_table, table_preview

    io = _io(context)
    source = io.read(inputs["artifact_id"])
    if source.media_type != XLSX_MEDIA_TYPE or source.profile != XLSX_UPLOAD_PROFILE:
        raise KernelError("XLSX_SOURCE_REQUIRED")
    table = parse_xlsx(
        source.data,
        config["required_columns"],
        config["max_rows"],
        config["sheet_name"],
        config["header_row"],
    )
    table["metadata"]["source_file_name"] = source.file_name
    table["metadata"]["source_artifact_id"] = source.artifact_id
    context.checkpoint()
    identifier = io.write(
        "table",
        TABLE_MEDIA_TYPE,
        "parsed-table.json",
        serialize_table(table),
        table_preview(table),
    )
    return {"table_artifact": identifier}


def aggregate(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    return _aggregate(inputs, config, context, type_version="1.0.0")


def filter_rows(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    from conceptflowai.nodes.filtering import filter_table
    from conceptflowai.nodes.tables import deserialize_table, serialize_table, table_preview

    io = _io(context)
    source = io.read(inputs["table_artifact"])
    if source.media_type != TABLE_MEDIA_TYPE or source.profile != "table-json-v1":
        raise KernelError("TYPED_TABLE_REQUIRED")
    result = filter_table(deserialize_table(source.data), config)
    context.checkpoint()
    identifier = io.write(
        "table",
        TABLE_MEDIA_TYPE,
        "filtered-table.json",
        serialize_table(result.table),
        table_preview(result.table),
    )
    return {
        "table_artifact": identifier,
        "input_row_count": result.input_row_count,
        "matched_row_count": result.matched_row_count,
        "excluded_row_count": result.excluded_row_count,
    }


def aggregate_v1_1(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    return _aggregate(inputs, config, context, type_version="1.1.0")


def _aggregate(
    inputs: dict[str, Any],
    config: dict[str, Any],
    context: NodeContext,
    *,
    type_version: Literal["1.0.0", "1.1.0"],
) -> dict[str, Any]:
    from conceptflowai.nodes.tables import (
        aggregate_table,
        aggregate_table_v1_1,
        deserialize_table,
        serialize_table,
        table_preview,
    )

    io = _io(context)
    source = io.read(inputs["table_artifact"])
    if source.media_type != TABLE_MEDIA_TYPE or source.profile != "table-json-v1":
        raise KernelError("TYPED_TABLE_REQUIRED")
    calculate = aggregate_table if type_version == "1.0.0" else aggregate_table_v1_1
    table, metrics = calculate(deserialize_table(source.data), config)
    context.checkpoint()
    identifier = io.write(
        "table",
        TABLE_MEDIA_TYPE,
        "aggregate-table.json",
        serialize_table(table),
        table_preview(table, config["preview_rows"]),
    )
    return {"table_artifact": identifier, "metrics": metrics}


def render_pdf(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    from conceptflowai.nodes.pdf import render_report

    if config["template_id"] != "sales_digest_v1":
        raise KernelError("REPORT_TEMPLATE_UNAVAILABLE")
    io = _io(context)
    info = io.metadata()
    data = render_report(inputs["metrics"], info)
    context.checkpoint()
    identifier = io.write(
        "report",
        PDF_MEDIA_TYPE,
        "workflow-report.pdf",
        data,
        {
            "kind": "pdf",
            "template_id": "sales_digest_v1",
            "source_row_count": info.get("source_row_count"),
            "metric_rows": len(inputs["metrics"]),
        },
    )
    return {"artifact_id": identifier}


def artifact_output(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    artifact = _io(context).read(inputs["artifact_id"])
    if artifact.media_type != PDF_MEDIA_TYPE or artifact.profile != "pdf-report-v1":
        raise KernelError("REPORT_PDF_REQUIRED")
    return {"artifact_id": artifact.artifact_id}
