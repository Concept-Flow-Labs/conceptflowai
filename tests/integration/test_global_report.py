"""Real versioned aggregate reports through private uploads, workers and PDF IO."""

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pypdf import PdfReader
from sqlalchemy import Engine, select

from conceptflowai.artifacts.models import Artifact
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_workflow_api import headers
from tests.integration.test_xlsx_report import upload as upload_xlsx
from tests.integration.xlsx_fixture import SHEET

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
DATA = (
    b"region,product,revenue,currency\n"
    b'North,,0.10,USD\nNorth," \t ",0.20,USD\nSouth,0,-0.10,USD\n'
    b"West,false,9007199254740993.01,USD\nWest,text,0.09,USD\n"
)


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


def graph(
    *, version: str = "1.1.0", workbook: bool = False, metrics: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    fixture = "sales-workbook.valid.json" if workbook else "sales-report.valid.json"
    document: dict[str, Any] = json.loads(
        (ROOT / "packages/workflow-schema/fixtures" / fixture).read_text()
    )
    aggregate = document["nodes"][1]
    aggregate["type_version"] = version
    aggregate["config"]["group_by"] = [] if version == "1.1.0" else ["region"]
    aggregate["config"]["metrics"] = metrics or [
        {"column": "revenue", "operation": "sum", "output": "revenue_total"},
        {"column": "product", "operation": "count_nonempty", "output": "present_products"},
    ]
    if workbook:
        document["nodes"][0]["config"].update(sheet_name=SHEET, header_row=2)
    return document


def accept(report: Journey, source_id: str, document: dict[str, Any]) -> str:
    created = report.client.post(
        f"/api/v1/workspaces/{report.workspace_id}/workflows",
        json={"name": "Versioned aggregate acceptance", "definition": document},
        headers=headers(report.client, key=uuid4().hex),
    )
    assert created.status_code == 201, created.text
    workflow_id = created.json()["workflow"]["id"]
    validated = report.client.post(
        f"/api/v1/workflows/{workflow_id}/validate", headers=headers(report.client)
    )
    assert validated.status_code == 200 and validated.json()["publishable"] is True, validated.text
    published = report.client.post(
        f"/api/v1/workflows/{workflow_id}/publish",
        headers=headers(report.client, created.headers["etag"], uuid4().hex),
    )
    assert published.status_code == 201, published.text
    pin = next(
        item
        for item in published.json()["pinned_dependencies"]
        if item["type"] == "table.aggregate"
    )
    assert pin["type_version"] == document["nodes"][1]["type_version"]
    accepted = report.client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"revision": 1, "inputs": {"sales_file": source_id}},
        headers=headers(report.client, key=uuid4().hex),
    )
    assert accepted.status_code == 202, accepted.text
    return str(accepted.json()["id"])


def successful_output(report: Journey, run_id: str) -> tuple[dict[str, Any], str, str]:
    report.complete()
    result = report.client.get(f"/api/v1/runs/{run_id}")
    assert result.status_code == 200 and result.json()["state"] == "SUCCEEDED", result.text
    steps = report.client.get(f"/api/v1/runs/{run_id}/steps").json()
    assert all(step["state"] == "SUCCEEDED" for step in steps)
    aggregate = next(step for step in steps if step["node_id"] == "aggregate")
    detail = report.client.get(f"/api/v1/runs/{run_id}/steps/{aggregate['id']}")
    assert detail.status_code == 200, detail.text
    output = detail.json()["output"]
    table = json.loads(report.download(output["table_artifact"]))
    assert table["row_count"] == 1
    assert table["metadata"]["group_by"] == []
    report_id = str(result.json()["outputs"]["report"])
    pdf = report.download(report_id)
    assert pdf.startswith(b"%PDF-")
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    return table, text, report_id


def assert_no_failed_outputs(report: Journey, run_id: str, code: str, admin_engine: Engine) -> None:
    report.complete()
    result = report.client.get(f"/api/v1/runs/{run_id}")
    assert result.status_code == 200, result.text
    run = result.json()
    assert run["state"] == "FAILED" and run["error_code"] == code and run["outputs"] is None
    steps = report.client.get(f"/api/v1/runs/{run_id}/steps").json()
    aggregate = next(step for step in steps if step["node_id"] == "aggregate")
    assert aggregate["state"] == "FAILED"
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(Artifact.id).where(
                    Artifact.generated_step_id == UUID(aggregate["id"]), Artifact.state == "READY"
                )
            )
            is None
        )
        assert (
            connection.scalar(
                select(Artifact.id).where(
                    Artifact.generated_run_id == UUID(run_id),
                    Artifact.media_type == "application/pdf",
                )
            )
            is None
        )


def test_global_csv_exact_sum_and_explicit_nonempty_count_publish_private_pdf(
    journey: Journey,
) -> None:
    run_id = accept(journey, journey.upload(DATA), graph())
    table, text, report_id = successful_output(journey, run_id)
    assert table["rows"] == [["9007199254740993.30", 3]]
    assert table["columns"] == [
        {"name": "revenue_total", "type": "decimal", "nullable": False, "scale": 2},
        {"name": "present_products", "type": "integer", "nullable": False},
    ]
    assert table["metadata"]["input_row_count"] == 5
    assert table["metadata"]["currency"] == "USD"
    assert type(table["rows"][0][1]) is int
    for expected in ("9007199254740993.30", "present_products", "exact-sales.csv", run_id):
        assert expected in text
    assert "3" in text.split()
    details = journey.client.get(f"/api/v1/artifacts/{report_id}")
    assert details.status_code == 200 and details.json()["state"] == "READY", details.text
    assert details.json()["media_type"] == "application/pdf"
    # Issuing a signed link never makes the application's download endpoint anonymous.
    journey.client.cookies.clear()
    assert journey.client.get(f"/api/v1/artifacts/{report_id}/download").status_code == 401


def test_global_selected_xlsx_header_and_exact_values_reach_private_pdf(journey: Journey) -> None:
    source_id = upload_xlsx(journey)
    selected = journey.client.get(
        f"/api/v1/artifacts/{source_id}/preview", params={"sheet_name": SHEET, "header_row": 2}
    )
    assert selected.status_code == 200 and selected.json()["row_count"] == 5, selected.text
    run_id = accept(journey, source_id, graph(workbook=True))
    table, text, _ = successful_output(journey, run_id)
    assert table["rows"] == [["9007199254740993.30", 5]]
    assert table["metadata"]["sheet_name"] == SHEET
    assert table["metadata"]["header_row"] == 2
    assert table["metadata"]["source_format"] == "xlsx"
    assert "9007199254740993.30" in text and "exact-sales.xlsx" in text


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_count_remains_strict_for_both_versions(
    journey: Journey, admin_engine: Engine, version: str
) -> None:
    document = graph(
        version=version,
        metrics=[{"column": "revenue", "operation": "count", "output": "count"}],
    )
    run_id = accept(journey, journey.upload(b"region,product,revenue\nNorth,A,\n"), document)
    assert_no_failed_outputs(journey, run_id, "METRIC_VALUE_MISSING", admin_engine)
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    aggregate = next(step for step in steps if step["node_id"] == "aggregate")
    detail = journey.client.get(f"/api/v1/runs/{run_id}/steps/{aggregate['id']}").json()
    assert detail["error_details"] == {"row": 2, "column": 3}


def test_global_mixed_currencies_fail_without_ready_outputs(
    journey: Journey, admin_engine: Engine
) -> None:
    source = journey.upload(
        b"region,product,revenue,currency\nNorth,A,1.00,USD\nSouth,B,2.00,EUR\n"
    )
    run_id = accept(journey, source, graph())
    assert_no_failed_outputs(journey, run_id, "MIXED_CURRENCIES", admin_engine)


def test_global_nonempty_count_all_blank_source_returns_integer_zero(journey: Journey) -> None:
    document = graph(
        metrics=[{"column": "product", "operation": "count_nonempty", "output": "present"}]
    )
    run_id = accept(
        journey, journey.upload(b'region,product,revenue\nNorth,,1\nSouth," ",2\n'), document
    )
    table, text, _ = successful_output(journey, run_id)
    assert table["rows"] == [[0]] and type(table["rows"][0][0]) is int
    assert table["metadata"]["input_row_count"] == 2
    assert "present" in text and "0" in text.split()


def test_global_empty_source_fails_explicitly_instead_of_inventing_zero(
    journey: Journey, admin_engine: Engine
) -> None:
    run_id = accept(journey, journey.upload(b"region,product,revenue\n"), graph())
    assert_no_failed_outputs(journey, run_id, "TABLE_EMPTY", admin_engine)
