"""Each installed catalog recipe reaches exact private PDF only after explicit setup."""

import csv
import hashlib
import io
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook
from pypdf import PdfReader
from sqlalchemy import Engine

from conceptflowai.artifacts.formats import XLSX_MEDIA_TYPE
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import DATA, EXPECTED, Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_template_catalog import VERSIONS, body, endpoint, version
from tests.integration.test_workflow_api import headers
from tests.integration.test_workflow_portability import assert_only_new_draft, resource_counts
from tests.integration.test_workflow_portability import identity_database as identity_database

pytestmark = pytest.mark.integration
COUNT_DATA = (
    b"region,product,revenue\nNorth,Widget,0.10\nSouth,,0.20\nWest,   ,-0.10\nEast,0,0.00\n"
)


def upload_workbook(journey: Journey) -> str:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Sales data"
    # Strings retain the independent decimal source exactly, including values
    # beyond binary floating-point precision. XLSX decimal strings are supported.
    for row in csv.reader(io.StringIO(DATA.decode("utf-8"))):
        sheet.append(row)
    output = io.BytesIO()
    book.save(output)
    data = output.getvalue()
    reserved = journey.client.post(
        "/api/v1/artifacts/uploads",
        json={
            "workspace_id": str(journey.workspace_id),
            "file_name": "catalog-sales.xlsx",
            "media_type": XLSX_MEDIA_TYPE,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert reserved.status_code == 201, reserved.text
    upload = reserved.json()
    submitted = httpx.put(
        upload["upload_url"],
        headers=upload["upload_headers"],
        content=data,
        trust_env=False,
        timeout=10,
    )
    assert submitted.status_code == 200
    artifact_id = str(upload["artifact"]["id"])
    completed = journey.client.post(
        f"/api/v1/artifacts/{artifact_id}/complete", headers=headers(journey.client)
    )
    assert completed.status_code == 202, completed.text
    assert journey.scanner.run_once()
    artifact = journey.client.get(f"/api/v1/artifacts/{artifact_id}")
    assert artifact.status_code == 200 and artifact.json()["state"] == "READY", artifact.text
    return artifact_id


@pytest.mark.usefixtures("listed_catalog")
@pytest.mark.parametrize("template,number,identifier,aggregate_version", VERSIONS)
def test_catalog_copy_explicit_publish_and_new_source_produce_exact_private_pdf(
    journey: Journey,
    admin_engine: Engine,
    template: str,
    number: str,
    identifier: str,
    aggregate_version: str,
) -> None:
    selected = version(journey.client, template, number)
    assert selected["compatibility"] == "ready"
    destination = str(journey.workspace_id)
    before = resource_counts(admin_engine, destination)
    created = journey.client.post(
        endpoint(identifier),
        json=body(destination, selected, "Catalog private report"),
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert created.status_code == 201, created.text
    workflow_id = created.json()["workflow"]["id"]
    assert created.json()["workflow"]["published_revision"] is None
    assert created.json()["draft"]["definition"]["revision"] == 0
    aggregate = next(
        node
        for node in created.json()["draft"]["definition"]["nodes"]
        if node["type"] == "table.aggregate"
    )
    assert aggregate["type_version"] == aggregate_version
    assert_only_new_draft(before, resource_counts(admin_engine, destination))
    assert journey.client.get(f"/api/v1/workflows/{workflow_id}/runs").json() == []
    published = journey.client.post(
        f"/api/v1/workflows/{workflow_id}/publish",
        headers=headers(journey.client, created.headers["etag"], uuid4().hex),
    )
    assert published.status_code == 201 and published.json()["revision"] == 1, published.text
    assert published.json()["execution_available"] is True
    missing_input = journey.client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"revision": 1, "inputs": {}},
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert missing_input.status_code == 422, missing_input.text
    assert resource_counts(admin_engine, destination)["runs"] == before["runs"]
    if template.startswith("xlsx"):
        source_id = upload_workbook(journey)
        source_name = "catalog-sales.xlsx"
    else:
        source_id = journey.upload(COUNT_DATA if template == "csv-sales-totals" else DATA)
        source_name = "exact-sales.csv"
    accepted = journey.client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"revision": 1, "inputs": {"sales_file": source_id}},
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert accepted.status_code == 202, accepted.text
    run_id = accepted.json()["id"]
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}")
    assert run.status_code == 200 and run.json()["state"] == "SUCCEEDED", run.text
    assert run.json()["workflow_id"] == workflow_id
    assert run.json()["inputs"] == {"sales_file": source_id}
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    aggregate_step = next(step for step in steps if step["node_id"] == "aggregate")
    detail = journey.client.get(f"/api/v1/runs/{run_id}/steps/{aggregate_step['id']}")
    expected = (
        [{"revenue_total": "0.20", "product_count": 2}]
        if template == "csv-sales-totals"
        else EXPECTED
    )
    assert detail.json()["output"]["metrics"] == expected
    pdf = journey.download(run.json()["outputs"]["report"])
    assert pdf.startswith(b"%PDF-")
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    for required in ("Workflow report", source_name, run_id):
        assert required in text
    for value in (
        ("0.20",) if template == "csv-sales-totals" else ("9007199254740993.10", "0.30", "-0.10")
    ):
        assert value in text
    assert resource_counts(admin_engine, destination)["runs"] == before["runs"] + 1
