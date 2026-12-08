import io
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pypdf import PdfReader

from conceptflowai.api.errors import APIError
from conceptflowai.api.planning import planning_router
from conceptflowai.api.runs import run_router
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.runtime.result_files import ResultFileError, result_file
from tests.unit.test_planning_configuration import synthetic_policy
from tests.unit.test_scheduling_api import ORIGIN, TOKEN, Reader
from tests.unit.test_scheduling_service import settings


@pytest.fixture
def endpoint() -> tuple[TestClient, Mock]:
    service = Mock()
    service.settings = settings().model_copy(
        update={
            "planning_enabled": True,
            "python_nodes_enabled": True,
            "planning_providers": (synthetic_policy(),),
            "app_public_origin": ORIGIN,
        }
    )
    security = SessionSecurity(service.settings, Reader())
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    app.include_router(run_router(service, security))
    app.include_router(planning_router(service, security))
    return TestClient(app, base_url=ORIGIN), service


@pytest.mark.parametrize("runtime", ["python", "connectors", "AI"])
def test_provider_catalog_for_workflow_runtime(
    endpoint: tuple[TestClient, Mock], monkeypatch: pytest.MonkeyPatch, runtime: str
) -> None:
    client, service = endpoint
    service.settings = service.settings.model_copy(
        update={
            "python_nodes_enabled": runtime == "python",
            "connectors_enabled": runtime == "connectors",
            "ai_node_model": "synthetic-2026-01-01" if runtime == "AI" else None,
        }
    )
    workspace = uuid4()
    repo = Mock()
    monkeypatch.setattr("conceptflowai.api.planning.TenancyRepository", Mock(return_value=repo))
    path = f"/api/v1/planning/providers?workspace_id={workspace}"
    assert client.get(path).status_code == 401
    client.cookies.set(SESSION_COOKIE, TOKEN)
    response = client.get(path)
    assert response.status_code == 200 and not service.settings.report_nodes_enabled
    assert response.json()[0]["models"] == [
        {"id": "exact-synthetic-model", "label": "Pinned test model"}
    ]
    assert "synthetic-private-key" not in response.text
    service.settings = service.settings.model_copy(
        update={"planning_external_workspace_denylist": (workspace,)}
    )
    assert client.get(path).json() == []
    repo.get_workspace.return_value = None
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("value", [None, False, 0, "", ["naïve", {"x": 1}]])
def test_export_json_keeps_values(endpoint: tuple[TestClient, Mock], value: Any) -> None:
    client, service = endpoint
    run_id = uuid4()
    path = f"/api/v1/runs/{run_id}/result/json"
    assert client.get(path).status_code == 401
    service.repository.get.assert_not_called()
    client.cookies.set(SESSION_COOKIE, TOKEN)
    service.repository.get.return_value = SimpleNamespace(
        state="SUCCEEDED", outputs={"result": value, "other": "private"}
    )
    response = client.get(path)
    assert json.loads(response.content) == value
    assert response.headers["Content-Disposition"] == 'attachment; filename="result.json"'
    assert "no-store" in response.headers["Cache-Control"]
    assert service.repository.get.call_args.args[1] == run_id


@pytest.mark.parametrize(
    ("state", "outputs"),
    [
        ("RUNNING", {"result": 1}),
        ("FAILED", {}),
        ("SUCCEEDED", None),
        ("SUCCEEDED", {"report": "artifact-id"}),
    ],
)
def test_download_requires_completed_result(
    endpoint: tuple[TestClient, Mock], state: str, outputs: Any
) -> None:
    client, service = endpoint
    client.cookies.set(SESSION_COOKIE, TOKEN)
    service.repository.get.return_value = SimpleNamespace(state=state, outputs=outputs)
    assert client.get(f"/api/v1/runs/{uuid4()}/result/pdf").status_code == 404


def test_pdf_is_literal_and_preserves_last_page() -> None:
    name, mime, data = result_file("Résumé\n" + "data\n" * 70 + "<end>", "pdf")
    assert (name, mime) == ("result.pdf", "application/pdf")
    pages = PdfReader(io.BytesIO(data)).pages
    assert (
        len(pages) == 2
        and "Résumé" in pages[0].extract_text()
        and "<end>" in pages[-1].extract_text()
    )
    with pytest.raises(ResultFileError, match="PDF_RESULT_TOO_LONG"):
        result_file("\n" * 12000, "pdf")


@pytest.mark.parametrize(
    ("value", "data"),
    [
        ({"filename": "table.csv", "content": "é,5\n"}, "é,5\n".encode()),
        ({"filename": "bytes.bin", "content_base64": "AP8="}, b"\x00\xff"),
        ({"filename": "empty.txt", "content": ""}, b""),
    ],
)
def test_named_file_download(endpoint: tuple[TestClient, Mock], value: Any, data: bytes) -> None:
    client, service = endpoint
    client.cookies.set(SESSION_COOKIE, TOKEN)
    service.repository.get.return_value = SimpleNamespace(
        state="SUCCEEDED", outputs={"result": value}
    )
    response = client.get(f"/api/v1/runs/{uuid4()}/result/file")
    assert response.content == data
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["Content-Disposition"] == f'attachment; filename="{value["filename"]}"'


@pytest.mark.parametrize(
    "value",
    [
        {"filename": "../escape", "content": "x"},
        {"filename": 'file"\r\n', "content": "x"},
        {"filename": "file", "content_base64": "%"},
        {"filename": "file", "content": 5},
        {"filename": "file", "content": "a", "content_base64": "Yg=="},
        "text",
    ],
)
def test_download_rejects_malformed_file(endpoint: tuple[TestClient, Mock], value: Any) -> None:
    client, service = endpoint
    client.cookies.set(SESSION_COOKIE, TOKEN)
    service.repository.get.return_value = SimpleNamespace(
        state="SUCCEEDED", outputs={"result": value}
    )
    response = client.get(f"/api/v1/runs/{uuid4()}/result/file")
    assert response.status_code == 422 and response.json()["code"] == "RESULT_FILE_INVALID"
