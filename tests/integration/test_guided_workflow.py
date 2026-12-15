"""Guided drafts, private preview admission and publication on PostgreSQL."""

import json
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, insert

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.db import create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.provider_types import CancelCheck, ModelReply, ModelRequest, Usage
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.sandbox import source_hash
from conceptflowai.tenancy.models import Membership
from conceptflowai.workflows.documents import empty_definition
from tests.integration.test_identity_api import sign_in
from tests.integration.test_workflow_api import api, headers, workspace
from tests.integration.test_workflow_library import library
from tests.integration.test_workflow_lifecycle import identity_database as identity_database
from tests.unit.test_ai_node import definition as ai_definition
from tests.unit.test_python_function_workflow import definition as python_definition

pytestmark = pytest.mark.integration


def test_unapproved_action_runs_in_an_unsaved_preview_and_cannot_publish(
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = "sha256:" + "a" * 64
    kernel = installed_kernel(python_image_digest=image)
    graph = python_definition()
    graph["nodes"][0]["config"]["approved_source_hash"] = ""
    sandbox = Mock()
    sandbox.execute.return_value = {"result": 8}
    monkeypatch.setattr("conceptflowai.runtime.functions.SandboxClient", Mock(return_value=sandbox))
    monkeypatch.setattr(
        "conceptflowai.runtime.python_policy.require_python_runner", lambda _settings: None
    )
    worker_engine = create_database_engine(
        admin_engine.url.set(
            username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
        ).render_as_string(hide_password=False)
    )
    try:
        settings = RuntimeWorkerSettings(
            _env_file=None,
            runtime_database_url=worker_engine.url.render_as_string(hide_password=False),
            redis_url="redis://localhost/0",
            python_nodes_enabled=True,
            sandbox_image_digest=image,
            sandbox_socket_path="/fixture/runner.sock",
        )
        worker = RuntimeWorker(settings, RuntimeJobs(worker_engine), kernel)
        with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as client:
            sign_in(client)
            path = f"/api/v1/workspaces/{workspace(client)}"
            for scope in ({}, {"through_node_id": graph["entry_node_id"]}):
                preview = client.post(
                    path + "/preview-run",
                    headers=headers(client, key=uuid4().hex),
                    json={"definition": graph, "inputs": {"value": 4}, **scope},
                )
                assert preview.status_code == 202, preview.text
                assert preview.json()["workflow_id"] is None
                assert worker.run_once()
                run = client.get(preview.headers["location"]).json()
                assert run["state"] == "SUCCEEDED", run
                assert run["outputs"] == {"result": {"result": 8}}
            assert library(client, workspace(client), state="all") == []
            created = client.post(
                path + "/workflows",
                headers=headers(client, key=uuid4().hex),
                json={"definition": graph},
            )
            assert created.status_code == 201, created.text
            workflow_url = f"/api/v1/workflows/{created.json()['workflow']['id']}"
            publish = client.post(
                workflow_url + "/publish",
                headers=headers(client, created.headers["etag"], uuid4().hex),
            )
            assert publish.status_code == 422, publish.text
            assert any(
                issue["code"] == "PYTHON_REVIEW_REQUIRED"
                for issue in publish.json()["error"]["issues"]
            )
            saved = client.get(workflow_url + "/draft").json()["definition"]
            assert saved["nodes"][0]["config"]["approved_source_hash"] == ""
    finally:
        worker_engine.dispose()


def test_unnamed_draft_runs_privately_then_publishes_and_can_be_renamed(
    runtime_engine: Engine,
    runtime_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "conceptflowai.runtime.python_policy.require_python_runner", lambda _settings: None
    )
    kernel = installed_kernel(python_image_digest="sha256:" + "a" * 64)
    with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as client:
        sign_in(client)
        destination = workspace(client)
        create_url = f"/api/v1/workspaces/{destination}/workflows"
        source = "def main(**inputs):\n    return inputs['quantity']\n"
        graph = empty_definition(uuid4(), "Unsaved workflow")
        graph["policy"]["max_attempts"] = 1
        schema = {
            "type": "object",
            "properties": {"quantity": {"type": "integer"}},
            "required": ["quantity"],
            "additionalProperties": False,
        }
        graph.update(
            ui={"guided_builder": True},
            input_schema=schema,
            entry_node_id="action",
            nodes=[
                {
                    "id": "action",
                    "type": "python.function",
                    "type_version": "1.0.0",
                    "label": "Quantity",
                    "inputs": {"value": {"source": "input", "pointer": ""}},
                    "config": {
                        "source": source,
                        "approved_source_hash": source_hash(source),
                        "input_schema": schema,
                        "output_schema": {"type": "integer"},
                    },
                }
            ],
            outputs={"result": {"source": "node", "node_id": "action", "pointer": "/value"}},
        )
        body = {"definition": graph}
        created = client.post(create_url, headers=headers(client, key="guided-first"), json=body)
        assert created.status_code == 201, created.text
        metadata = created.json()["workflow"]
        identifier = metadata["id"]
        assert metadata["name"] == "No Name - 1" and metadata["published_revision"] is None
        token = created.headers["ETag"]
        assert (
            client.post(create_url, headers=headers(client, key="guided-first"), json=body).json()[
                "workflow"
            ]["id"]
            == identifier
        )
        next_draft = client.post(create_url, headers=headers(client, key="guided-next"), json={})
        assert next_draft.json()["workflow"]["name"] == "No Name - 2"

        url = f"/api/v1/workflows/{identifier}"
        preview = client.post(
            url + "/preview-run",
            headers=headers(client, token, "draft-preview"),
            json={"inputs": {"quantity": 7}},
        )
        assert preview.status_code == 202, preview.text
        assert preview.json()["revision"] == 0 and preview.json()["state"] == "QUEUED"
        assert client.get(url).json()["published_revision"] is None
        assert client.get(url + "/runs").json() == []
        assert len(library(client, destination, state="published")) == 0
        assert len(library(client, destination, state="unpublished")) == 2
        published = client.post(url + "/publish", headers=headers(client, token, "unnamed"))
        assert published.status_code == 201, published.text
        assert published.json()["definition"]["name"] == "No Name - 1"
        published_workflows = library(client, destination, state="published")
        assert [(item["id"], item["name"]) for item in published_workflows] == [
            (identifier, "No Name - 1")
        ]
        assert identifier not in {
            item["id"] for item in library(client, destination, state="unpublished")
        }
        updated_token = client.get(url + "/draft").headers["ETag"]
        renamed = client.patch(
            url + "/draft",
            headers=headers(client, updated_token),
            json={"operations": [{"op": "set_metadata", "name": "Inventory", "description": ""}]},
        )
        assert renamed.status_code == 200, renamed.text
        assert client.get(url).json()["name"] == "Inventory"
        assert identifier in {
            item["id"] for item in library(client, destination, state="unpublished")
        }
        stale = client.post(
            url + "/preview-run",
            headers=headers(client, updated_token, "stale-preview"),
            json={"inputs": {"quantity": 7}},
        )
        assert stale.status_code == 409, stale.text
        republished = client.post(
            url + "/publish", headers=headers(client, renamed.headers["ETag"], "named")
        )
        assert republished.status_code == 201, republished.text
        assert republished.json()["revision"] == 2
        assert republished.json()["definition"]["name"] == "Inventory"
        original = client.get(url + "/revisions/1")
        assert original.status_code == 200, original.text
        assert original.json()["definition"]["name"] == "No Name - 1"


def test_ai_node_runs_before_saving_in_draft_preview_and_after_publication(
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = "gpt-test-2026-01-15"
    kernel = installed_kernel(ai_node_model=model)
    document = ai_definition()
    sent: list[ModelRequest] = []

    class Model:
        def generate(self, request: ModelRequest, *, cancelled: CancelCheck | None) -> ModelReply:
            assert cancelled is not None and not cancelled()
            sent.append(request)
            result = "Summary" if request.instructions.endswith("one sentence.") else "Topic"
            return ModelReply(json.dumps({"value": result}), Usage(), model)

    monkeypatch.setattr("conceptflowai.runtime.ai.inference_model", lambda _key: Model())
    worker_engine = create_database_engine(
        admin_engine.url.set(
            username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
        ).render_as_string(hide_password=False)
    )
    try:
        worker_settings = RuntimeWorkerSettings.model_validate(
            {
                "runtime_database_url": worker_engine.url.render_as_string(hide_password=False),
                "redis_url": "redis://localhost/0",
                "ai_node_model": model,
                "ai_node_api_key": "synthetic-credential",
            }
        )
        worker = RuntimeWorker(worker_settings, RuntimeJobs(worker_engine), kernel)
        with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as client:
            sign_in(client)
            assert client.get("/api/v1/capabilities").json()["executable_node_types"] == [
                "ai.analyze",
                "data.map_fields",
                "logic.if",
                "logic.join",
                "logic.match",
                "logic.merge",
            ]
            destination = workspace(client)
            inputs = {"inputs": {"text": "Read this text."}}
            preview_url = f"/api/v1/workspaces/{destination}/preview-run"
            body = {"definition": document, **inputs}
            preview_headers = headers(client, key="unsaved-ai-preview")
            unsaved = client.post(preview_url, headers=preview_headers, json=body)
            assert unsaved.status_code == 202, unsaved.text
            assert unsaved.json()["workflow_id"] is None
            assert unsaved.json()["revision"] == 0
            assert (
                client.post(preview_url, headers=preview_headers, json=body).json()["id"]
                == unsaved.json()["id"]
            )
            changed = {"definition": document, "inputs": {"text": "Changed."}}
            assert (
                client.post(preview_url, headers=preview_headers, json=changed).status_code == 409
            )
            with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as operator:
                operator_id = UUID(str(sign_in(operator)["user_id"]))
                with admin_engine.begin() as connection:
                    connection.execute(
                        insert(Membership).values(
                            workspace_id=UUID(destination), user_id=operator_id, role="operator"
                        )
                    )
                assert operator.get(unsaved.headers["location"]).status_code == 404
                forbidden = operator.post(
                    preview_url, headers=headers(operator, key="operator-preview"), json=body
                )
                assert forbidden.status_code == 403
            assert worker.run_once() and worker.run_once()
            unsaved_result = client.get(unsaved.headers["location"]).json()
            assert unsaved_result["state"] == "SUCCEEDED"
            assert unsaved_result["outputs"] == {"result": "Topic"}
            assert library(client, destination, state="all") == []

            created = client.post(
                f"/api/v1/workspaces/{destination}/workflows",
                headers=headers(client, key="ai-create"),
                json={"definition": document},
            )
            assert created.status_code == 201, created.text
            url = f"/api/v1/workflows/{created.json()['workflow']['id']}"
            token = created.headers["etag"]
            preview = client.post(
                url + "/preview-run", headers=headers(client, token, "ai-preview"), json=inputs
            )
            assert preview.status_code == 202, preview.text
            assert worker.run_once() and worker.run_once()
            preview_run = client.get(preview.headers["location"]).json()
            assert preview_run["state"] == "SUCCEEDED"
            assert preview_run["outputs"] == {"result": "Topic"}
            assert client.get(url + "/runs").json() == []
            published = client.post(url + "/publish", headers=headers(client, token, "ai-publish"))
            assert published.status_code == 201, published.text
            accepted = client.post(
                url + "/runs",
                headers=headers(client, key="ai-run"),
                json={"revision": 1, **inputs},
            )
            assert accepted.status_code == 202, accepted.text
            assert worker.run_once() and worker.run_once()
            result = client.get(accepted.headers["location"]).json()
            assert result["state"] == "SUCCEEDED"
            assert result["outputs"] == {"result": "Topic"}
    finally:
        worker_engine.dispose()
    assert [json.loads(item.messages[0].content) for item in sent] == [
        {"text": "Read this text."},
        "Summary",
        {"text": "Read this text."},
        "Summary",
        {"text": "Read this text."},
        "Summary",
    ]


def test_conditional_node_runs_only_the_selected_path(
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = "gpt-test-2026-01-15"
    kernel = installed_kernel(ai_node_model=model)
    fixture = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/conditional.valid.json"
    document = json.loads(fixture.read_text())
    sent: list[str] = []

    class Model:
        def generate(self, request: ModelRequest, *, cancelled: CancelCheck | None) -> ModelReply:
            assert cancelled is not None and not cancelled()
            sent.append(request.instructions.split("\n\n", 1)[-1])
            value = json.loads(request.messages[0].content)
            return ModelReply(
                json.dumps({"value": value.get("text") if isinstance(value, dict) else value}),
                Usage(),
                model,
            )

    monkeypatch.setattr("conceptflowai.runtime.ai.inference_model", lambda _key: Model())
    worker_engine = create_database_engine(
        admin_engine.url.set(
            username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
        ).render_as_string(hide_password=False)
    )
    try:
        worker = RuntimeWorker(
            RuntimeWorkerSettings.model_validate(
                {
                    "runtime_database_url": worker_engine.url.render_as_string(hide_password=False),
                    "redis_url": "redis://localhost/0",
                    "ai_node_model": model,
                    "ai_node_api_key": "synthetic-credential",
                }
            ),
            RuntimeJobs(worker_engine),
            kernel,
        )
        with api(runtime_engine, runtime_database_url, runtime_kernel=kernel) as client:
            sign_in(client)
            destination = workspace(client)
            created = client.post(
                f"/api/v1/workspaces/{destination}/workflows",
                headers=headers(client, key="condition-create"),
                json={"definition": document},
            )
            assert created.status_code == 201, created.text
            url = f"/api/v1/workflows/{created.json()['workflow']['id']}"
            token = created.headers["etag"]
            preview = client.post(
                url + "/preview-run",
                headers=headers(client, token, "condition-preview"),
                json={"inputs": {"text": "match"}},
            )
            assert preview.status_code == 202, preview.text
            assert worker.run_once() and worker.run_once() and worker.run_once()
            assert not worker.run_once()
            preview_url = preview.headers["location"]
            assert client.get(preview_url).json()["outputs"] == {"result": "true"}
            steps = {step["node_id"]: step for step in client.get(preview_url + "/steps").json()}
            assert steps["matched"]["state"] == "SUCCEEDED"
            for identifier in ("unmatched", "followup"):
                assert steps[identifier]["state"] == "SKIPPED"
                assert steps[identifier]["attempts"] == 0
            assert sent == ["Summarize the input in one sentence.", "Extract the main topic."]
            sent.clear()
            published = client.post(
                url + "/publish", headers=headers(client, token, "condition-publish")
            )
            assert published.status_code == 201, published.text
            accepted = client.post(
                url + "/runs",
                headers=headers(client, key="condition-run"),
                json={"revision": 1, "inputs": {"text": "other"}},
            )
            assert accepted.status_code == 202, accepted.text
            assert (
                worker.run_once() and worker.run_once() and worker.run_once() and worker.run_once()
            )
            assert not worker.run_once()
            run_url = accepted.headers["location"]
            assert client.get(run_url).json()["outputs"] == {"result": "false"}
            steps = {step["node_id"]: step for step in client.get(run_url + "/steps").json()}
            assert steps["matched"]["state"] == "SKIPPED" and steps["matched"]["attempts"] == 0
            assert steps["unmatched"]["state"] == steps["followup"]["state"] == "SUCCEEDED"
            assert sent == [
                "Summarize the input in one sentence.",
                "Describe the main finding.",
                "Describe the main finding.",
            ]
    finally:
        worker_engine.dispose()
