"""Opt-in measured local workload: real reports, scoped HTTP and two trusted workers.

This is a small reference workload, not an availability/SLO or 24-hour soak claim.
Only the fresh isolated harness beta profile may run it. Evidence contains bounded
counts/timings only; private response bodies, IDs and credentials are never copied.
"""

import io
import json
import math
import os
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psutil
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pypdf import PdfReader
from sqlalchemy import Engine, select

from conceptflowai.api.app import create_app
from conceptflowai.artifacts.generated import GeneratedArtifacts
from conceptflowai.artifacts.repository import ArtifactJobs
from conceptflowai.artifacts.worker import ArtifactWorker
from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.db import create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.artifact_io import ArtifactBroker
from conceptflowai.runtime.models import Run
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_identity_api import Limiter, Provider, sign_in
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import ORIGIN, Journey, api_settings
from tests.integration.test_workflow_api import workspace

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("CFA_BETA_WORKLOAD") != "1"
        or os.environ.get("CFA_ISOLATED_PROFILE") != "beta"
        or re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None,
        reason="Use only the explicit fresh isolated harness beta profile.",
    ),
]
DATA = b"region,product,revenue\n" + b"North,A,1.25\nSouth,B,1.25\n" * 100
EXPECTED = [
    {"region": "North", "revenue_total": "125.00"},
    {"region": "South", "revenue_total": "125.00"},
]
EVIDENCE = Path("/evidence/beta-workload.json")


@dataclass
class Samples:
    values: list[float] = field(default_factory=list)
    errors: int = 0

    def record(self, milliseconds: float, *, failed: bool = False) -> None:
        assert math.isfinite(milliseconds) and milliseconds >= 0
        self.values.append(milliseconds)
        self.errors += int(failed)

    def summary(self) -> dict[str, int | float]:
        ordered = sorted(self.values)

        def percentile(fraction: float) -> float:
            return (
                round(ordered[max(0, math.ceil(len(ordered) * fraction) - 1)], 3)
                if ordered
                else 0.0
            )

        return {
            "count": len(ordered),
            "p50": percentile(0.5),
            "p95": percentile(0.95),
            "max": round(max(ordered, default=0), 3),
            "errors": self.errors,
        }


@pytest.fixture(scope="module")
def beta_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


def _worker_engine(database: IdentityDatabase, role: str, password: str) -> Engine:
    return create_database_engine(
        database.admin_engine.url.set(username=role, password=password).render_as_string(
            hide_password=False
        )
    )


def test_three_private_tenants_thirty_reports_and_one_hundred_crud_operations(
    beta_database: IdentityDatabase,
    objects: ObjectFixture,
) -> None:
    metrics = {name: Samples() for name in ("crud_ms", "run_ms", "queue_age_ms")}
    journeys: list[Journey] = []
    runs: list[tuple[int, str, str]] = []
    workflow_ids: list[str] = []
    csrf: list[dict[str, str]] = []
    cross_checks = denials = 0
    peak_rss = 0
    started = time.monotonic()
    stop, monitor_stop = threading.Event(), threading.Event()
    worker_errors: list[str] = []
    status = "failed"

    def monitor() -> None:
        nonlocal peak_rss
        parent = psutil.Process()
        while not monitor_stop.is_set():
            total = 0
            try:
                processes = [parent, *parent.children(recursive=True)]
            except psutil.Error:
                processes = [parent]
            for process in processes:
                with suppress(psutil.Error):
                    total += process.memory_info().rss
            peak_rss = max(peak_rss, total)
            monitor_stop.wait(0.05)

    observer = threading.Thread(target=monitor, daemon=True, name="beta-rss-observer")
    observer.start()
    try:
        with ExitStack() as stack:
            runtime_engine = _worker_engine(
                beta_database, "conceptflowai_runtime_worker", "conceptflowai-runtime-worker-local"
            )
            scanner_engine = _worker_engine(
                beta_database,
                "conceptflowai_artifact_worker",
                "conceptflowai-artifact-worker-local",
            )
            stack.callback(runtime_engine.dispose)
            stack.callback(scanner_engine.dispose)
            settings = api_settings(beta_database.database_url, objects).model_copy(
                update={"run_active_timeout_seconds": 600}
            )
            worker_settings = RuntimeWorkerSettings(
                _env_file=None,
                runtime_database_url=SecretStr(
                    runtime_engine.url.render_as_string(hide_password=False)
                ),
                redis_url=settings.redis_url,
                runtime_lease_seconds=10,
                runtime_heartbeat_seconds=0.5,
                runtime_shutdown_grace_seconds=0.2,
            )
            generated = GeneratedArtifacts(runtime_engine)
            workers = [
                RuntimeWorker(
                    worker_settings,
                    RuntimeJobs(runtime_engine),
                    installed_kernel(),
                    artifact_io_factory=lambda claim: ArtifactBroker(claim, generated, objects.api),
                )
                for _ in range(2)
            ]
            scanner = ArtifactWorker(settings, ArtifactJobs(scanner_engine), objects.worker)
            source_ids: list[str] = []
            for _ in range(3):
                client = stack.enter_context(
                    TestClient(
                        create_app(
                            settings,
                            database_engine=beta_database.runtime_engine,
                            object_storage=objects.api,
                            identity_provider=Provider(),
                            login_limiter=Limiter(),
                        ),
                        base_url=ORIGIN,
                    )
                )
                identity = sign_in(client)
                csrf.append({"Origin": ORIGIN, "X-CSRF-Token": str(identity["csrf_token"])})
                journey = Journey(
                    client,
                    settings,
                    objects,
                    workers[0],
                    scanner,
                    UUID(str(identity["user_id"])),
                    UUID(workspace(client)),
                    runtime_engine,
                )
                journeys.append(journey)
                source_ids.append(journey.upload(DATA))
            # Round-robin admission gives each tenant one slot before its next
            # run; all thirty use real immutable publication/input snapshots.
            for round_number in range(10):
                for index, journey in enumerate(journeys):
                    if round_number == 0:
                        run_id, workflow_id = journey.accept(source_ids[index])
                        workflow_ids.append(workflow_id)
                    else:
                        workflow_id = workflow_ids[index]
                        accepted = journey.client.post(
                            f"/api/v1/workflows/{workflow_id}/runs",
                            json={"revision": 1, "inputs": {"sales_file": source_ids[index]}},
                            headers={**csrf[index], "Idempotency-Key": uuid4().hex},
                        )
                        assert accepted.status_code == 202
                        run_id = str(accepted.json()["id"])
                    runs.append((index, run_id, workflow_id))

            def consume(worker: RuntimeWorker) -> None:
                try:
                    while not stop.is_set():
                        if not worker.run_once():
                            stop.wait(0.02)
                except Exception:
                    worker_errors.append("BETA_RUNTIME_WORKER_FAILED")
                    stop.set()

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(consume, worker) for worker in workers]
                try:
                    tokens = [
                        journey.client.get(
                            f"/api/v1/workflows/{workflow_ids[index]}/draft"
                        ).headers["etag"]
                        for index, journey in enumerate(journeys)
                    ]
                    for operation in range(100):
                        index = operation % 3
                        client, workflow_id = journeys[index].client, workflow_ids[index]
                        before = time.monotonic()
                        if operation % 5 == 0:
                            response = client.patch(
                                f"/api/v1/workflows/{workflow_id}/draft",
                                json={
                                    "operations": [
                                        {"op": "set_metadata", "name": f"Beta report {operation}"}
                                    ]
                                },
                                headers={**csrf[index], "If-Match": tokens[index]},
                            )
                            if response.status_code == 200:
                                tokens[index] = response.headers["etag"]
                        else:
                            suffix = "/draft" if operation % 2 else ""
                            response = client.get(f"/api/v1/workflows/{workflow_id}{suffix}")
                        metrics["crud_ms"].record(
                            (time.monotonic() - before) * 1000, failed=response.status_code != 200
                        )
                        assert response.status_code == 200
                    deadline = time.monotonic() + 600
                    identifiers = [UUID(run_id) for _, run_id, _ in runs]
                    while True:
                        assert not worker_errors, "BETA_RUNTIME_WORKER_FAILED"
                        with beta_database.admin_engine.connect() as db:
                            rows = db.execute(
                                select(
                                    Run.id,
                                    Run.state,
                                    Run.created_at,
                                    Run.started_at,
                                    Run.finished_at,
                                ).where(Run.id.in_(identifiers))
                            ).all()
                        if len(rows) == 30 and all(
                            row.state in {"SUCCEEDED", "FAILED", "CANCELLED"} for row in rows
                        ):
                            break
                        assert time.monotonic() < deadline, "BETA_WORKLOAD_DEADLINE"
                        stop.wait(0.05)
                    for row in rows:
                        assert row.started_at is not None and row.finished_at is not None
                        metrics["queue_age_ms"].record(
                            (row.started_at - row.created_at).total_seconds() * 1000
                        )
                        metrics["run_ms"].record(
                            (row.finished_at - row.created_at).total_seconds() * 1000,
                            failed=row.state != "SUCCEEDED",
                        )
                    assert metrics["run_ms"].errors == 0
                finally:
                    stop.set()
                for future in futures:
                    future.result(timeout=40)
            assert not worker_errors
            for index, run_id, _ in runs:
                journey = journeys[index]
                run = journey.client.get(f"/api/v1/runs/{run_id}")
                assert run.status_code == 200 and run.json()["state"] == "SUCCEEDED"
                steps = journey.client.get(f"/api/v1/runs/{run_id}/steps").json()
                aggregate = journey.client.get(
                    f"/api/v1/runs/{run_id}/steps/{steps[1]['id']}"
                ).json()
                assert aggregate["output"]["metrics"] == EXPECTED
                report_id = str(run.json()["outputs"]["report"])
                pdf = PdfReader(io.BytesIO(journey.download(report_id)))
                text = "\n".join(page.extract_text() for page in pdf.pages)
                assert "Workflow report" in text and "125.00" in text
                other = journeys[(index + 1) % 3].client
                for path in (f"/api/v1/runs/{run_id}", f"/api/v1/artifacts/{report_id}/download"):
                    cross_checks += 1
                    denied = other.get(path).status_code in {403, 404}
                    denials += int(denied)
                    assert denied
            assert metrics["crud_ms"].summary()["count"] == 100 and cross_checks == denials == 60
            status = "passed"
    finally:
        stop.set()
        monitor_stop.set()
        observer.join(timeout=2)
        report: dict[str, Any] = {
            "format": "conceptflowai-beta-workload-v1",
            "status": status,
            "tenants": len(journeys),
            "report_runs": len(runs),
            "runtime_workers": 2,
            "crud_operations": len(metrics["crud_ms"].values),
            "csv_data_rows": 200,
            "cross_actor_checks": cross_checks,
            "cross_actor_denials": denials,
            "provider_calls": 0,
            "availability_claim": False,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "peak_process_tree_rss_bytes": peak_rss,
            "metrics": {key: value.summary() for key, value in metrics.items()},
        }
        # Fixed private harness output only. Host export independently validates
        # this schema; no exception/body/identifier is included even on failure.
        descriptor = os.open(EVIDENCE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as output:
            json.dump(report, output, sort_keys=True, allow_nan=False)
            output.write("\n")
