"""Disposable API, worker, broker, and run trace fixtures for workflow scenarios."""

import json
import logging
import os
import tempfile
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from textwrap import dedent
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from conceptflowai.api.app import create_app
from conceptflowai.config import RuntimeWorkerSettings, Settings
from conceptflowai.planning.provider_types import CancelCheck, ModelReply, ModelRequest, Usage
from conceptflowai.runtime.ai import inference_model
from conceptflowai.runtime.configuration import configured_kernel
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.sandbox import SandboxError, source_hash
from conceptflowai.sandbox.broker import SandboxRunner, SandboxServer
from conceptflowai.standalone.sandbox import NativeRunner, NativeSandboxServer
from conceptflowai.workflows.documents import canonical_hash, empty_definition
from tests.integration.test_identity_api import Limiter, Provider, sign_in
from tests.integration.test_parallel_paths import draft, publish
from tests.integration.test_workflow_api import ORIGIN, headers, workspace

MODEL = "gpt-test-2026-01-15"
LOG = logging.getLogger("conceptflowai.tests.workflow_scenarios")
TEXT = {"type": "string"}
INTEGER = {"type": "integer"}
NUMBER = {"type": "number"}
INPUT = {"source": "input", "pointer": ""}


def record(**fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def output(node_id: str, pointer: str = "/value") -> dict[str, str]:
    return {"source": "node", "node_id": node_id, "pointer": pointer}


def edge(source: str, target: str, port: str = "success") -> dict[str, str]:
    return {"from": source, "to": target, "port": port}


def node(
    node_id: str, kind: str, config: dict[str, Any], **inputs: dict[str, str]
) -> dict[str, Any]:
    return {
        "id": node_id,
        "type": kind,
        "type_version": "1.0.0",
        "label": node_id.replace("_", " ").capitalize(),
        "config": config,
        "inputs": inputs,
    }


def workflow(
    name: str,
    input_schema: dict[str, Any],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, str]],
    **policy_overrides: Any,
) -> dict[str, Any]:
    graph = empty_definition(uuid4(), name)
    graph.update(
        input_schema=input_schema,
        entry_node_id=nodes[0]["id"],
        nodes=nodes,
        edges=edges,
        outputs={"result": output(nodes[-1]["id"])},
    )
    graph["policy"].update(max_attempts=1, **policy_overrides)
    return graph


class FixtureRunner:
    """Execute only registered fixture Actions behind the real sandbox protocol."""

    image = "sha256:" + "a" * 64

    def __init__(self) -> None:
        self.actions: dict[str, Callable[[Any], Any]] = {}

    def ready(self) -> None:
        pass

    def execute(
        self,
        source: str,
        inputs: Any,
        *,
        timeout_seconds: float = 10,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any:
        if cancelled is not None and cancelled():
            raise SandboxError("SANDBOX_CANCELLED")
        if source not in self.actions:
            raise SandboxError("SANDBOX_SOURCE_INVALID")
        try:
            return self.actions[source](inputs)
        except (ValueError, KeyError) as error:
            raise SandboxError("SANDBOX_EXECUTION_FAILED") from error


@pytest.fixture
def broker() -> Iterator[SandboxServer]:
    # Use a short private path to fit the macOS and Linux Unix socket limits.
    with tempfile.TemporaryDirectory(prefix="cfa-e2e-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        socket = root / "broker.sock"
        runner: SandboxRunner
        server: SandboxServer
        if os.environ.get("CFA_TEST_WORKFLOW_NATIVE_SANDBOX") == "1":
            native = NativeRunner(root / "state")
            runner = native
            server = NativeSandboxServer(socket, native)
        else:
            runner = FixtureRunner()
            server = SandboxServer(socket, runner)
        with server:
            runner.ready()
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join(timeout=3)
                assert not thread.is_alive()


@dataclass
class Trace:
    result: Any
    outputs: dict[str, Any]
    digests: dict[str, str]
    sequence: dict[tuple[str, str], int]

    def assert_inputs(self, **expected: Any) -> None:
        assert self.digests == {step: canonical_hash(value) for step, value in expected.items()}


@dataclass
class WorkflowRuntime:
    client: TestClient
    worker: RuntimeWorker
    runner: SandboxRunner
    model_requests: list[ModelRequest] = field(default_factory=list)
    model_response: Any = None

    def action(
        self,
        node_id: str,
        source: str,
        value: dict[str, str],
        input_schema: dict[str, Any],
        output_schema: dict[str, Any],
    ) -> dict[str, Any]:
        source = dedent(source).strip() + "\n"
        if isinstance(self.runner, FixtureRunner):
            scope: dict[str, Any] = {}
            exec(compile(source, f"<fixture:{node_id}>", "exec"), scope)
            self.runner.actions[source] = scope["main"]
        return node(
            node_id,
            "python.function",
            {
                "source": source,
                "approved_source_hash": source_hash(source),
                "input_schema": input_schema,
                "output_schema": output_schema,
            },
            value=value,
        )

    def run(
        self,
        graph: dict[str, Any],
        inputs: dict[str, Any],
        *,
        preview: bool = False,
        skipped: frozenset[str] = frozenset(),
        failed: tuple[str, str] | None = None,
        private_values: tuple[str, ...] = (),
    ) -> Trace:
        payload: dict[str, Any] = {"inputs": inputs}
        if preview:
            url = f"/api/v1/workspaces/{workspace(self.client)}/preview-run"
            payload["definition"] = graph
        else:
            workflow_url, token = draft(self.client, graph)
            publish(self.client, workflow_url, token)
            url = workflow_url + "/runs"
            payload["revision"] = 1

        accepted = self.client.post(
            url, headers=headers(self.client, key=uuid4().hex), json=payload
        )
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["state"] == "QUEUED"
        assert accepted.json()["revision"] == (0 if preview else 1)
        assert accepted.json()["outputs"] is None
        for _ in range(len(graph["nodes"]) + 1):
            if not self.worker.run_once():
                break
        else:
            pytest.fail("The worker executed more steps than the graph declares")

        run_url = accepted.headers["location"]
        result = self.read(run_url)
        event_response = self.client.get(run_url + "/events")
        assert event_response.status_code == 200
        assert all(value not in event_response.text for value in private_values)
        events = event_response.json()
        self.verify_events(events, result, failed)
        assert result["inputs"] == inputs
        assert result["state"] == ("FAILED" if failed else "SUCCEEDED"), result
        assert result["error_code"] == (failed[1] if failed else None)
        assert parse_time(result["started_at"]) <= parse_time(result["finished_at"])
        if failed:
            assert result["outputs"] is None

        steps = self.read(run_url + "/steps")
        assert {step["node_id"] for step in steps} == {item["id"] for item in graph["nodes"]}
        events_by_node = defaultdict(list)
        for event in events:
            if event["node_id"] is not None:
                events_by_node[event["node_id"]].append(event)

        outputs = {}
        digests = {}
        for step in steps:
            node_id = step["node_id"]
            detail = self.read(f"{run_url}/steps/{step['id']}")
            terminal_events = events_by_node[node_id]
            assert all(event["step_id"] == step["id"] for event in terminal_events)
            event_types = [event["event_type"] for event in terminal_events]
            if node_id in skipped:
                assert detail["state"] == "SKIPPED"
                assert detail["attempts"] == 0 and detail["history"] == []
                assert detail["output"] is None
                assert detail["error_code"] == ("UPSTREAM_FAILED" if failed else None)
                assert event_types == ["step.skipped"]
                assert terminal_events[-1]["error_code"] == detail["error_code"]
                continue

            error = failed[1] if failed and node_id == failed[0] else None
            expected_state = "FAILED" if error else "SUCCEEDED"
            assert step["state"] == detail["state"] == expected_state
            assert step["error_code"] == detail["error_code"] == error
            assert detail["attempts"] == 1
            (attempt,) = detail["history"]
            assert attempt["attempt_number"] == 1 and attempt["outcome"] == expected_state
            assert attempt["error_code"] == error
            duration = parse_time(attempt["finished_at"]) - parse_time(attempt["started_at"])
            assert duration.total_seconds() >= 0
            is_entry = node_id == graph["entry_node_id"]
            assert event_types == ([] if is_entry else ["step.ready"]) + [
                "step.started",
                f"step.{expected_state.lower()}",
            ]
            assert terminal_events[-1]["error_code"] == error
            LOG.info(
                "run=%s node=%s attempt=%d outcome=%s elapsed_ms=%.1f code=%s",
                result["id"],
                node_id,
                1,
                expected_state,
                duration.total_seconds() * 1000,
                error,
            )
            digests[node_id] = attempt["input_digest"]
            if error:
                assert detail["output"] is None
            else:
                outputs[node_id] = detail["output"]

        sequence = {
            (event["node_id"], event["event_type"]): event["sequence"]
            for event in events
            if event["node_id"] is not None
        }
        return Trace(None if failed else result["outputs"]["result"], outputs, digests, sequence)

    def read(self, url: str) -> Any:
        response = self.client.get(url)
        assert response.status_code == 200, response.text
        return response.json()

    def verify_events(
        self, events: list[dict[str, Any]], result: dict[str, Any], failed: tuple[str, str] | None
    ) -> None:
        assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
        times = [parse_time(event["created_at"]) for event in events]
        assert times == sorted(times)
        assert events[0]["event_type"] == "run.accepted" and events[0]["state"] == "QUEUED"
        assert events[-1]["event_type"] == ("run.failed" if failed else "run.succeeded")
        assert events[-1]["state"] == ("FAILED" if failed else "SUCCEEDED")
        assert events[-1]["error_code"] == (failed[1] if failed else None)
        for event in events:
            assert set(event) == {
                "sequence",
                "event_type",
                "state",
                "step_id",
                "node_id",
                "error_code",
                "created_at",
            }
            LOG.info(
                "run=%s seq=%s at=%s event=%s state=%s node=%s code=%s",
                result["id"],
                event["sequence"],
                event["created_at"],
                event["event_type"],
                event["state"],
                event["node_id"],
                event["error_code"],
            )


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


@pytest.fixture
def runtime(
    request: pytest.FixtureRequest,
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
    broker: SandboxServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> Iterator[WorkflowRuntime]:
    live = getattr(request, "param", "stub") == "live"
    ai_settings: dict[str, Any] = {}
    if live:
        if not os.environ.get("AI_NODE_MODEL"):
            pytest.fail("Set AI_NODE_MODEL to the model to evaluate")
    else:
        ai_settings = {
            "ai_node_model": MODEL,
            "ai_node_api_key": "synthetic-credential",
            "ai_node_route": None,
        }
    settings = RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=runtime_worker_engine.url.render_as_string(hide_password=False),
        redis_url="redis://localhost:56379/0",
        python_nodes_enabled=True,
        sandbox_socket_path=broker.socket_path,
        sandbox_image_digest=broker.runner.image,
        sandbox_policy_version=broker.policy_version,
        **ai_settings,
    )
    if live and not settings.active_ai_node_model(settings.planning_external_processing_allowed):
        pytest.fail("Enable the configured model for the live AI evaluation")
    kernel = configured_kernel(settings)
    provider = inference_model(settings) if live else None

    class Model:
        def generate(self, request: ModelRequest, *, cancelled: CancelCheck | None) -> ModelReply:
            assert cancelled is not None and not cancelled()
            harness.model_requests.append(request)
            if provider is not None:
                reply = provider.generate(request, cancelled=cancelled)
                assert reply.usage.valid
                LOG.info(
                    "model=%s input_tokens=%s output_tokens=%s",
                    reply.model,
                    reply.usage.input_tokens,
                    reply.usage.output_tokens,
                )
                return reply
            return ModelReply(json.dumps({"value": harness.model_response}), Usage(), MODEL)

    monkeypatch.setattr("conceptflowai.runtime.ai.inference_model", lambda _settings: Model())
    app_settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=runtime_database_url,
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
        python_nodes_enabled=True,
        sandbox_socket_path=broker.socket_path,
        sandbox_image_digest=broker.runner.image,
        sandbox_policy_version=broker.policy_version,
        ai_node_model=settings.ai_node_model,
        ai_node_route=settings.ai_node_route,
    )
    caplog.set_level(logging.INFO, logger=LOG.name)
    with TestClient(
        create_app(
            app_settings,
            database_engine=runtime_engine,
            identity_provider=Provider(),
            login_limiter=Limiter(),
            runtime_kernel=kernel,
        ),
        base_url=ORIGIN,
    ) as client:
        sign_in(client)
        harness = WorkflowRuntime(
            client,
            RuntimeWorker(settings, RuntimeJobs(runtime_worker_engine), kernel),
            broker.runner,
        )
        yield harness
