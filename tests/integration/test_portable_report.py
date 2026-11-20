"""Actual private portable-report execution, separate from metadata-only acceptance."""

import io
from uuid import uuid4

import pytest
from pypdf import PdfReader
from sqlalchemy import Engine

from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import EXPECTED, Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_workflow_api import headers
from tests.integration.test_workflow_portability import (
    assert_only_new_draft,
    capture,
    endpoint,
    import_body,
    preview,
    resource_counts,
)
from tests.integration.test_workflow_portability import identity_database as identity_database

pytestmark = pytest.mark.integration


def test_standard_export_import_requires_explicit_publication_and_fresh_private_report(
    journey: Journey, admin_engine: Engine
) -> None:
    original_file = journey.upload()
    original_run, source_id = journey.accept(original_file)
    journey.complete()
    assert journey.client.get(f"/api/v1/runs/{original_run}").json()["state"] == "SUCCEEDED"
    captured = capture(journey.client, source_id)
    assert (
        original_file not in captured and original_run not in captured and source_id not in captured
    )
    destination = str(journey.workspace_id)
    before = resource_counts(admin_engine, destination)
    reviewed = preview(journey.client, destination, captured)
    assert reviewed["ready_for_report_editor"] is True
    assert reviewed["required_inputs"] == ["sales_file"]
    response = journey.client.post(
        endpoint(destination),
        json=import_body(captured, name="Imported exact report"),
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert response.status_code == 201, response.text
    imported_id = response.json()["workflow"]["id"]
    assert imported_id != source_id and response.json()["workflow"]["published_revision"] is None
    assert response.json()["workflow"]["name"] == "Imported exact report"
    assert response.json()["draft"]["definition"]["revision"] == 0
    assert_only_new_draft(before, resource_counts(admin_engine, destination))
    assert journey.client.get(f"/api/v1/workflows/{imported_id}/revisions").json() == []
    published = journey.client.post(
        f"/api/v1/workflows/{imported_id}/publish",
        headers=headers(journey.client, response.headers["etag"], uuid4().hex),
    )
    assert published.status_code == 201 and published.json()["revision"] == 1, published.text
    assert published.json()["execution_available"] is True
    fresh_file = journey.upload()
    assert fresh_file != original_file
    accepted = journey.client.post(
        f"/api/v1/workflows/{imported_id}/runs",
        json={"revision": 1, "inputs": {"sales_file": fresh_file}},
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert accepted.status_code == 202, accepted.text
    run_id = str(accepted.json()["id"])
    assert run_id != original_run
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}")
    assert run.status_code == 200 and run.json()["state"] == "SUCCEEDED", run.text
    assert run.json()["workflow_id"] == imported_id
    assert run.json()["inputs"] == {"sales_file": fresh_file}
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    aggregate = next(step for step in steps if step["node_id"] == "aggregate")
    details = journey.client.get(f"/api/v1/runs/{run_id}/steps/{aggregate['id']}").json()
    assert details["output"]["metrics"] == EXPECTED
    pdf = journey.download(run.json()["outputs"]["report"])
    text_output = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    for expected in (
        "Workflow report",
        "exact-sales.csv",
        "9007199254740993.10",
        "0.30",
        "-0.10",
        run_id,
    ):
        assert expected in text_output
    assert resource_counts(admin_engine, destination)["runs"] == before["runs"] + 1
