"""Verify parallel transitions using the API and restricted PostgreSQL workers."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.models import Run, RuntimeOutbox
from conceptflowai.runtime.repository import Claim, RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.triggers.models import JsonTriggerCommand
from conceptflowai.triggers.repository import JsonTriggerRepository, TriggerKind, TriggerSpec
from tests.integration.test_identity_api import sign_in
from tests.integration.test_json_triggers import force_due
from tests.integration.test_json_triggers import scheduler_engine as scheduler_engine
from tests.integration.test_runtime_repository import force_lease_expiry, force_retry_due
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine
from tests.integration.test_workflow_api import api, headers, workspace
from tests.integration.test_workflow_lifecycle import identity_database as identity_database

pytestmark = pytest.mark.integration
FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/parallel-join.valid.json"


def draft(client: TestClient, document: dict[str, Any]) -> tuple[str, str]:
    created = client.post(
        f"/api/v1/workspaces/{workspace(client)}/workflows",
        headers=headers(client, key=uuid4().hex),
        json={"definition": document},
    )
    assert created.status_code == 201, created.text
    return f"/api/v1/workflows/{created.json()['workflow']['id']}", created.headers["etag"]


def publish(client: TestClient, url: str, token: str) -> str:
    published = client.post(url + "/publish", headers=headers(client, token, uuid4().hex))
    assert published.status_code == 201, published.text
    return str(published.json()["execution_hash"])


def start(client: TestClient, document: dict[str, Any], *, preview: bool = False) -> str:
    url, token = draft(client, document)
    if preview:
        accepted = client.post(
            url + "/preview-run",
            headers=headers(client, token, uuid4().hex),
            json={"inputs": {}, "through_node_id": "collect"},
        )
    else:
        publish(client, url, token)
        accepted = client.post(
            url + "/runs",
            headers=headers(client, key=uuid4().hex),
            json={
                "revision": 1,
                "inputs": {},
            },
        )
    assert accepted.status_code == 202, accepted.text
    return str(accepted.headers["location"])


def step_states(client: TestClient, url: str) -> dict[str, str]:
    return {step["node_id"]: step["state"] for step in client.get(url + "/steps").json()}


def complete_map(jobs: RuntimeJobs, claim: Claim) -> bool:
    assert jobs.mark_started(claim.step.id, claim.lease_token, "f" * 64)
    return jobs.finish(claim.step.id, claim.lease_token, {"value": {}})


def worker_for(engine: Engine) -> RuntimeWorker:
    settings = RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=engine.url.render_as_string(hide_password=False),
        redis_url="redis://localhost/0",
    )
    return RuntimeWorker(settings, RuntimeJobs(engine), installed_kernel())


def test_parallel_claims_release_one_join_in_declared_order(
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
) -> None:
    worker = worker_for(runtime_worker_engine)
    jobs = worker.jobs
    with api(runtime_engine, runtime_database_url, runtime_kernel=worker.kernel) as client:
        sign_in(client)
        url = start(client, json.loads(FIXTURE.read_text()), preview=True)
        run_id = UUID(url.rsplit("/", 1)[-1])
        with runtime_worker_engine.connect() as connection:
            assert connection.scalar(select(Run.id).where(Run.id == run_id)) is None
        assert worker.run_once()
        assert step_states(client, url) == {
            "start": "SUCCEEDED",
            "left": "READY",
            "right": "READY",
            "collect": "PENDING",
        }
        left, right = jobs.claim("left-worker"), jobs.claim("right-worker")
        assert left is not None and right is not None
        assert {left.step.node_id, right.step.node_id} == {"left", "right"}
        assert jobs.claim("early-join") is None
        barrier = Barrier(2, timeout=5)

        def finish(claim: Claim) -> bool:
            barrier.wait()
            return complete_map(jobs, claim)

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert all(pool.map(finish, (left, right)))
        assert not jobs.finish(left.step.id, left.lease_token, {"value": {}})
        join_id = next(
            UUID(step["id"])
            for step in client.get(url + "/steps").json()
            if step["node_id"] == "collect"
        )
        with admin_engine.connect() as connection:
            assert (
                connection.scalar(select(func.count()).where(RuntimeOutbox.step_id == join_id)) == 1
            )
        assert worker.run_once()
        assert not worker.run_once()
        run = client.get(url).json()
        assert run["state"] == "SUCCEEDED"
        assert run["outputs"]["result"]["results"] == [
            {"node_id": node, "state": "SUCCEEDED", "output_json": '{"value":{}}'}
            for node in ("right", "left")
        ]


@pytest.mark.parametrize("rule", ["all_success", "all_terminal"])
def test_join_rule_and_lease_recovery(
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    rule: str,
) -> None:
    document = json.loads(FIXTURE.read_text())
    document["policy"]["max_parallel_steps"] = 1
    document["nodes"][-1]["config"]["trigger_rule"] = rule
    worker = worker_for(runtime_worker_engine)
    jobs = worker.jobs
    with api(runtime_engine, runtime_database_url, runtime_kernel=worker.kernel) as client:
        sign_in(client)
        url = start(client, document)
        assert worker.run_once()
        left = jobs.claim("expired-worker")
        assert left is not None and left.step.node_id == "left"
        assert jobs.claim("over-limit-worker") is None
        force_lease_expiry(admin_engine, left)
        assert jobs.reconcile() >= 1
        assert not jobs.finish(left.step.id, left.lease_token, {"value": {}})
        right = jobs.claim("other-path")
        assert right is not None and right.step.node_id == "right"
        assert complete_map(jobs, right)
        assert step_states(client, url)["collect"] == "PENDING"
        force_retry_due(admin_engine, left.step.id)
        assert jobs.reconcile() >= 1
        retry = jobs.claim("replacement-worker")
        assert retry is not None and retry.step.id == left.step.id and retry.step.attempts == 2
        assert jobs.fail(retry.step.id, retry.lease_token, "TEST_FAILURE")
        if rule == "all_terminal":
            assert worker.run_once()
        assert not worker.run_once()
        status = client.get(url).json()
        assert status["state"] == "FAILED" and status["error_code"] == "TEST_FAILURE"
        if rule == "all_success":
            assert step_states(client, url)["collect"] == "SKIPPED"
        else:
            assert status["outputs"]["result"]["results"][-1] == {
                "node_id": "left",
                "state": "FAILED",
                "error_code": "TEST_FAILURE",
            }


def test_parallel_cancel_fences_both_leases(
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
) -> None:
    worker = worker_for(runtime_worker_engine)
    jobs = worker.jobs
    with api(runtime_engine, runtime_database_url, runtime_kernel=worker.kernel) as client:
        sign_in(client)
        url = start(client, json.loads(FIXTURE.read_text()))
        assert worker.run_once()
        left, right = jobs.claim("left-worker"), jobs.claim("right-worker")
        assert left is not None and right is not None
        token = client.get(url).headers["etag"]
        response = client.post(url + "/cancel", headers=headers(client, token))
        assert response.status_code == 200 and response.json()["state"] == "CANCEL_REQUESTED"
        assert not jobs.heartbeat(left.step.id, left.lease_token)
        assert not jobs.heartbeat(right.step.id, right.lease_token)
        assert step_states(client, url) == {
            "start": "SUCCEEDED",
            "left": "CANCELLED",
            "right": "CANCELLED",
            "collect": "CANCELLED",
        }


def test_parallel_run_waits_for_every_exit_without_a_join(
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
) -> None:
    document = json.loads(FIXTURE.read_text())
    document["nodes"].pop()
    document["edges"] = document["edges"][:2]
    document["outputs"]["result"]["node_id"] = "start"
    worker = worker_for(runtime_worker_engine)
    with api(runtime_engine, runtime_database_url, runtime_kernel=worker.kernel) as client:
        sign_in(client)
        url = start(client, document)
        assert worker.run_once() and worker.run_once()
        assert client.get(url).json()["state"] == "RUNNING"
        assert worker.run_once() and not worker.run_once()
        run = client.get(url).json()
        assert run["state"] == "SUCCEEDED"
        assert run["outputs"] == {"result": {}}


@pytest.mark.parametrize("kind", ["webhook", "timer"])
def test_trigger_starts_a_dag_and_join_reports_an_exclusive_skip(
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kind: TriggerKind,
) -> None:
    document = json.loads(FIXTURE.read_text())
    document["nodes"][-1]["config"]["trigger_rule"] = "all_terminal"
    document["nodes"].extend(
        [
            {
                "id": "decision",
                "type": "logic.if",
                "type_version": "1.0.0",
                "label": "Decision",
                "inputs": {},
                "config": {
                    "condition": {
                        "op": "eq",
                        "left": {"source": "literal", "value": 1},
                        "right": {"source": "literal", "value": 1},
                    }
                },
            },
            {**document["nodes"][1], "id": "alternate", "label": "Alternate"},
        ]
    )
    document["edges"][0]["to"] = "decision"
    document["edges"].extend(
        [
            {"from": "decision", "port": "true", "to": "left"},
            {"from": "decision", "port": "false", "to": "alternate"},
            {"from": "alternate", "port": "success", "to": "collect"},
        ]
    )
    worker = worker_for(runtime_worker_engine)
    with api(runtime_engine, runtime_database_url, runtime_kernel=worker.kernel) as client:
        identity = sign_in(client)
        actor_id = UUID(str(identity["user_id"]))
        workflow_url, token = draft(client, document)
        execution_hash = publish(client, workflow_url, token)
        workflow_id = UUID(workflow_url.rsplit("/", 1)[-1])
        triggers = JsonTriggerRepository(runtime_engine, worker.kernel)
        recurrence = None
        if kind == "timer":
            anchor = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=10)
            recurrence = {
                "kind": "interval",
                "timezone": "UTC",
                "interval_minutes": 5,
                "anchor": anchor.isoformat(),
            }
        created = triggers.create(
            actor_id,
            workflow_id,
            TriggerSpec("Parallel trigger", kind, 1, execution_hash, recurrence=recurrence),
            uuid4().hex,
            "f" * 64,
        )
        trigger = created.trigger
        trigger = triggers.transition(
            actor_id,
            trigger.id,
            "activate",
            trigger.state_version,
            uuid4().hex,
            trigger.scope_hash,
        )
        if kind == "timer":
            force_due(admin_engine, trigger)
            assert JsonTriggerRepository(scheduler_engine, worker.kernel).advance(trigger.id)
            with admin_engine.connect() as connection:
                run_id = connection.scalar(
                    select(JsonTriggerCommand.run_id).where(
                        JsonTriggerCommand.trigger_id == trigger.id,
                        JsonTriggerCommand.state == "ADMITTED",
                    )
                )
                assert run_id is not None
        else:
            assert created.webhook_token is not None
            run_id = triggers.webhook(trigger.id, created.webhook_token, {}, uuid4().hex).run_id
        assert all(worker.run_once() for _ in range(5))
        assert not worker.run_once()
        run = client.get(f"/api/v1/runs/{run_id}").json()
        assert run["state"] == "SUCCEEDED"
        assert run["outputs"]["result"]["results"][-1] == {
            "node_id": "alternate",
            "state": "SKIPPED",
        }
