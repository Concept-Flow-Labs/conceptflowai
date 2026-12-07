"""Exclusive binary and case routes continue through one durable merge."""

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.db import create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.provider_types import CancelCheck, ModelReply, ModelRequest, Usage
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import RuntimeWorker
from tests.integration.test_identity_api import sign_in
from tests.integration.test_workflow_api import api, headers, workspace
from tests.integration.test_workflow_lifecycle import identity_database as identity_database

pytestmark = pytest.mark.integration
FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/multi-merge.valid.json"


def binary_document(document: dict[str, Any]) -> None:
    branch = document["nodes"][1]
    branch["type"] = "logic.if"
    branch["config"] = {
        "merge_node_id": "merge",
        "condition": {
            "op": "eq",
            "left": branch["config"]["selector"],
            "right": {"source": "literal", "value": "match"},
        },
    }
    merge = document["nodes"][5]
    merge["inputs"] = {
        "true_value": merge["inputs"]["case_1_value"],
        "false_value": merge["inputs"]["case_2_value"],
    }
    document["edges"][1]["port"] = "true"
    document["edges"][2]["port"] = "false"
    document["edges"].remove({"from": "condition", "port": "default", "to": "merge"})


@pytest.mark.parametrize("multi", [False, True])
def test_selected_route_is_merged_and_continues(
    multi: bool,
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = "gpt-test-2026-01-15"
    kernel = installed_kernel(ai_node_model=model)
    document = json.loads(FIXTURE.read_text())
    if not multi:
        binary_document(document)
    sent: list[tuple[str, str]] = []
    fail_continuation = False

    class Model:
        def generate(self, request: ModelRequest, *, cancelled: CancelCheck | None) -> ModelReply:
            assert cancelled is not None and not cancelled()
            instruction = request.instructions.split("\n\n", 1)[-1]
            value = json.loads(request.messages[0].content)
            if isinstance(value, dict):
                value = value["text"]
            sent.append((instruction, value))
            if instruction == "Extract the main topic.":
                value = f"matched:{value}"
            elif instruction == "Describe the main finding.":
                value = f"processed:{value}"
            elif instruction == "Finish the workflow." and fail_continuation:
                value = 42
            return ModelReply(json.dumps({"value": value}), Usage(), model)

    monkeypatch.setattr("conceptflowai.runtime.ai.inference_model", lambda _key: Model())
    worker_url = admin_engine.url.set(
        username="conceptflowai_runtime_worker", password="conceptflowai-runtime-worker-local"
    ).render_as_string(hide_password=False)
    worker_engine = create_database_engine(worker_url)
    try:
        worker = RuntimeWorker(
            RuntimeWorkerSettings.model_validate(
                {
                    "runtime_database_url": worker_url,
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
            created = client.post(
                f"/api/v1/workspaces/{workspace(client)}/workflows",
                headers=headers(client, key="merge-create"),
                json={"definition": document},
            )
            assert created.status_code == 201, created.text
            url = f"/api/v1/workflows/{created.json()['workflow']['id']}"
            preview_headers = headers(client, created.headers["etag"], "merge-preview")
            preview_payload = {"inputs": {"text": "match"}, "through_node_id": "merge"}
            partial = client.post(
                url + "/preview-run", headers=preview_headers, json=preview_payload
            )
            assert partial.status_code == 202, partial.text
            preview_url = partial.headers["location"]
            replay = client.post(
                url + "/preview-run", headers=preview_headers, json=preview_payload
            )
            assert replay.status_code == 202 and replay.headers["location"] == preview_url
            conflict = client.post(
                url + "/preview-run",
                headers=preview_headers,
                json={**preview_payload, "through_node_id": "finish"},
            )
            assert conflict.status_code == 409, conflict.text
            for _ in range(4):
                assert worker.run_once()
            assert not worker.run_once()
            preview = client.get(preview_url).json()
            assert preview["revision"] == 0
            assert preview["state"] == "SUCCEEDED"
            assert preview["outputs"] == {"result": "matched:match"}
            assert all(
                step["node_id"] != "finish" for step in client.get(preview_url + "/steps").json()
            )
            assert all(instruction != "Finish the workflow." for instruction, _ in sent)
            published = client.post(
                url + "/publish", headers=headers(client, created.headers["etag"], "merge-publish")
            )
            assert published.status_code == 201, published.text
            cases = [
                (
                    "match",
                    "case_1" if multi else "true",
                    "matched:match",
                    {"unmatched", "followup"},
                ),
                ("other", "case_2" if multi else "false", "processed:processed:other", {"matched"}),
            ]
            if multi:
                cases.append(
                    ("fallback", "default", "fallback", {"matched", "unmatched", "followup"})
                )
            for text, port, result, skipped in cases:
                sent.clear()
                accepted = client.post(
                    url + "/runs",
                    headers=headers(client, key="merge-" + text),
                    json={"revision": 1, "inputs": {"text": text}},
                )
                assert accepted.status_code == 202, accepted.text
                for _ in range(len(document["nodes"]) - len(skipped)):
                    assert worker.run_once()
                assert not worker.run_once()
                run_url = accepted.headers["location"]
                run = client.get(run_url).json()
                assert run["state"] == "SUCCEEDED" and run["outputs"] == {"result": result}
                steps = {step["node_id"]: step for step in client.get(run_url + "/steps").json()}
                assert {
                    node_id for node_id, step in steps.items() if step["state"] == "SKIPPED"
                } == skipped
                assert all(steps[node_id]["attempts"] == 0 for node_id in skipped)
                for node_id, output in (
                    ("condition", {"selected_port": port}),
                    ("merge", {"value": result}),
                ):
                    assert steps[node_id]["attempts"] == 1
                    assert (
                        client.get(run_url + "/steps/" + steps[node_id]["id"]).json()["output"]
                        == output
                    )
                assert sent[-1] == ("Finish the workflow.", result)

            fail_continuation = True
            accepted = client.post(
                url + "/runs",
                headers=headers(client, key="merge-failed"),
                json={"revision": 1, "inputs": {"text": "match"}},
            )
            assert accepted.status_code == 202, accepted.text
            for _ in range(len(document["nodes"]) - 2):
                assert worker.run_once()
            assert not worker.run_once()
            source_url = accepted.headers["location"]
            failed = client.get(source_url)
            assert failed.json()["state"] == "FAILED"
            resumed = client.post(
                source_url + "/resume",
                headers=headers(client, failed.headers["etag"], "merge-resume"),
            )
            assert resumed.status_code == 202, resumed.text
            resumed_url = resumed.headers["location"]
            steps = {step["node_id"]: step for step in client.get(resumed_url + "/steps").json()}
            for node_id in ("condition", "matched", "merge"):
                assert steps[node_id]["state"] == "SUCCEEDED"
                assert steps[node_id]["attempts"] == 0
            assert {node_id for node_id in steps if steps[node_id]["state"] == "SKIPPED"} == {
                "unmatched",
                "followup",
            }
            fail_continuation = False
            sent.clear()
            assert worker.run_once() and not worker.run_once()
            assert client.get(resumed_url).json()["outputs"] == {"result": "matched:match"}
            assert sent == [("Finish the workflow.", "matched:match")]
    finally:
        worker_engine.dispose()
