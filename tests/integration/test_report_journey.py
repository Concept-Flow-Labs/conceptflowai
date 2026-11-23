"""Real signed CSV upload, installed workers, exact totals and private PDF output."""

import hashlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pypdf import PdfReader
from pypdf.generic import DictionaryObject
from sqlalchemy import Engine, delete, insert, select, update

from conceptflowai.api.app import create_app
from conceptflowai.artifacts.generated import GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactJobs, ArtifactRepository
from conceptflowai.artifacts.worker import ArtifactWorker
from conceptflowai.config import RuntimeWorkerSettings, Settings
from conceptflowai.db import create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.artifact_io import ArtifactBroker
from conceptflowai.runtime.models import Run
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.tenancy.models import Membership
from tests.integration.test_identity_api import Limiter, Provider, sign_in
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_workflow_api import headers, workspace

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://localhost:8000"
DATA = (
    b"region,product,revenue\n"
    b"North,A,0.10\nNorth,B,0.20\nSouth,C,-0.10\n"
    b"West,Huge,9007199254740993.01\nWest,Small,0.09\n"
)
EXPECTED = [
    {"region": "North", "revenue_total": "0.30"},
    {"region": "South", "revenue_total": "-0.10"},
    {"region": "West", "revenue_total": "9007199254740993.10"},
]


def api_settings(url: str, objects: ObjectFixture) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(url),
        redis_url=SecretStr(os.environ.get("REDIS_URL", "redis://localhost:56379/0")),
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
        artifacts_enabled=True,
        report_nodes_enabled=True,
        object_store_endpoint=objects.endpoint,
        object_store_region="us-east-1",
        object_store_bucket=objects.bucket,
        object_store_access_key=SecretStr("conceptflowai-local"),
        object_store_secret_key=SecretStr("conceptflowai-object-local-secret"),
    )


@dataclass
class Journey:
    client: TestClient
    settings: Settings
    objects: ObjectFixture
    runtime: RuntimeWorker
    scanner: ArtifactWorker
    user_id: UUID
    workspace_id: UUID
    worker_engine: Engine

    def upload(self, data: bytes = DATA) -> str:
        reserved = self.client.post(
            "/api/v1/artifacts/uploads",
            json={
                "workspace_id": str(self.workspace_id),
                "file_name": "exact-sales.csv",
                "media_type": "text/csv",
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            },
            headers=headers(self.client, key=uuid4().hex),
        )
        assert reserved.status_code == 201, reserved.text
        body = reserved.json()
        uploaded = httpx.put(
            body["upload_url"],
            headers=body["upload_headers"],
            content=data,
            trust_env=False,
            timeout=10,
        )
        assert uploaded.status_code == 200
        artifact_id = body["artifact"]["id"]
        completed = self.client.post(
            f"/api/v1/artifacts/{artifact_id}/complete", headers=headers(self.client)
        )
        assert completed.status_code == 202, completed.text
        assert self.scanner.run_once()
        assert self.client.get(f"/api/v1/artifacts/{artifact_id}").json()["state"] == "READY"
        return str(artifact_id)

    def accept(self, artifact_id: str) -> tuple[str, str]:
        definition = json.loads(
            (ROOT / "packages/workflow-schema/fixtures/sales-report.valid.json").read_text()
        )
        created = self.client.post(
            f"/api/v1/workspaces/{self.workspace_id}/workflows",
            json={
                "name": "Exact report journey",
                "description": "Real fixture data",
                "definition": definition,
            },
            headers=headers(self.client, key=uuid4().hex),
        )
        assert created.status_code == 201, created.text
        workflow_id = created.json()["workflow"]["id"]
        validation = self.client.post(
            f"/api/v1/workflows/{workflow_id}/validate", headers=headers(self.client)
        )
        assert validation.status_code == 200 and validation.json()["publishable"] is True, (
            validation.text
        )
        published = self.client.post(
            f"/api/v1/workflows/{workflow_id}/publish",
            headers=headers(self.client, created.headers["etag"], uuid4().hex),
        )
        assert published.status_code == 201, published.text
        accepted = self.client.post(
            f"/api/v1/workflows/{workflow_id}/runs",
            json={"revision": 1, "inputs": {"sales_file": artifact_id}},
            headers=headers(self.client, key=uuid4().hex),
        )
        assert accepted.status_code == 202, accepted.text
        return str(accepted.json()["id"]), str(workflow_id)

    def complete(self) -> None:
        for _ in range(5):
            if not self.runtime.run_once():
                return

    def download(self, artifact_id: str) -> bytes:
        link = self.client.get(f"/api/v1/artifacts/{artifact_id}/download")
        assert link.status_code == 200, link.text
        downloaded = httpx.get(link.json()["url"], trust_env=False, timeout=10)
        assert downloaded.status_code == 200
        assert downloaded.headers["content-type"] == "application/octet-stream"
        assert downloaded.headers["content-disposition"].startswith("attachment;")
        return downloaded.content


@pytest.fixture
def journey(
    objects: ObjectFixture, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> Iterator[Journey]:
    settings = api_settings(runtime_database_url, objects)
    worker_engine = create_database_engine(
        admin_engine.url.set(
            username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
        ).render_as_string(hide_password=False)
    )
    scanner_engine = create_database_engine(
        admin_engine.url.set(
            username="conceptflowai_artifact_worker", password="conceptflowai-artifact-worker-local"
        ).render_as_string(hide_password=False)
    )
    generated = GeneratedArtifacts(worker_engine)
    worker_settings = RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=SecretStr(worker_engine.url.render_as_string(hide_password=False)),
        redis_url=settings.redis_url,
        runtime_lease_seconds=10,
        runtime_heartbeat_seconds=0.5,
        runtime_shutdown_grace_seconds=0.2,
    )
    try:
        with TestClient(
            create_app(
                settings,
                database_engine=runtime_engine,
                object_storage=objects.api,
                identity_provider=Provider(),
                login_limiter=Limiter(),
            ),
            base_url=ORIGIN,
        ) as client:
            identity = sign_in(client)
            user_id, workspace_id = UUID(str(identity["user_id"])), UUID(workspace(client))
            try:
                yield Journey(
                    client,
                    settings,
                    objects,
                    RuntimeWorker(
                        worker_settings,
                        RuntimeJobs(worker_engine),
                        installed_kernel(),
                        artifact_io_factory=lambda claim: ArtifactBroker(
                            claim, generated, objects.api
                        ),
                    ),
                    ArtifactWorker(settings, ArtifactJobs(scanner_engine), objects.worker),
                    user_id,
                    workspace_id,
                    worker_engine,
                )
            finally:
                with admin_engine.begin() as connection:
                    connection.execute(delete(Run).where(Run.initiator_user_id == user_id))
    finally:
        worker_engine.dispose()
        scanner_engine.dispose()


def test_real_report_journey_preserves_exact_decimal_figures_and_private_pdf(
    journey: Journey, runtime_engine: Engine, admin_engine: Engine
) -> None:
    source_id = journey.upload()
    run_id, _ = journey.accept(source_id)
    source = ArtifactRepository(runtime_engine).get(journey.user_id, UUID(source_id))
    assert source is not None
    # A later current-version overwrite cannot alter the accepted immutable input.
    journey.objects.admin.put_object(
        Bucket=journey.objects.bucket,
        Key=source.object_key,
        Body=b"wrong,current,bytes",
        ContentType="text/csv",
    )
    # Ordinary expiry blocks new access while the accepted run's bounded pin
    # still permits reading its exact original bytes through the broker.
    with admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == UUID(source_id))
            .values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
                upload_expires_at=datetime.now(UTC) - timedelta(seconds=2),
            )
        )
    assert journey.client.get(f"/api/v1/artifacts/{source_id}").status_code == 410
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}")
    assert run.status_code == 200 and run.json()["state"] == "SUCCEEDED", run.text
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    assert all(step["state"] == "SUCCEEDED" for step in steps)
    aggregate = journey.client.get(f"/api/v1/runs/{run_id}/steps/{steps[1]['id']}").json()
    assert aggregate["output"]["metrics"] == EXPECTED
    table_id = aggregate["output"]["table_artifact"]
    table = json.loads(journey.download(table_id))
    assert table["rows"] == [[record["region"], record["revenue_total"]] for record in EXPECTED]
    assert table["columns"][1]["type"] == "decimal" and table["columns"][1]["scale"] == 2
    preview = journey.client.get(f"/api/v1/artifacts/{table_id}/preview").json()
    assert preview["source_row_count"] == 5
    report_id = run.json()["outputs"]["report"]
    metadata = journey.client.get(f"/api/v1/artifacts/{report_id}")
    assert metadata.status_code == 200 and metadata.json()["state"] == "READY"
    assert metadata.json()["media_type"] == "application/pdf"
    assert metadata.json()["file_name"] == "workflow-report.pdf"
    record = ArtifactRepository(runtime_engine).get(journey.user_id, UUID(report_id))
    assert record is not None and record.origin == "GENERATED" and record.profile == "pdf-report-v1"
    reader = PdfReader(io.BytesIO(journey.download(report_id)))
    text = "\n".join(page.extract_text() for page in reader.pages)
    for expected in [
        "Workflow report",
        "exact-sales.csv",
        "0.30",
        "-0.10",
        "9007199254740993.10",
        "Workflow revision: 1",
        run_id,
        "all rows (no date filter)",
    ]:
        assert expected in text
    assert not reader.is_encrypted and reader.pages
    for page in reader.pages:
        assert not page.get("/Annots")
    catalog = cast(DictionaryObject, reader.trailer["/Root"])
    assert not catalog.get("/OpenAction") and not catalog.get("/AA")
    assert not catalog.get("/Names")


@pytest.mark.parametrize(
    "data,code,failed_node",
    [
        (
            b"region,product,revenue\nNorth,A,0.10\nSouth,B,not-a-number\n",
            "DECIMAL_VALUE_INVALID",
            "aggregate",
        ),
        (b"region,revenue\nNorth,0.10\n", "CSV_REQUIRED_COLUMN_MISSING", "parse"),
    ],
)
def test_real_nodes_explain_malformed_inputs_and_never_publish_failed_step_outputs(
    journey: Journey, admin_engine: Engine, data: bytes, code: str, failed_node: str
) -> None:
    run_id, _ = journey.accept(journey.upload(data))
    journey.complete()
    run = journey.client.get(f"/api/v1/runs/{run_id}").json()
    assert run["state"] == "FAILED" and run["error_code"] == code
    steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
    failed = next(step for step in steps if step["node_id"] == failed_node)
    detail = journey.client.get(f"/api/v1/runs/{run_id}/steps/{failed['id']}").json()
    if failed_node == "aggregate":
        assert detail["error_details"] == {"row": 3, "column": 3}
        assert "not-a-number" not in json.dumps(detail)
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(Artifact.id).where(
                    Artifact.generated_step_id == UUID(failed["id"]), Artifact.state == "READY"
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


def test_real_report_remains_private_from_another_owner_in_the_same_workspace(
    journey: Journey, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    run_id, _ = journey.accept(journey.upload())
    journey.complete()
    report_id = journey.client.get(f"/api/v1/runs/{run_id}").json()["outputs"]["report"]
    with TestClient(
        create_app(
            journey.settings,
            database_engine=runtime_engine,
            object_storage=journey.objects.api,
            identity_provider=Provider(),
            login_limiter=Limiter(),
        ),
        base_url=ORIGIN,
    ) as outsider:
        identity = sign_in(outsider)
        for suffix in ("", "/preview", "/download"):
            assert outsider.get(f"/api/v1/artifacts/{report_id}" + suffix).status_code == 404
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=journey.workspace_id,
                    user_id=UUID(str(identity["user_id"])),
                    role="admin",
                )
            )
        for suffix in ("", "/preview", "/download"):
            assert outsider.get(f"/api/v1/artifacts/{report_id}" + suffix).status_code == 404
        assert outsider.get(f"/api/v1/runs/{run_id}").status_code == 404


def test_implemented_capabilities_require_the_explicit_report_profile(journey: Journey) -> None:
    capabilities = journey.client.get("/api/v1/capabilities").json()
    assert capabilities["features"]["execution"] is True
    assert capabilities["executable_node_types"] == [
        "artifact.output",
        "file.read_csv",
        "file.read_xlsx",
        "logic.if",
        "logic.match",
        "logic.merge",
        "report.render_pdf",
        "table.aggregate",
        "table.filter",
    ]
    for disabled in ["ai_planning", "live_email", "custom_python", "schedules"]:
        assert capabilities["features"][disabled] is False


def test_documented_runtime_cli_executes_real_report_with_restricted_storage_identity(
    journey: Journey,
) -> None:
    run_id, _ = journey.accept(journey.upload())
    environment = dict(
        os.environ,
        RUNTIME_DATABASE_URL=journey.worker_engine.url.render_as_string(hide_password=False),
        REPORT_NODES_ENABLED="true",
        REDIS_URL=journey.settings.redis_url.get_secret_value(),
        OBJECT_STORE_ENDPOINT=journey.objects.endpoint,
        OBJECT_STORE_REGION="us-east-1",
        OBJECT_STORE_BUCKET=journey.objects.bucket,
        OBJECT_STORE_RUNTIME_ACCESS_KEY="conceptflowai-runtime",
        OBJECT_STORE_RUNTIME_SECRET_KEY="conceptflowai-object-runtime-secret",
    )
    for _ in range(4):
        result = subprocess.run(
            [sys.executable, "-m", "conceptflowai.runtime.worker", "--once"],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert result.returncode == 0, "Runtime CLI failed; private diagnostics omitted"
        assert json.loads(result.stdout)["processed"] is True
    result = journey.client.get(f"/api/v1/runs/{run_id}")
    assert result.json()["state"] == "SUCCEEDED", result.text
    assert journey.download(result.json()["outputs"]["report"]).startswith(b"%PDF-")
