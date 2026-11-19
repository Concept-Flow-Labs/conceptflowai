"""Deletion HTTP review guards; real owner/RLS acceptance is a separate gate."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from conceptflowai.api.errors import APIError
from conceptflowai.api.operations import operations_router
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.auth.models import Principal
from conceptflowai.operations.repository import WorkspaceDeletionPlan, WorkspaceDeletionRecord
from tests.unit.test_scheduling_service import settings

ORIGIN, TOKEN, CSRF = "https://localhost:8000", "a" * 43, "b" * 43
NOW = datetime(2026, 11, 19, 5, tzinfo=UTC)


def api(*, enabled: bool = True) -> tuple[TestClient, Mock, str]:
    owner, workspace_id = uuid4(), uuid4()
    configuration = settings().model_copy(
        update={
            "app_public_origin": ORIGIN,
            "workspace_deletion_requests_enabled": enabled,
        }
    )
    repository = Mock()
    repository.plan.return_value = WorkspaceDeletionPlan(
        workspace_id,
        "ACTIVE",
        1,
        "fixture-v1",
        {"artifacts": 3},
        {"runs": 1},
        1,
        1,
        NOW + timedelta(minutes=15),
        NOW + timedelta(minutes=10),
        300,
        NOW,
        NOW + timedelta(minutes=15),
        "c" * 64,
    )
    repository.request.return_value = WorkspaceDeletionRecord(
        uuid4(),
        workspace_id,
        owner,
        uuid4(),
        "fixture-v1",
        "FENCED",
        "AWAITING_OPERATOR",
        1,
        "c" * 64,
        {"private_snapshot_extra": "must-not-leave-status"},
        NOW,
        NOW + timedelta(minutes=15),
    )
    reader = Mock()
    reader.principal.return_value = Principal(owner, None, CSRF, NOW + timedelta(hours=1))
    app = FastAPI()

    @app.exception_handler(APIError)
    async def error(request: Request, failure: APIError) -> JSONResponse:
        return JSONResponse(status_code=failure.status, content={"code": failure.code})

    app.include_router(
        operations_router(configuration, repository, SessionSecurity(configuration, reader))
    )
    return TestClient(app, base_url=ORIGIN), repository, str(workspace_id)


def headers() -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": CSRF, "If-Match": '"1"', "Idempotency-Key": "fixture"}


def test_review_has_scope_version_counts_and_explicit_operator_erasure_gate() -> None:
    client, repository, identifier = api(enabled=False)
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.get(f"/api/v1/workspaces/{identifier}/deletion-plan")
    assert response.status_code == 200, response.text
    assert response.headers["etag"] == '"1"'
    body = response.json()
    assert body["workspace_id"] == identifier and body["record_counts"] == {"artifacts": 3}
    assert body["uncertain_effects"] == 1 and body["request_enabled"] is False
    assert "not configured" in body["backup_retention_notice"]
    repository.request.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"confirmation": "delete"},
        {"confirmation": ""},
        {"confirmation": True},
        {"plan_hash": "bad"},
        {"new_owner": "attacker"},
    ],
)
def test_deletion_requires_exact_review_and_typed_confirmation(change: dict[str, object]) -> None:
    client, repository, identifier = api()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        result = client.post(
            f"/api/v1/workspaces/{identifier}/deletion",
            json={"plan_hash": "c" * 64, "confirmation": "DELETE", **change},
            headers=headers(),
        )
    assert result.status_code == 422
    repository.request.assert_not_called()


def test_accepted_request_reports_fence_not_completed_erasure() -> None:
    client, repository, identifier = api()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        result = client.post(
            f"/api/v1/workspaces/{identifier}/deletion",
            json={"plan_hash": "c" * 64, "confirmation": "DELETE"},
            headers=headers(),
        )
    assert result.status_code == 202, result.text
    assert result.headers["location"].endswith(f"/{identifier}/deletion")
    body = result.json()
    assert body["state"] == "FENCED" and body["phase"] == "AWAITING_OPERATOR"
    assert "reviewed_plan" not in body and "must-not-leave-status" not in result.text
    assert repository.request.call_args.args[2:5] == (1, "c" * 64, "fixture")


def test_request_flag_and_csrf_cannot_be_bypassed() -> None:
    client, repository, identifier = api(enabled=False)
    path = f"/api/v1/workspaces/{identifier}/deletion"
    with client:
        # No session cookie: the security reader must not be called.
        assert client.post(path, json={}).status_code == 401
        client.cookies.set(SESSION_COOKIE, TOKEN)
        assert client.post(path, json={}).status_code == 403
        response = client.post(
            path, json={"plan_hash": "c" * 64, "confirmation": "DELETE"}, headers=headers()
        )
    assert response.status_code == 503
    repository.request.assert_not_called()
