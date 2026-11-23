"""Guided drafts, private preview admission and publication on PostgreSQL."""

from uuid import uuid4

import pytest
from sqlalchemy import Engine

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.sandbox import source_hash
from conceptflowai.workflows.documents import empty_definition
from tests.integration.test_identity_api import sign_in
from tests.integration.test_workflow_api import api, headers, workspace
from tests.integration.test_workflow_library import library
from tests.integration.test_workflow_lifecycle import identity_database as identity_database

pytestmark = pytest.mark.integration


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
