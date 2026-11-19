"""Report provenance follows the bound producer rather than unrelated inputs."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from conceptflowai.artifacts.generated import TABLE_MEDIA_TYPE
from conceptflowai.nodes.tables import parse_csv, serialize_table
from tests.unit.test_report_io import broker, claimed, record


def test_parent_preserves_source_filename_in_trusted_table_preview() -> None:
    capability, generated, _ = broker(claimed("file.read_csv"))
    table = parse_csv(b"region,revenue\nNorth,0.10\n", ["region", "revenue"], 10)
    table["metadata"]["source_file_name"] = "branch-a.csv"
    generated.stage.return_value = record(uuid4())
    capability.write("table", TABLE_MEDIA_TYPE, "parsed-table.json", serialize_table(table), {})
    assert generated.stage.call_args.args[7]["source_file_name"] == "branch-a.csv"


def test_report_uses_exact_bound_branch_filename_counts_currency_and_columns() -> None:
    item = claimed("report.render_pdf")
    aggregate_id, unrelated_id, table_id = "aggregate-a", "aggregate-b", uuid4()
    document: dict[str, Any] = item.run.definition
    document["nodes"][0]["inputs"] = {
        "metrics": {"source": "node", "node_id": aggregate_id, "pointer": "/metrics"}
    }
    for identifier in (aggregate_id, unrelated_id):
        document["nodes"].append(
            {
                "id": identifier,
                "type": "table.aggregate",
                "config": {"group_by": ["region"], "metrics": [{"output": "total"}]},
            }
        )
    item = replace(item, prior_outputs={aggregate_id: {"table_artifact": str(table_id)}})
    capability, generated, _ = broker(item)
    generated.report_metadata.return_value = {
        "source_file_names": ["branch-a.csv", "unrelated-b.csv"],
        "workflow_revision": 2,
        "run_id": str(item.run.id),
        "run_started_at": "2026-11-19T00:00:00+00:00",
        "columns": [],
    }
    generated.read_authorized.return_value = SimpleNamespace(
        preview={"source_file_name": "branch-a.csv", "source_row_count": 8, "currency": "EUR"}
    )
    metadata = capability.metadata()
    assert metadata["source_file_name"] == "branch-a.csv"
    assert metadata["source_row_count"] == 8
    assert metadata["currency"] == "EUR"
    assert metadata["columns"] == ["region", "total"]
    generated.read_authorized.assert_called_once_with(item.step.id, item.lease_token, table_id)
