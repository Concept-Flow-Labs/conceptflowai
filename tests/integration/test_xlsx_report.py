"""Real private workbook upload/scanning and nested-parser PDF execution."""

import hashlib
import io
import json
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pypdf import PdfReader

from conceptflowai.artifacts.formats import XLSX_MEDIA_TYPE
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import EXPECTED, Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_workflow_api import headers
from tests.integration.xlsx_fixture import SHEET, workbook_bytes

pytestmark = pytest.mark.integration
ROOT = Path(__file__).parents[2]


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


def upload(report: Journey) -> str:
    data = workbook_bytes()
    reserved = report.client.post(
        "/api/v1/artifacts/uploads",
        json={
            "workspace_id": str(report.workspace_id),
            "file_name": "exact-sales.xlsx",
            "media_type": XLSX_MEDIA_TYPE,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        headers=headers(report.client, key=uuid4().hex),
    )
    assert reserved.status_code == 201, reserved.text
    body = reserved.json()
    response = httpx.put(
        body["upload_url"],
        content=data,
        headers=body["upload_headers"],
        timeout=10,
        trust_env=False,
    )
    assert response.status_code == 200
    identifier = str(body["artifact"]["id"])
    assert (
        report.client.post(
            f"/api/v1/artifacts/{identifier}/complete", headers=headers(report.client)
        ).status_code
        == 202
    )
    assert report.scanner.run_once()
    artifact = report.client.get(f"/api/v1/artifacts/{identifier}")
    assert artifact.json()["state"] == "READY", artifact.text
    assert artifact.json()["media_type"] == XLSX_MEDIA_TYPE
    return identifier


def accept(report: Journey, source_id: str, *, sheet_name: str = SHEET) -> tuple[str, str]:
    graph = json.loads(
        (ROOT / "packages/workflow-schema/fixtures/sales-workbook.valid.json").read_text()
    )
    graph["nodes"][0]["config"]["sheet_name"] = sheet_name
    created = report.client.post(
        f"/api/v1/workspaces/{report.workspace_id}/workflows",
        json={"name": "Workbook report acceptance", "definition": graph},
        headers=headers(report.client, key=uuid4().hex),
    )
    assert created.status_code == 201, created.text
    workflow_id = created.json()["workflow"]["id"]
    published = report.client.post(
        f"/api/v1/workflows/{workflow_id}/publish",
        headers=headers(report.client, created.headers["etag"], uuid4().hex),
    )
    assert published.status_code == 201, published.text
    accepted = report.client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"revision": 1, "inputs": {"sales_file": source_id}},
        headers=headers(report.client, key=uuid4().hex),
    )
    assert accepted.status_code == 202, accepted.text
    return accepted.json()["id"], workflow_id


def test_real_xlsx_selection_exact_totals_and_private_pdf(journey: Journey) -> None:
    source_id = upload(journey)
    inspection = journey.client.get(f"/api/v1/artifacts/{source_id}/preview").json()
    assert inspection["format"] == "xlsx" and inspection["default_sheet"] is None
    assert {sheet["name"] for sheet in inspection["sheets"]} == {SHEET, "Lookup"}
    selected = journey.client.get(
        f"/api/v1/artifacts/{source_id}/preview", params={"sheet_name": SHEET, "header_row": 2}
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["columns"] == ["region", "product", "revenue"]
    assert selected.json()["row_count"] == 5
    assert selected.json()["rows"][3][-1] == "9007199254740993.01"
    invalid = journey.client.get(
        f"/api/v1/artifacts/{source_id}/preview", params={"sheet_name": SHEET, "header_row": 1}
    )
    assert invalid.status_code == 422
    run_id, _ = accept(journey, source_id)
    journey.complete()
    result = journey.client.get(f"/api/v1/runs/{run_id}")
    assert result.json()["state"] == "SUCCEEDED", result.text
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    aggregate = next(step for step in steps if step["node_id"] == "aggregate")
    detail = journey.client.get(f"/api/v1/runs/{run_id}/steps/{aggregate['id']}").json()
    assert detail["output"]["metrics"] == EXPECTED
    pdf = journey.download(result.json()["outputs"]["report"])
    assert pdf.startswith(b"%PDF-")
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "9007199254740993.10" in text and "0.30" in text


def test_missing_worksheet_fails_without_publishing_generated_outputs(journey: Journey) -> None:
    source_id = upload(journey)
    run_id, _ = accept(journey, source_id, sheet_name="Missing")
    journey.complete()
    result = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert result["state"] == "FAILED" and result["outputs"] is None
    assert result["error_code"] == "XLSX_SHEET_NOT_FOUND"


def test_upload_filename_and_content_type_must_agree(journey: Journey) -> None:
    data = workbook_bytes()
    result = journey.client.post(
        "/api/v1/artifacts/uploads",
        json={
            "workspace_id": str(journey.workspace_id),
            "file_name": "disguised.csv",
            "media_type": XLSX_MEDIA_TYPE,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert result.status_code == 422
