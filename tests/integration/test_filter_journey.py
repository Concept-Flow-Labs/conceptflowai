"""Real filtered CSV artifacts, exact PDF scope and private promotion fences."""

from __future__ import annotations

import copy
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import Engine, func, insert, select

from conceptflowai.api.app import create_app
from conceptflowai.artifacts.generated import GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.nodes import handlers
from conceptflowai.runtime.artifact_io import ArtifactBroker
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.runtime.repository import Claim, RunRepository, RuntimeJobs
from conceptflowai.tenancy.models import Membership
from conceptflowai.workflows.documents import canonical_hash
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_identity_api import Limiter, Provider, sign_in
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_workflow_api import headers

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
JsonObject = dict[str, Any]


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


def accept_filtered(
    fixture: Journey, artifact_id: str, config: JsonObject | None = None
) -> tuple[str, str]:
    definition = json.loads(
        (ROOT / "packages/workflow-schema/fixtures/filtered-sales-report.valid.json").read_text()
    )
    if config is not None:
        next(node for node in definition["nodes"] if node["type"] == "table.filter")["config"] = (
            copy.deepcopy(config)
        )
    created = fixture.client.post(
        f"/api/v1/workspaces/{fixture.workspace_id}/workflows",
        json={
            "name": "Filtered exact report journey",
            "description": "Bounded synthetic fixture data",
            "definition": definition,
        },
        headers=headers(fixture.client, key=uuid4().hex),
    )
    assert created.status_code == 201, created.text
    workflow_id = str(created.json()["workflow"]["id"])
    validation = fixture.client.post(
        f"/api/v1/workflows/{workflow_id}/validate", headers=headers(fixture.client)
    )
    assert validation.status_code == 200 and validation.json()["publishable"] is True, (
        validation.text
    )
    published = fixture.client.post(
        f"/api/v1/workflows/{workflow_id}/publish",
        headers=headers(fixture.client, created.headers["etag"], uuid4().hex),
    )
    assert published.status_code == 201, published.text
    accepted = fixture.client.post(
        f"/api/v1/workflows/{workflow_id}/runs",
        json={"revision": 1, "inputs": {"sales_file": artifact_id}},
        headers=headers(fixture.client, key=uuid4().hex),
    )
    assert accepted.status_code == 202, accepted.text
    return str(accepted.json()["id"]), workflow_id


def filter_config(value: str = "North", *, mode: str = "all") -> JsonObject:
    return {
        "mode": mode,
        "predicates": [
            {"column": "region", "type": "text", "operator": "eq", "value": value},
            {"column": "revenue", "type": "decimal", "operator": "gte", "value": "0"},
        ],
    }


def filter_claim(fixture: Journey, run_id: str) -> tuple[RuntimeJobs, Claim]:
    assert fixture.runtime.run_once()
    jobs = RuntimeJobs(fixture.worker_engine)
    claim = jobs.claim("filtered-fixture-manual")
    assert claim is not None and claim.run.id == UUID(run_id) and claim.step.node_id == "filter"
    return jobs, claim


def stage_filter(
    fixture: Journey, claim: Claim, generated: GeneratedArtifacts | None = None
) -> tuple[JsonObject, ArtifactBroker]:
    service = generated or GeneratedArtifacts(fixture.worker_engine)
    broker = ArtifactBroker(claim, service, fixture.objects.api)
    node = next(node for node in claim.run.definition["nodes"] if node["id"] == "filter")
    output = handlers.filter_rows(
        {"table_artifact": claim.prior_outputs["parse"]["table_artifact"]},
        node["config"],
        NodeContext(
            claim.run.id,
            claim.run.workspace_id,
            claim.step.id,
            claim.attempt_id,
            artifacts=broker,
        ),
    )
    return output, broker


def test_real_filter_creates_exact_private_artifact_and_truthful_two_of_five_pdf(
    journey: Journey, runtime_engine: Engine
) -> None:
    source_id = journey.upload()
    run_id, _ = accept_filtered(journey, source_id)
    source = ArtifactRepository(runtime_engine).get(journey.user_id, UUID(source_id))
    assert source is not None
    # Current-object replacement cannot change the accepted immutable input version.
    journey.objects.admin.put_object(
        Bucket=journey.objects.bucket,
        Key=source.object_key,
        Body=b"wrong,current,bytes",
        ContentType="text/csv",
    )
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}")
    assert run.status_code == 200 and run.json()["state"] == "SUCCEEDED", run.text
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    assert [step["node_id"] for step in steps] == [
        "parse",
        "filter",
        "aggregate",
        "pdf",
        "download",
    ]
    filter_step = next(step for step in steps if step["node_id"] == "filter")
    output = journey.client.get(f"/api/v1/runs/{run_id}/steps/{filter_step['id']}").json()["output"]
    assert {key: value for key, value in output.items() if key != "table_artifact"} == {
        "input_row_count": 5,
        "matched_row_count": 2,
        "excluded_row_count": 3,
    }
    filtered = json.loads(journey.download(output["table_artifact"]))
    assert filtered["rows"] == [["North", "A", "0.10"], ["North", "B", "0.20"]]
    assert filtered["metadata"]["filter_provenance"]["retained_row_ordinals"] == [1, 2]
    preview = journey.client.get(f"/api/v1/artifacts/{output['table_artifact']}/preview").json()
    assert preview["selection"] == {
        "schema_version": "1.0",
        "input_row_count": 5,
        "matched_row_count": 2,
        "excluded_row_count": 3,
    }
    for field in [
        "filter_provenance",
        "retained_row_ordinals",
        "config_sha256",
        "source_provenance",
    ]:
        assert field not in json.dumps(preview)
    report = journey.download(run.json()["outputs"]["report"])
    content = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(report)).pages)
    assert "Filtered rows: 2 of 5; no temporal filter" in content
    assert "0.30" in content and "Source rows: 5" in content and "all rows" not in content


def test_real_filter_all_matches_still_labels_filtered_scope(journey: Journey) -> None:
    configuration = {
        "mode": "all",
        "predicates": [{"column": "region", "type": "text", "operator": "contains", "value": ""}],
    }
    run_id, _ = accept_filtered(journey, journey.upload(), configuration)
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "SUCCEEDED", run
    content = "\n".join(
        page.extract_text()
        for page in PdfReader(io.BytesIO(journey.download(run["outputs"]["report"]))).pages
    )
    assert "Filtered rows: 5 of 5; no temporal filter" in content
    assert "9007199254740993.10" in content and "-0.10" in content
    assert "all rows" not in content


@pytest.mark.parametrize(
    "configuration,data,code,failed_node",
    [
        (
            filter_config("Absent"),
            b"region,product,revenue\nSouth,A,1\n",
            "TABLE_EMPTY",
            "aggregate",
        ),
        (
            filter_config(),
            b"region,product,revenue\nSouth,A,private-invalid\n",
            "DECIMAL_VALUE_INVALID",
            "filter",
        ),
    ],
)
def test_real_empty_or_invalid_filter_never_creates_a_successful_pdf(
    journey: Journey,
    admin_engine: Engine,
    configuration: JsonObject,
    data: bytes,
    code: str,
    failed_node: str,
) -> None:
    run_id, _ = accept_filtered(journey, journey.upload(data), configuration)
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "FAILED" and run["error_code"] == code
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    failed = next(step for step in steps if step["node_id"] == failed_node)
    detail = journey.client.get(f"/api/v1/runs/{run_id}/steps/{failed['id']}").json()
    assert failed["state"] == "FAILED"
    if failed_node == "filter":
        assert detail["error_details"] == {"row": 2, "column": 3}
        assert "private-invalid" not in json.dumps(detail)
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(Artifact.id).where(
                    Artifact.generated_run_id == UUID(run_id),
                    Artifact.media_type == "application/pdf",
                )
            )
            is None
        )
        assert (
            connection.scalar(
                select(Artifact.id).where(
                    Artifact.generated_step_id == UUID(failed["id"]), Artifact.state == "READY"
                )
            )
            is None
        )


def test_filtered_artifact_and_report_remain_private_from_same_workspace_admin(
    journey: Journey, runtime_engine: Engine, admin_engine: Engine
) -> None:
    run_id, _ = accept_filtered(journey, journey.upload())
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "SUCCEEDED", run
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    filter_step = next(step for step in steps if step["node_id"] == "filter")
    filtered_id = journey.client.get(f"/api/v1/runs/{run_id}/steps/{filter_step['id']}").json()[
        "output"
    ]["table_artifact"]
    with TestClient(
        create_app(
            journey.settings,
            database_engine=runtime_engine,
            object_storage=journey.objects.api,
            identity_provider=Provider(),
            login_limiter=Limiter(),
        ),
        base_url="https://localhost:8000",
    ) as outsider:
        identity = sign_in(outsider)
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=journey.workspace_id,
                    user_id=UUID(str(identity["user_id"])),
                    role="admin",
                )
            )
        for identifier in [filtered_id, run["outputs"]["report"]]:
            for suffix in ["", "/preview", "/download"]:
                assert outsider.get(f"/api/v1/artifacts/{identifier}{suffix}").status_code == 404
        assert outsider.get(f"/api/v1/runs/{run_id}").status_code == 404


def test_real_filter_read_authorization_requires_exact_successful_producer(
    journey: Journey,
) -> None:
    run_id, _ = accept_filtered(journey, journey.upload())
    _jobs, claim = filter_claim(journey, run_id)
    generated = GeneratedArtifacts(journey.worker_engine)
    identifier = UUID(claim.prior_outputs["parse"]["table_artifact"])
    assert (
        generated.read_authorized(
            claim.step.id, claim.lease_token, identifier, producer_node_id="parse"
        ).id
        == identifier
    )
    with pytest.raises(KernelError) as caught:
        generated.read_authorized(
            claim.step.id, claim.lease_token, identifier, producer_node_id="aggregate"
        )
    assert caught.value.code == "ARTIFACT_UNAVAILABLE"


@pytest.mark.parametrize("bad_count", [3, True])
def test_real_filter_counter_tampering_cannot_promote_artifact(
    journey: Journey,
    runtime_engine: Engine,
    bad_count: Any,
) -> None:
    run_id, _ = accept_filtered(journey, journey.upload())
    jobs, claim = filter_claim(journey, run_id)
    assert jobs.mark_started(claim.step.id, claim.lease_token, canonical_hash(claim.prior_outputs))
    output, broker = stage_filter(journey, claim)
    replayed, replayed_broker = stage_filter(journey, claim)
    assert replayed == output
    assert replayed_broker.generated_artifact_ids == broker.generated_artifact_ids
    artifact_id = UUID(output["table_artifact"])
    assert ArtifactRepository(runtime_engine).get(journey.user_id, artifact_id) is None
    tampered = {**output, "matched_row_count": bad_count}
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            tampered,
            generated_artifact_ids=broker.generated_artifact_ids,
        )
        is False
    )
    assert ArtifactRepository(runtime_engine).get(journey.user_id, artifact_id) is None
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            output,
            generated_artifact_ids=broker.generated_artifact_ids,
        )
        is True
    )
    assert ArtifactRepository(runtime_engine).get(journey.user_id, artifact_id) is not None


def test_real_filter_new_artifact_is_charged_to_run_budget(
    journey: Journey,
    admin_engine: Engine,
) -> None:
    run_id, _ = accept_filtered(journey, journey.upload())
    _jobs, claim = filter_claim(journey, run_id)
    with admin_engine.connect() as connection:
        generated_bytes = connection.scalar(
            select(func.coalesce(func.sum(Artifact.expected_size_bytes), 0)).where(
                Artifact.generated_run_id == UUID(run_id)
            )
        )
    cap = sum(snapshot["size_bytes"] for snapshot in claim.run.artifact_snapshots) + int(
        generated_bytes or 0
    )
    with pytest.raises(KernelError) as caught:
        stage_filter(journey, claim, GeneratedArtifacts(journey.worker_engine, max_run_bytes=cap))
    assert caught.value.code == "ARTIFACT_BUDGET_EXCEEDED"
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(Artifact.id).where(Artifact.generated_step_id == claim.step.id)
            )
            is None
        )


def test_real_cancelled_filter_attempt_cannot_promote_staged_artifact(
    journey: Journey,
    runtime_engine: Engine,
) -> None:
    run_id, _ = accept_filtered(journey, journey.upload())
    jobs, claim = filter_claim(journey, run_id)
    assert jobs.mark_started(claim.step.id, claim.lease_token, canonical_hash(claim.prior_outputs))
    output, broker = stage_filter(journey, claim)
    repository = RunRepository(runtime_engine)
    current = repository.get(journey.user_id, UUID(run_id))
    repository.cancel(journey.user_id, UUID(run_id), current.state_version)
    assert (
        jobs.finish(
            claim.step.id,
            claim.lease_token,
            output,
            generated_artifact_ids=broker.generated_artifact_ids,
        )
        is False
    )
    assert (
        ArtifactRepository(runtime_engine).get(journey.user_id, UUID(output["table_artifact"]))
        is None
    )
