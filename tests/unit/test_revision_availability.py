"""Revision HTTP projections use the execution kernel, without running nodes."""

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import Engine

import conceptflowai.api.app as application
from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.api.workflows import revision_view, workflow_router
from conceptflowai.auth.models import Principal
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import ExecutableNode, ExecutionKernel, KernelError, NodeContext
from conceptflowai.workflows.documents import (
    InstalledImplementation,
    admit_draft,
    publication_snapshot,
)
from conceptflowai.workflows.repository import RevisionRecord
from conceptflowai.workflows.service import WorkflowService
from conceptflowai.workflows.validation import validate_workflow
from tests.unit.test_api import Probe, settings

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://localhost:8000"
TOKEN, CSRF = "a" * 43, "b" * 43
ACTOR = uuid4()


class Reader:
    def principal(self, token: str) -> Principal | None:
        return (
            Principal(ACTOR, None, CSRF, datetime.now(UTC) + timedelta(hours=1))
            if token == TOKEN
            else None
        )


def stored_revision(*, stale: bool = False) -> RevisionRecord:
    workflow_id = uuid4()
    definition = admit_draft(
        json.loads((ROOT / "packages/workflow-schema/fixtures/ai-node.valid.json").read_text()),
        workflow_id,
    )
    implementations = installed_kernel(ai_node_model="synthetic-model").installed_implementations()
    if stale:
        implementations = {
            key: InstalledImplementation("0" * 64, copy.deepcopy(value.asset_digests))
            for key, value in implementations.items()
        }
    snapshot = publication_snapshot(definition, 1, implementations)
    return RevisionRecord(
        uuid4(),
        workflow_id,
        uuid4(),
        1,
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
        ACTOR,
        str(uuid4()),
        datetime.now(UTC),
    )


def route_client(record: RevisionRecord, kernel: ExecutionKernel | None) -> TestClient:
    service = Mock(spec=WorkflowService)
    service.publish.return_value = record
    service.repository = Mock()
    service.repository.list_revisions.return_value = [record]
    service.repository.get_revision.return_value = record
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    configuration = settings().model_copy(update={"app_public_origin": ORIGIN})
    app.include_router(
        workflow_router(service, SessionSecurity(configuration, Reader()), kernel=kernel)
    )
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, TOKEN)
    return client


@pytest.mark.parametrize("path", ["publish", "list", "get"])
@pytest.mark.parametrize("mode", ["current", "missing", "stale"])
def test_publication_list_and_detail_use_current_snapshot_verification(
    path: str, mode: str
) -> None:
    record = stored_revision(stale=mode == "stale")
    kernel = (
        ExecutionKernel()
        if mode == "missing"
        else installed_kernel(ai_node_model="synthetic-model")
    )
    with route_client(record, kernel) as client:
        base = f"/api/v1/workflows/{record.workflow_id}"
        if path == "publish":
            response = client.post(
                base + "/publish",
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": CSRF,
                    "If-Match": '"' + record.source_draft_edit_token + '"',
                    "Idempotency-Key": uuid4().hex,
                },
            )
            assert response.status_code == 201
            result = response.json()
        elif path == "list":
            response = client.get(base + "/revisions")
            assert response.status_code == 200
            result = response.json()[0]
        else:
            response = client.get(base + "/revisions/1")
            assert response.status_code == 200
            result = response.json()
    assert result["execution_available"] is (mode == "current")
    assert result["execution_hash"] == record.execution_hash
    assert result["pinned_dependencies"] == record.pinned_dependencies


def test_richer_portable_graph_and_absent_kernel_remain_unavailable() -> None:
    record = stored_revision()
    branch = json.loads(
        (ROOT / "packages/workflow-schema/fixtures/branch-report.valid.json").read_text()
    )
    assert validate_workflow(branch).valid
    assert (
        revision_view(
            replace(record, definition=branch), installed_kernel(ai_node_model="synthetic-model")
        ).execution_available
        is False
    )
    assert revision_view(record).execution_available is False


def never_execute(
    inputs: dict[str, object], config: dict[str, object], context: NodeContext
) -> dict[str, object]:
    raise AssertionError("Revision projection must never execute a node")


@pytest.mark.parametrize(
    "failure",
    [KernelError("NODE_IMPLEMENTATION_CHANGED"), FileNotFoundError("private path never exposed")],
)
def test_current_installation_is_rechecked_and_missing_assets_fail_closed(
    failure: Exception,
) -> None:
    record = stored_revision()
    verifier = Mock(side_effect=failure)
    kernel = ExecutionKernel(
        {
            key: ExecutableNode(value, never_execute)
            for key, value in installed_kernel(ai_node_model="synthetic-model")
            .installed_implementations()
            .items()
        },
        registry_verifier=verifier,
    )
    assert revision_view(record, kernel).execution_available is False
    verifier.assert_called_once_with(kernel)


def test_application_factory_passes_its_actual_runtime_kernel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = stored_revision()
    repository = Mock()
    repository.get_revision.return_value = record
    repository.list_revisions.return_value = [record]
    monkeypatch.setattr(application, "WorkflowRepository", lambda engine: repository)
    monkeypatch.setattr(application, "AuthStore", lambda engine: Reader())
    configuration = settings().model_copy(
        update={"app_public_origin": ORIGIN, "api_public_origin": ORIGIN}
    )
    with TestClient(
        application.create_app(
            configuration,
            Probe(),
            database_engine=Mock(spec=Engine),
            runtime_kernel=installed_kernel(ai_node_model="synthetic-model"),
        ),
        base_url=ORIGIN,
    ) as client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.get(f"/api/v1/workflows/{record.workflow_id}/revisions/1")
        assert response.status_code == 200
        assert response.json()["execution_available"] is True
        assert UUID(response.json()["id"]) == record.id
