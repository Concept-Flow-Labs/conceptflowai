"""Private durable run APIs and recovery with trusted synthetic fixture handlers."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, delete, insert, select, update

from conceptflowai.api.app import create_app
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.config import RuntimeWorkerSettings, Settings
from conceptflowai.db import create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError, NodeContext
from conceptflowai.runtime.models import ArtifactReference, Run, RunStep, StepAttempt
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.sandbox import source_hash
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.documents import empty_definition
from tests.integration.runtime_fixture import kernel
from tests.integration.test_identity_api import Limiter, Provider, sign_in
from tests.integration.test_workflow_api import create, headers, workspace

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://localhost:8000"


def api(
    engine: Engine,
    url: str,
    *,
    installed: bool = True,
    capacity: int = 10,
    runtime_kernel: ExecutionKernel | None = None,
) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(url),
        redis_url=SecretStr("redis://localhost:56379/0"),
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
        runtime_max_active_runs=capacity,
    )
    return TestClient(
        create_app(
            settings,
            database_engine=engine,
            identity_provider=Provider(),
            login_limiter=Limiter(),
            runtime_kernel=runtime_kernel or (kernel() if installed else ExecutionKernel()),
        ),
        base_url=ORIGIN,
    )


@pytest.fixture
def worker_engine(admin_engine: Engine) -> Iterator[Engine]:
    url = admin_engine.url.set(
        username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
    ).render_as_string(hide_password=False)
    engine = create_database_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()


@dataclass
class Harness:
    client: TestClient
    jobs: RuntimeJobs
    worker: RuntimeWorker
    workflow_id: str
    artifact_id: UUID
    user_id: UUID
    workspace_id: UUID

    def accept(self, *, key: str | None = None, inputs: dict[str, Any] | None = None) -> Any:
        return self.client.post(
            f"/api/v1/workflows/{self.workflow_id}/runs",
            json={"revision": 1, "inputs": inputs or {"sales_file": str(self.artifact_id)}},
            headers=headers(self.client, key=key or uuid4().hex),
        )

    def complete(self) -> None:
        for _ in range(5):
            self.jobs.reconcile()
            if not self.worker.run_once():
                break


@pytest.fixture
def harness(
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    worker_engine: Engine,
) -> Iterator[Harness]:
    with api(runtime_engine, runtime_database_url) as client:
        identity = sign_in(client)
        user_id, workspace_id = UUID(str(identity["user_id"])), UUID(workspace(client))
        artifact = ArtifactRepository(runtime_engine).reserve(
            user_id,
            workspace_id,
            "fixture.csv",
            "text/csv",
            4,
            "1" * 64,
            uuid4().hex,
            "2" * 64,
            900,
            86400,
        )
        with admin_engine.begin() as connection:
            connection.execute(
                update(Artifact)
                .where(Artifact.id == artifact.id)
                .values(
                    state="READY",
                    object_version_id=str(uuid4()),
                    verified_sha256="1" * 64,
                    verified_size_bytes=4,
                    preview={},
                    scan_policy="csv-structural-v1",
                )
            )
        workflow_id, token, _ = create(client)
        published = client.post(
            f"/api/v1/workflows/{workflow_id}/publish",
            headers=headers(client, token, uuid4().hex),
        )
        assert published.status_code == 201, published.text
        jobs = RuntimeJobs(worker_engine)
        settings = RuntimeWorkerSettings(
            _env_file=None,
            runtime_database_url=SecretStr(worker_engine.url.render_as_string(hide_password=False)),
            redis_url=SecretStr("redis://localhost:56379/0"),
            runtime_lease_seconds=5,
            runtime_heartbeat_seconds=0.2,
            runtime_shutdown_grace_seconds=0.2,
        )
        try:
            yield Harness(
                client,
                jobs,
                RuntimeWorker(settings, jobs, kernel()),
                workflow_id,
                artifact.id,
                user_id,
                workspace_id,
            )
        finally:
            # This database is disposable. Isolate queue consumers from other
            # cases rather than leaving accepted fixture runs eligible to claim.
            with admin_engine.begin() as connection:
                connection.execute(delete(Run).where(Run.initiator_user_id == user_id))


@pytest.mark.parametrize("published", [False, True])
def test_failed_action_input_and_resume_use_the_original_checkpoint(
    runtime_engine: Engine,
    runtime_database_url: str,
    worker_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    published: bool,
) -> None:
    monkeypatch.setattr(
        "conceptflowai.runtime.python_policy.require_python_runner", lambda _settings: None
    )
    kernel = installed_kernel(python_image_digest="sha256:" + "a" * 64)
    source = "def main(inputs):\n    return inputs\n"
    value_schema = {"type": "number"}

    def action(node_id: str, binding: dict[str, str], kind: str = "number") -> dict[str, Any]:
        return {
            "id": node_id,
            "type": "python.function",
            "type_version": "1.0.0",
            "label": node_id,
            "inputs": {"value": binding},
            "config": {
                "source": source,
                "approved_source_hash": source_hash(source),
                "input_schema": {"type": kind},
                "output_schema": {"type": kind},
            },
        }

    graph = empty_definition(uuid4(), "Debuggable Actions")
    graph["policy"]["max_attempts"] = 1
    graph.update(
        input_schema={
            "type": "object",
            "properties": {"quantity": value_schema},
            "required": ["quantity"],
            "additionalProperties": False,
        },
        entry_node_id="first",
        nodes=[
            action("first", {"source": "input", "pointer": "/quantity"}),
            action("failed", {"source": "node", "node_id": "first", "pointer": "/value"}),
            action("identity", {"source": "system", "key": "run_id"}, "string"),
        ],
        edges=[
            {"from": "first", "to": "failed", "port": "success"},
            {"from": "failed", "to": "identity", "port": "success"},
        ],
        outputs={"result": {"source": "node", "node_id": "identity", "pointer": "/value"}},
    )
    called = []
    fail = True

    def execute(
        _kernel: ExecutionKernel,
        _definition: dict[str, Any],
        node_id: str,
        inputs: dict[str, Any],
        _context: NodeContext,
        **_options: Any,
    ) -> dict[str, Any]:
        called.append(node_id)
        if node_id == "failed" and fail:
            raise KernelError("PYTHON_EXECUTION_FAILED")
        return {"value": inputs["value"] + 10 if node_id == "first" else inputs["value"]}

    worker = RuntimeWorker(
        RuntimeWorkerSettings.model_validate(
            {
                "runtime_database_url": worker_engine.url.render_as_string(hide_password=False),
                "redis_url": "redis://localhost/0",
            }
        ),
        RuntimeJobs(worker_engine),
        kernel,
    )
    monkeypatch.setattr(worker.executor, "run", execute)
    with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as client:
        sign_in(client)
        created = client.post(
            f"/api/v1/workspaces/{workspace(client)}/workflows",
            headers=headers(client, key="debug-create"),
            json={"definition": graph},
        )
        assert created.status_code == 201, created.text
        workflow_id = created.json()["workflow"]["id"]
        url = f"/api/v1/workflows/{workflow_id}"
        if published:
            publication = client.post(
                url + "/publish", headers=headers(client, created.headers["etag"], "publish")
            )
            assert publication.status_code == 201, publication.text
        accepted = client.post(
            url + ("/runs" if published else "/preview-run"),
            headers=headers(client, None if published else created.headers["etag"], "original"),
            json={"inputs": {"quantity": 7.0}, **({"revision": 1} if published else {})},
        )
        assert accepted.status_code == 202, accepted.text
        run_path = accepted.headers["location"]
        first, failed, _last = client.get(run_path + "/steps").json()
        action_path = f"{run_path}/steps/{failed['id']}/action-input"
        assert client.get(action_path).status_code == 404
        assert worker.run_once() and worker.run_once()
        original = client.get(run_path)
        assert original.json()["state"] == "FAILED"
        captured = client.get(action_path)
        assert captured.status_code == 200, captured.text
        assert captured.headers["cache-control"] == "no-store"
        assert captured.json() == {
            "workflow_id": workflow_id,
            "node_id": "failed",
            "input_json": "17.0",
        }
        assert (
            client.get(f"{run_path}/steps/{first['id']}/action-input").json()["input_json"] == "7.0"
        )
        with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as outsider:
            sign_in(outsider)
            denied = outsider.get(action_path)
            assert denied.status_code == 404
            assert denied.json()["error"]["code"] == "RUN_NOT_FOUND"
            forbidden = outsider.post(
                run_path + "/resume", headers=headers(outsider, '"1"', "resume")
            )
            assert forbidden.status_code == 404
        with monkeypatch.context() as changed_resolver:
            changed_resolver.setattr(kernel, "resolve_node_inputs", lambda *_: {"value": 18.0})
            unavailable = client.get(action_path)
        assert unavailable.status_code == 404
        assert unavailable.json()["error"]["code"] == "ACTION_INPUT_UNAVAILABLE"
        assert called == ["first", "failed"]

        assert (
            client.post(run_path + "/resume", headers=headers(client, '"1"', "resume")).status_code
            == 409
        )
        token = original.headers["etag"]
        assert (
            client.post(
                run_path + "/resume", headers=headers(client, token, "original")
            ).status_code
            == 409
        )
        commands = [headers(client, token, key) for key in ("resume", "another-tab")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(
                    lambda command: client.post(run_path + "/resume", headers=command), commands
                )
            )
        resumed, duplicate = responses
        assert resumed.status_code == duplicate.status_code == 202, resumed.text
        assert resumed.json()["id"] == duplicate.json()["id"]
        assert resumed.json()["resumed_from_run_id"] == original.json()["id"]
        assert resumed.json()["execution_hash"] == original.json()["execution_hash"]
        assert resumed.json()["revision"] == int(published)
        assert resumed.json()["inputs"] == original.json()["inputs"]
        child_path = resumed.headers["location"]
        checkpoint = client.get(child_path + "/steps").json()
        assert [(step["state"], step["attempts"]) for step in checkpoint] == [
            ("SUCCEEDED", 0),
            ("READY", 0),
            ("PENDING", 0),
        ]
        fail = False
        assert worker.run_once() and worker.run_once() and not worker.run_once()
        continued = client.get(child_path).json()
        assert continued["state"] == "SUCCEEDED"
        assert continued["outputs"] == {"result": original.json()["id"]}
        assert client.get(run_path).json() == original.json()
        assert called == ["first", "failed", "failed", "identity"]


def test_atomic_acceptance_pins_idempotency_private_inspection_and_completion(
    harness: Harness, admin_engine: Engine
) -> None:
    response = harness.accept(key="same")
    assert response.status_code == 202, response.text
    accepted = response.json()
    run_id = UUID(accepted["id"])
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["etag"] == '"1"'
    assert accepted["state"] == "QUEUED" and accepted["outputs"] is None
    assert harness.accept(key="same").json()["id"] == str(run_id)
    assert harness.accept(key="same", inputs={"sales_file": str(uuid4())}).status_code == 409
    with admin_engine.connect() as connection:
        assert (
            len(connection.execute(select(RunStep.id).where(RunStep.run_id == run_id)).all()) == 4
        )
        assert (
            connection.scalar(
                select(ArtifactReference.artifact_id).where(ArtifactReference.run_id == run_id)
            )
            == harness.artifact_id
        )
    harness.complete()
    finished = harness.client.get(response.headers["location"])
    assert finished.status_code == 200, finished.text
    assert finished.json()["state"] == "SUCCEEDED"
    assert finished.json()["outputs"] == {"report": "synthetic-output-no-file"}
    steps = harness.client.get(response.headers["location"] + "/steps")
    assert all(step["state"] == "SUCCEEDED" for step in steps.json())
    detail = harness.client.get(response.headers["location"] + "/steps/" + steps.json()[0]["id"])
    assert detail.status_code == 200 and detail.json()["history"][0]["input_digest"]
    assert "object_key" not in finished.text
    events = harness.client.get(response.headers["location"] + "/events").json()
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert (
        harness.client.get(response.headers["location"] + "/events?after=1&limit=1").json()[0][
            "sequence"
        ]
        == 2
    )
    assert harness.client.get(f"/api/v1/workflows/{harness.workflow_id}/runs").json()[0][
        "id"
    ] == str(run_id)
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(ArtifactReference.id).where(ArtifactReference.run_id == run_id)
            )
            is None
        )


def test_application_restart_preserves_run_and_empty_registry_refuses_execution(
    harness: Harness, runtime_engine: Engine, runtime_database_url: str
) -> None:
    accepted = harness.accept()
    assert accepted.status_code == 202
    with api(runtime_engine, runtime_database_url, installed=False) as restarted:
        restarted.cookies.update(harness.client.cookies)
        assert restarted.get(accepted.headers["location"]).json() == accepted.json()
        blocked = restarted.post(
            f"/api/v1/workflows/{harness.workflow_id}/runs",
            json={"revision": 1, "inputs": {"sales_file": str(harness.artifact_id)}},
            headers=headers(restarted, key=uuid4().hex),
        )
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "NODE_IMPLEMENTATION_UNAVAILABLE"
        assert restarted.get("/api/v1/capabilities").json()["features"]["execution"] is False


@pytest.mark.parametrize("suffix", ["", "/steps", "/events"])
def test_private_run_data_is_hidden_from_other_members_and_workspaces(
    harness: Harness,
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    suffix: str,
) -> None:
    accepted = harness.accept()
    with api(runtime_engine, runtime_database_url) as outsider:
        identity = sign_in(outsider)
        assert outsider.get(accepted.headers["location"] + suffix).status_code == 404
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=harness.workspace_id,
                    user_id=UUID(str(identity["user_id"])),
                    role="admin",
                )
            )
        assert outsider.get(accepted.headers["location"] + suffix).status_code == 404
        assert (
            outsider.post(
                accepted.headers["location"] + "/cancel",
                headers=headers(outsider, accepted.headers["etag"]),
            ).status_code
            == 404
        )


def test_cancel_ready_stale_preconditions_and_csrf(harness: Harness) -> None:
    accepted = harness.accept()
    assert accepted.status_code == 202
    path = accepted.headers["location"]
    assert (
        harness.client.post(
            path + "/cancel", headers={"If-Match": accepted.headers["etag"]}
        ).status_code
        == 403
    )
    assert harness.client.post(path + "/cancel", headers=headers(harness.client)).status_code == 428
    cancelled = harness.client.post(
        path + "/cancel", headers=headers(harness.client, accepted.headers["etag"])
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "CANCELLED"
    assert (
        harness.client.post(
            path + "/cancel", headers=headers(harness.client, accepted.headers["etag"])
        ).status_code
        == 409
    )
    assert harness.worker.run_once() is False


def test_revoked_actor_cannot_commit_or_advance(harness: Harness, admin_engine: Engine) -> None:
    accepted = harness.accept()
    claim = harness.jobs.claim("revoked-test", 30)
    assert claim is not None
    with admin_engine.begin() as connection:
        connection.execute(update(User).where(User.id == harness.user_id).values(active=False))
    assert (
        harness.jobs.finish(claim.step.id, claim.lease_token, {"table_artifact": "hidden"}) is False
    )
    with admin_engine.connect() as connection:
        run = connection.execute(
            select(Run.state, Run.error_code).where(Run.id == UUID(accepted.json()["id"]))
        ).one()
        assert run.state == "FAILED"


def test_input_artifact_authorization_and_schema_failure_leave_no_run(harness: Harness) -> None:
    assert harness.accept(inputs={"sales_file": str(uuid4())}).status_code == 422
    assert harness.accept(inputs={"sales_file": 42}).status_code == 422
    assert harness.client.get(f"/api/v1/workflows/{harness.workflow_id}/runs").json() == []


def test_worker_process_restart_recovers_lost_wakeup_and_abandoned_lease(
    harness: Harness, worker_engine: Engine, admin_engine: Engine
) -> None:
    accepted = harness.accept()
    assert accepted.status_code == 202
    claim = harness.jobs.claim("crashed-worker", 5)
    assert claim is not None
    # Durable state survives loss of the process after claiming, before result commit.
    with admin_engine.begin() as connection:
        connection.execute(
            update(RunStep)
            .where(RunStep.id == claim.step.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert harness.jobs.reconcile() >= 1
    with admin_engine.begin() as connection:
        connection.execute(
            update(RunStep)
            .where(RunStep.id == claim.step.id)
            .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    environment = dict(
        os.environ,
        CFA_TEST_RUNTIME_DATABASE_URL=worker_engine.url.render_as_string(hide_password=False),
    )
    result = subprocess.run(
        [sys.executable, "-m", "tests.integration.runtime_fixture"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, "Fixture worker failed; private dependency output omitted."
    finished = harness.client.get(accepted.headers["location"]).json()
    assert finished["state"] == "SUCCEEDED"
    assert (
        harness.jobs.finish(claim.step.id, claim.lease_token, {"table_artifact": "late"}) is False
    )
    with admin_engine.connect() as connection:
        attempts = (
            connection.execute(
                select(StepAttempt.attempt_number)
                .where(StepAttempt.step_id == claim.step.id)
                .order_by(StepAttempt.attempt_number)
            )
            .scalars()
            .all()
        )
        assert attempts == [1, 2]


def test_sigkill_worker_does_not_leave_child_running_and_run_recovers(
    harness: Harness, worker_engine: Engine, admin_engine: Engine, tmp_path: Path
) -> None:
    accepted = harness.accept()
    assert accepted.status_code == 202
    marker = tmp_path / "child.pid"
    environment = dict(
        os.environ,
        CFA_TEST_RUNTIME_DATABASE_URL=worker_engine.url.render_as_string(hide_password=False),
        CFA_RUNTIME_FIXTURE_BLOCK_NODE="read",
        CFA_RUNTIME_FIXTURE_CHILD_PID_FILE=str(marker),
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.integration.runtime_fixture"],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child_id: int | None = None
    try:
        until = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < until:
            assert process.poll() is None, "Fixture worker stopped before starting its attempt"
            time.sleep(0.05)
        assert marker.exists(), "Fixture child did not start before timeout"
        child_id = int(marker.read_text())
        process.kill()
        process.wait(timeout=5)
        until = time.monotonic() + 5
        while time.monotonic() < until:
            result = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(child_id)],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if not result.stdout.strip() or result.stdout.strip().startswith("Z"):
                break
            time.sleep(0.05)
        else:
            pytest.fail("Killed worker left its trusted child running")
        with admin_engine.begin() as connection:
            connection.execute(
                update(RunStep)
                .where(RunStep.run_id == UUID(accepted.json()["id"]), RunStep.state == "RUNNING")
                .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert harness.jobs.reconcile() >= 1
        with admin_engine.begin() as connection:
            connection.execute(
                update(RunStep)
                .where(RunStep.run_id == UUID(accepted.json()["id"]))
                .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        harness.complete()
        assert harness.client.get(accepted.headers["location"]).json()["state"] == "SUCCEEDED"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if child_id is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child_id, signal.SIGKILL)


def test_running_cancel_stops_child_and_discards_late_outputs(
    harness: Harness, worker_engine: Engine, tmp_path: Path
) -> None:
    accepted = harness.accept()
    marker = tmp_path / "cancel-child.pid"
    environment = dict(
        os.environ,
        CFA_TEST_RUNTIME_DATABASE_URL=worker_engine.url.render_as_string(hide_password=False),
        CFA_RUNTIME_FIXTURE_BLOCK_NODE="read",
        CFA_RUNTIME_FIXTURE_CHILD_PID_FILE=str(marker),
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.integration.runtime_fixture"],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        until = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < until:
            assert process.poll() is None
            time.sleep(0.05)
        assert marker.exists()
        current = harness.client.get(accepted.headers["location"])
        assert current.json()["state"] == "RUNNING"
        result = harness.client.post(
            accepted.headers["location"] + "/cancel",
            headers=headers(harness.client, current.headers["etag"]),
        )
        assert result.status_code == 200 and result.json()["state"] == "CANCEL_REQUESTED"
        assert process.wait(timeout=10) == 0
        final = harness.client.get(accepted.headers["location"]).json()
        assert final["state"] == "CANCELLED" and final["outputs"] is None
        steps = harness.client.get(accepted.headers["location"] + "/steps").json()
        assert all(step["state"] == "CANCELLED" for step in steps)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_real_redis_lost_duplicate_and_unavailable_hints_preserve_sql_run(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, admin_engine: Engine
) -> None:
    from dotenv import dotenv_values

    from conceptflowai.runtime.models import RuntimeOutbox
    from conceptflowai.runtime.transport import RedisWakeups, TransportError, Wakeup
    from conceptflowai.runtime.worker import OutboxDispatcher

    queue = "conceptflowai:test:runtime:" + uuid4().hex
    monkeypatch.setattr("conceptflowai.runtime.transport.QUEUE_KEY", queue)
    url = os.environ.get("REDIS_URL") or str(dotenv_values(ROOT / ".env")["REDIS_URL"])
    transport = RedisWakeups(url)
    unavailable = RedisWakeups("redis://localhost:1/0", timeout_seconds=0.1)
    try:
        accepted = harness.accept()
        assert accepted.status_code == 202
        with pytest.raises(TransportError):
            OutboxDispatcher(harness.jobs, unavailable).run_once()
        with admin_engine.begin() as connection:
            connection.execute(
                update(RuntimeOutbox)
                .where(RuntimeOutbox.run_id == UUID(accepted.json()["id"]))
                .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert OutboxDispatcher(harness.jobs, transport).run_once() is True
        message = transport.poll()
        assert message is not None and message.run_id == UUID(accepted.json()["id"])
        transport.publish(message)
        transport.publish(message)
        transport.client.delete(queue)  # Lose only this fixture's reconstructible hints.
        harness.complete()
        assert harness.client.get(accepted.headers["location"]).json()["state"] == "SUCCEEDED"
        transport.publish(Wakeup(harness.workspace_id, message.run_id, message.step_id))
        assert transport.poll() is not None and harness.worker.run_once() is False
    finally:
        transport.client.delete(queue)
        transport.close()
        unavailable.close()
