"""HTTP boundaries for non-admitting checks and explicit isolated function tests."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from conceptflowai.api.errors import APIError
from conceptflowai.api.functions import function_router
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.sandbox import SandboxError
from conceptflowai.workflows.service import WorkflowService
from tests.unit.test_python_function_workflow import IMAGE, definition
from tests.unit.test_scheduling_api import ORIGIN, TOKEN, Reader, headers
from tests.unit.test_scheduling_service import settings

MODULE = "conceptflowai.api.functions."


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Any:
    configuration = settings().model_copy(
        update={
            "app_public_origin": ORIGIN,
            "python_nodes_enabled": True,
            "sandbox_image_digest": IMAGE,
            "sandbox_socket_path": "/fixture/runner.sock",
        }
    )
    workflow = SimpleNamespace(workspace_id=uuid4(), lifecycle_state="ACTIVE")
    document = definition()
    draft = SimpleNamespace(definition=document)
    revision = SimpleNamespace(definition=document, execution_hash="e" * 64)
    service = Mock()
    service.repository.get.return_value = (workflow, draft)
    service.repository.get_revision.return_value = revision
    tenancy = Mock()
    tenancy.get_workspace.return_value = SimpleNamespace(role="builder")
    monkeypatch.setattr(MODULE + "TenancyRepository", Mock(return_value=tenancy))
    prepared = SimpleNamespace(artifact_ids=[])
    prepare = Mock(return_value=prepared)
    monkeypatch.setattr(MODULE + "prepare_run", prepare)
    sandbox = Mock()
    sandbox.readiness.return_value = {"ready": True}
    sandbox.execute.return_value = {"result": 4}
    monkeypatch.setattr(MODULE + "SandboxClient", Mock(return_value=sandbox))
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    app.include_router(
        function_router(
            configuration,
            cast(WorkflowService, service),
            cast(ExecutionKernel, Mock()),
            SessionSecurity(configuration, Reader()),
        )
    )
    with TestClient(app, base_url=ORIGIN) as client:
        yield SimpleNamespace(
            client=client,
            service=service,
            tenancy=tenancy,
            prepare=prepare,
            sandbox=sandbox,
            workflow=workflow,
            document=document,
            revision=revision,
            path=f"/api/v1/workflows/{uuid4()}",
        )


@pytest.mark.parametrize("suffix", ["/preflight", "/functions/transform/test"])
def test_session_and_csrf_guard_private_checks_before_repository_work(
    endpoint: Any, suffix: str
) -> None:
    api = endpoint
    assert api.client.post(api.path + suffix, json={}).status_code == 401
    api.client.cookies.set(SESSION_COOKIE, TOKEN)
    assert api.client.post(api.path + suffix, json={}).status_code == 403
    assert api.service.mock_calls == [] and api.sandbox.mock_calls == []


def submit(api: Any, body: Any, suffix: str = "/preflight") -> Any:
    api.client.cookies.set(SESSION_COOKIE, TOKEN)
    return api.client.post(api.path + suffix, json=body, headers=headers())


@pytest.mark.parametrize("role", ["viewer", "auditor", "unknown"])
def test_preflight_denies_roles_that_cannot_start_runs(endpoint: Any, role: str) -> None:
    endpoint.tenancy.get_workspace.return_value = SimpleNamespace(role=role)
    response = submit(endpoint, {"revision": 1, "inputs": {"value": 2}})
    assert response.status_code == 403
    endpoint.prepare.assert_not_called()
    endpoint.sandbox.execute.assert_not_called()


@pytest.mark.parametrize("role", ["owner", "admin", "builder", "operator"])
def test_preflight_validates_without_executing_or_admitting(endpoint: Any, role: str) -> None:
    endpoint.tenancy.get_workspace.return_value = SimpleNamespace(role=role)
    response = submit(endpoint, {"revision": 1, "inputs": {"value": 2}})
    assert response.status_code == 200 and response.json()["valid"]
    assert response.json()["execution_hash"] == "e" * 64
    endpoint.prepare.assert_called_once()
    endpoint.sandbox.readiness.assert_called_once()
    endpoint.sandbox.execute.assert_not_called()
    endpoint.service.repository.admit.assert_not_called()


def test_preflight_combines_safe_input_archive_and_runtime_issues(endpoint: Any) -> None:
    endpoint.workflow.lifecycle_state = "ARCHIVED"
    endpoint.prepare.side_effect = KernelError("WORKFLOW_INPUT_INVALID")
    endpoint.sandbox.readiness.side_effect = SandboxError()
    response = submit(endpoint, {"revision": 1, "inputs": {"value": "private-marker"}})
    body = response.json()
    assert response.status_code == 200 and not body["valid"]
    assert {issue["code"] for issue in body["issues"]} >= {
        "INPUT_SCHEMA_MISMATCH",
        "WORKFLOW_ARCHIVED",
        "PYTHON_SANDBOX_UNAVAILABLE",
    }
    assert "private-marker" not in response.text
    endpoint.sandbox.execute.assert_not_called()


def test_preflight_explicitly_reports_diagnostic_truncation(endpoint: Any) -> None:
    schema = {
        "type": "object",
        "properties": {f"field{i}": {"type": "string"} for i in range(110)},
        "required": [f"field{i}" for i in range(110)],
        "additionalProperties": False,
    }
    endpoint.revision.definition["input_schema"] = schema
    body = submit(endpoint, {"revision": 1, "inputs": {}}).json()
    assert not body["valid"] and len(body["issues"]) == 100
    assert body["issue_count"] == 110 and body["issues_truncated"]


def function_body(api: Any) -> dict[str, Any]:
    return {"config": api.document["nodes"][0]["config"], "inputs": {"value": 2}}


@pytest.mark.parametrize("change", ["schema", "syntax", "inputs"])
def test_function_test_rejects_invalid_authoring_before_code_execution(
    endpoint: Any, change: str
) -> None:
    body = function_body(endpoint)
    if change == "schema":
        body["config"]["input_schema"] = {"$ref": "https://private.invalid/schema"}
    elif change == "syntax":
        body["config"]["source"] = 'def main(inputs):\n    return "private-marker" + (\n'
    else:
        body["inputs"]["value"] = "private-marker"
    response = submit(endpoint, body, "/functions/transform/test")
    assert response.status_code == 200 and not response.json()["valid"]
    assert "private-marker" not in response.text
    endpoint.sandbox.execute.assert_not_called()


def test_function_test_checks_ownership_and_saved_node_before_isolated_dispatch(
    endpoint: Any,
) -> None:
    response = submit(endpoint, function_body(endpoint), "/functions/unknown/test")
    assert response.status_code == 404
    endpoint.service.repository.require_editable_workspace.assert_called_once()
    endpoint.sandbox.execute.assert_not_called()


def test_archived_workflow_blocks_explicit_code_tests(endpoint: Any) -> None:
    endpoint.workflow.lifecycle_state = "ARCHIVED"
    response = submit(endpoint, function_body(endpoint), "/functions/transform/test")
    assert response.status_code == 409
    endpoint.sandbox.execute.assert_not_called()


def test_explicit_test_returns_only_schema_valid_isolated_result(endpoint: Any) -> None:
    response = submit(endpoint, function_body(endpoint), "/functions/transform/test")
    assert response.status_code == 200 and response.json()["valid"]
    assert response.json()["output"] == {"result": 4}
    endpoint.sandbox.execute.assert_called_once_with(
        endpoint.document["nodes"][0]["config"]["source"], {"value": 2}, timeout_seconds=10
    )
    endpoint.service.repository.save_draft.assert_not_called()


def test_workspace_function_test_runs_unapproved_code_without_saving(endpoint: Any) -> None:
    workspace_id = endpoint.workflow.workspace_id
    body = function_body(endpoint)
    body["config"]["approved_source_hash"] = ""
    path = f"/api/v1/workspaces/{workspace_id}/functions/test"
    assert endpoint.client.post(path, json=body).status_code == 401
    endpoint.client.cookies.set(SESSION_COOKIE, TOKEN)
    assert endpoint.client.post(path, json=body).status_code == 403
    endpoint.service.repository.require_editable_workspace.assert_not_called()
    endpoint.sandbox.execute.assert_not_called()
    response = endpoint.client.post(path, json=body, headers=headers())
    assert response.status_code == 200 and response.json()["output"] == {"result": 4}
    endpoint.service.repository.require_editable_workspace.assert_called_once()
    assert endpoint.service.repository.require_editable_workspace.call_args.args[1] == workspace_id
    endpoint.service.repository.get.assert_not_called()
    endpoint.service.repository.save_draft.assert_not_called()
    endpoint.sandbox.execute.assert_called_once()


@pytest.mark.parametrize("failure", ["schema", "runner"])
def test_test_failures_withhold_private_output(endpoint: Any, failure: str) -> None:
    if failure == "schema":
        endpoint.sandbox.execute.return_value = {"result": "private-marker"}
    else:
        endpoint.sandbox.execute.side_effect = SandboxError("SANDBOX_TIMEOUT")
    response = submit(endpoint, function_body(endpoint), "/functions/transform/test")
    assert response.status_code == 200 and not response.json()["valid"]
    assert response.json()["output"] is None and "private-marker" not in response.text


def test_openapi_documents_request_bodies_and_csrf_headers(endpoint: Any) -> None:
    paths = endpoint.client.get("/openapi.json").json()["paths"]
    for path in (
        "/api/v1/workflows/{workflow_id}/preflight",
        "/api/v1/workflows/{workflow_id}/functions/{node_id}/test",
        "/api/v1/workspaces/{workspace_id}/functions/test",
    ):
        operation = paths[path]["post"]
        assert operation["requestBody"]["required"]
        assert {item["name"] for item in operation["parameters"]} >= {"Origin", "X-CSRF-Token"}


@pytest.mark.parametrize("location", ["inputs", "output"])
def test_isolated_sample_rejects_text_that_cannot_be_committed(
    endpoint: Any, location: str
) -> None:
    body = function_body(endpoint)
    if location == "inputs":
        body["config"]["input_schema"] = {"type": "string"}
        body["inputs"] = "private-marker\x00"
    else:
        body["config"]["output_schema"] = {"type": "string"}
        endpoint.sandbox.execute.return_value = "private-marker\x00"
    response = submit(endpoint, body, "/functions/transform/test")
    assert response.status_code == 200 and not response.json()["valid"]
    assert response.json()["output"] is None and "private-marker" not in response.text
    if location == "inputs":
        endpoint.sandbox.execute.assert_not_called()
