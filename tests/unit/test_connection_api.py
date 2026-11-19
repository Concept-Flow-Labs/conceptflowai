"""Real HTTP guards and safe projections, independent of database acceptance."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from conceptflowai.api.connections import connections_router
from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.connections.service import ConnectionServiceError
from tests.unit.test_connection_service import service
from tests.unit.test_scheduling_api import ORIGIN, TOKEN, Reader, headers


def api(*, enabled: bool = True) -> tuple[TestClient, Mock]:
    app_service, repository = service(enabled=enabled)
    configuration = app_service.settings.model_copy(update={"app_public_origin": ORIGIN})
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    @app.exception_handler(ConnectionServiceError)
    async def disabled(request: Request, error: ConnectionServiceError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    app.include_router(connections_router(app_service, SessionSecurity(configuration, Reader())))
    return TestClient(app, base_url=ORIGIN), repository


@pytest.mark.parametrize(
    "path",
    [
        f"/workspaces/{uuid4()}/connections",
        f"/connections/{uuid4()}/activate",
        f"/connections/{uuid4()}/pause",
        f"/connections/{uuid4()}/revoke",
        f"/connections/{uuid4()}/imports",
        f"/connection-imports/{uuid4()}/cancel",
    ],
)
def test_mutations_require_session_and_csrf_before_repository_work(path: str) -> None:
    client, repository = api()
    with client:
        assert client.post("/api/v1" + path, json={}).status_code == 401
        client.cookies.set(SESSION_COOKIE, TOKEN)
        assert client.post("/api/v1" + path, json={}).status_code == 403
    assert repository.mock_calls == []


@pytest.mark.parametrize("etag", [None, "1", 'W/"1"', '"01"', '"0"', '"1", "2"'])
def test_pause_requires_exact_resource_etag(etag: str | None) -> None:
    client, repository = api()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        result = client.post(
            f"/api/v1/connections/{uuid4()}/pause",
            headers=headers(**({"If-Match": etag} if etag else {})),
        )
    assert result.status_code == (428 if etag is None else 422)
    repository.pause.assert_not_called()


def test_http_json_uuid_is_decoded_and_disabled_cannot_be_overridden() -> None:
    client, repository = api(enabled=False)
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        body = {
            "name": "Reports",
            "policy_id": "fixture",
            "collection_id": str(uuid4()),
            "collection_policy_version": 1,
            "collection_policy_hash": "a" * 64,
        }
        result = client.post(
            f"/api/v1/workspaces/{uuid4()}/connections",
            json=body,
            headers=headers(**{"Idempotency-Key": "fixture"}),
        )
        assert result.status_code == 503 and result.json()["code"] == "CONNECTIONS_DISABLED"
        body["connections_enabled"] = True
        assert (
            client.post(
                f"/api/v1/workspaces/{uuid4()}/connections",
                json=body,
                headers=headers(**{"Idempotency-Key": "other"}),
            ).status_code
            == 422
        )
    repository.create.assert_not_called()


def test_cancel_uses_job_version_even_when_new_imports_disabled() -> None:
    client, repository = api(enabled=False)
    repository.cancel_import.side_effect = APIError(409, "FIXTURE_CALLED", "Fixture")
    job_id = uuid4()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        result = client.post(
            f"/api/v1/connection-imports/{job_id}/cancel", headers=headers(**{"If-Match": '"7"'})
        )
    assert result.status_code == 409 and result.json()["code"] == "FIXTURE_CALLED"
    assert repository.cancel_import.call_args.args[1:] == (job_id, 7)
