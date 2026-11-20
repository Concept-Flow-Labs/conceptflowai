"""An already admitted private report remains executable and downloadable after archive."""

import io
from uuid import uuid4

import pytest
from pypdf import PdfReader

from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import EXPECTED, Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_workflow_api import headers
from tests.integration.test_workflow_lifecycle import current, transition
from tests.integration.test_workflow_lifecycle import identity_database as identity_database

pytestmark = pytest.mark.integration


def test_queued_report_archives_then_completes_with_original_private_pdf(journey: Journey) -> None:
    source = journey.upload()
    run_id, workflow_id = journey.accept(source)
    before = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert before["state"] == "QUEUED"
    archived = transition(
        journey.client, workflow_id, current(journey.client, workflow_id)["lifecycle_etag"]
    )
    assert archived.status_code == 200, archived.text
    rejected = journey.client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"revision": 1, "inputs": {"sales_file": source}},
        headers=headers(journey.client, key=uuid4().hex),
    )
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "WORKFLOW_ARCHIVED"
    journey.complete()
    result = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert result["state"] == "SUCCEEDED" and result["workflow_id"] == workflow_id, {
        "state": result.get("state"),
        "error_code": result.get("error_code"),
    }
    assert (
        result["inputs"] == before["inputs"]
        and result["execution_hash"] == before["execution_hash"]
    )
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    aggregate = next(step for step in steps if step["node_id"] == "aggregate")
    details = journey.client.get(f"/api/v1/runs/{run_id}/steps/{aggregate['id']}").json()
    assert details["output"]["metrics"] == EXPECTED
    pdf = journey.download(result["outputs"]["report"])
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    for value in (
        "Workflow report",
        "exact-sales.csv",
        "0.30",
        "-0.10",
        "9007199254740993.10",
        run_id,
    ):
        assert value in text
    assert current(journey.client, workflow_id)["lifecycle_state"] == "ARCHIVED"
    assert journey.client.get(f"/api/v1/workflows/{workflow_id}/revisions/1").status_code == 200
