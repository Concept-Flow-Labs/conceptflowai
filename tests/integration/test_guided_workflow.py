"""Guided drafts, private preview admission and publication on PostgreSQL."""

from uuid import uuid4

import pytest

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.sandbox import source_hash
from conceptflowai.workflows.documents import empty_definition
from tests.integration.test_identity_api import sign_in
from tests.integration.test_workflow_api import api, headers, workspace
from tests.integration.test_workflow_library import library
from tests.integration.test_workflow_lifecycle import identity_database as identity_database

pytestmark = pytest.mark.integration


def test_unnamed_draft_runs_privately_then_publishes_with_a_name(
    runtime_engine,
    runtime_database_url,
    monkeypatch,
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
        blocked = client.post(url + "/publish", headers=headers(client, token, "unnamed"))
        assert blocked.status_code == 422, blocked.text
        renamed = client.patch(
            url + "/draft",
            headers=headers(client, token),
            json={"operations": [{"op": "set_metadata", "name": "Inventory", "description": ""}]},
        )
        assert renamed.status_code == 200, renamed.text
        stale = client.post(
            url + "/preview-run",
            headers=headers(client, token, "stale-preview"),
            json={"inputs": {"quantity": 7}},
        )
        assert stale.status_code == 409, stale.text
        published = client.post(
            url + "/publish", headers=headers(client, renamed.headers["ETag"], "named")
        )
        assert published.status_code == 201, published.text
        assert [item["id"] for item in library(client, destination, state="published")] == [
            identifier
        ]
        assert identifier not in {
            item["id"] for item in library(client, destination, state="unpublished")
        }
        updated_token = client.get(url + "/draft").headers["ETag"]
        changed = client.patch(
            url + "/draft",
            headers=headers(client, updated_token),
            json={
                "operations": [{"op": "set_metadata", "name": "Inventory v2", "description": ""}]
            },
        )
        assert changed.status_code == 200, changed.text
        assert identifier in {
            item["id"] for item in library(client, destination, state="unpublished")
        }
