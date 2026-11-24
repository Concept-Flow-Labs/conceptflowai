"""HTTP guard checks without substituting fixtures for database acceptance."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from conceptflowai.api.errors import APIError
from conceptflowai.api.scheduling import scheduling_router
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.auth.models import Principal
from conceptflowai.scheduling.service import SchedulingService, SchedulingServiceError
from tests.unit.test_scheduling_service import settings

ORIGIN = "https://localhost:8000"
TOKEN, CSRF = "a" * 43, "b" * 43


class Reader:
    def principal(self, token: str) -> Principal | None:
        return (
            Principal(uuid4(), None, CSRF, datetime.now(UTC) + timedelta(hours=1))
            if token == TOKEN
            else None
        )


def api() -> tuple[TestClient, Mock]:
    configuration = settings().model_copy(update={"app_public_origin": ORIGIN})
    repository = Mock()
    service = SchedulingService(configuration, repository, Mock())
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    @app.exception_handler(SchedulingServiceError)
    async def disabled(request: Request, error: SchedulingServiceError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    app.include_router(scheduling_router(service, SessionSecurity(configuration, Reader())))
    return TestClient(app, base_url=ORIGIN), repository


def headers(**extra: str) -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": CSRF, **extra}


@pytest.mark.parametrize(
    "path",
    [
        "/schedules/preview",
        f"/workspaces/{uuid4()}/input-collections",
        f"/input-collections/{uuid4()}/items",
        f"/input-items/{uuid4()}/release",
        f"/schedules/{uuid4()}/activate",
        f"/schedules/{uuid4()}/pause",
    ],
)
def test_scheduling_mutations_require_session_before_private_work(path: str) -> None:
    client, repository = api()
    with client:
        result = client.post("/api/v1" + path, json={})
    assert result.status_code == 401
    assert repository.mock_calls == []


def test_preview_requires_csrf_and_returns_explicit_local_utc_instants() -> None:
    client, repository = api()
    body = {
        "recurrence": {"kind": "daily", "timezone": "Europe/Berlin", "local_time": "02:30"},
        "after": "2026-03-28T23:00:00Z",
        "count": 2,
    }
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        assert client.post("/api/v1/schedules/preview", json=body).status_code == 403
        response = client.post("/api/v1/schedules/preview", json=body, headers=headers())
    assert response.status_code == 200, response.text
    assert response.json()["occurrences"][0] == {
        "scheduled_for": "2026-03-30T00:30:00Z",
        "local_time": "2026-03-30T02:30:00+02:00",
    }
    assert repository.mock_calls == []


@pytest.mark.parametrize("etag", [None, "1", 'W/"1"', '"01"', '"0"', '"1", "2"'])
def test_pause_requires_one_exact_resource_version(etag: str | None) -> None:
    client, repository = api()
    values = headers(**({"If-Match": etag} if etag is not None else {}))
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.post(f"/api/v1/schedules/{uuid4()}/pause", headers=values)
    assert response.status_code == (428 if etag is None else 422)
    repository.pause_binding.assert_not_called()


def test_disabled_admission_cannot_be_enabled_by_client_payload() -> None:
    client, repository = api()
    path = f"/api/v1/workspaces/{uuid4()}/input-collections"
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.post(
            path, json={"name": "Daily inputs"}, headers=headers(**{"Idempotency-Key": "fixture"})
        )
        assert (
            response.status_code == 503 and response.json()["code"] == "INPUT_COLLECTIONS_DISABLED"
        )
        rejected = client.post(
            path,
            json={"name": "Daily inputs", "schedules_enabled": True},
            headers=headers(**{"Idempotency-Key": "fixture2"}),
        )
        assert rejected.status_code == 422
    repository.create_collection.assert_not_called()
