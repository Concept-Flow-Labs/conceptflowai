"""Real HTTP authentication/body/schema guards; SQL admission is tested separately."""

from typing import cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.api.triggers import trigger_router
from conceptflowai.triggers.repository import CreatedTrigger, TriggerAdmission, _record
from conceptflowai.triggers.service import JsonTriggerService
from tests.unit.test_json_triggers import trigger_row
from tests.unit.test_scheduling_api import ORIGIN, TOKEN, Reader, headers
from tests.unit.test_scheduling_service import settings


def api() -> tuple[TestClient, Mock]:
    service = Mock()
    app = FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    configuration = settings().model_copy(update={"app_public_origin": ORIGIN})
    app.include_router(
        trigger_router(cast(JsonTriggerService, service), SessionSecurity(configuration, Reader()))
    )
    return TestClient(app, base_url=ORIGIN), service


@pytest.mark.parametrize(
    "path",
    [
        f"/workflows/{uuid4()}/triggers",
        f"/triggers/{uuid4()}/activate",
        f"/triggers/{uuid4()}/pause",
        f"/triggers/{uuid4()}/revoke",
    ],
)
def test_owner_commands_require_session_and_csrf_before_private_work(path: str) -> None:
    client, service = api()
    with client:
        assert client.post("/api/v1" + path, json={}).status_code == 401
        client.cookies.set(SESSION_COOKIE, TOKEN)
        assert client.post("/api/v1" + path, json={}).status_code == 403
    assert service.mock_calls == []


@pytest.mark.parametrize("etag", [None, "1", 'W/"1"', '"01"', '"0"', '"1", "2"'])
def test_mutations_require_exact_strong_version(etag: str | None) -> None:
    client, service = api()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.post(
            f"/api/v1/triggers/{uuid4()}/pause",
            headers=headers(**{"Idempotency-Key": "pause", **({"If-Match": etag} if etag else {})}),
        )
    assert response.status_code == (428 if etag is None else 422)
    service.transition.assert_not_called()


def test_create_returns_token_once_but_owned_read_has_no_secret_field() -> None:
    client, service = api()
    row = _record(trigger_row())
    service.create.return_value = CreatedTrigger(row, "a" * 43)
    service.repository.get.return_value = row
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.post(
            f"/api/v1/workflows/{row.workflow_id}/triggers",
            json={
                "name": "Hook",
                "kind": "webhook",
                "revision": 1,
                "execution_hash": row.execution_hash,
            },
            headers=headers(**{"Idempotency-Key": "create"}),
        )
        assert response.status_code == 201 and response.json()["webhook_token"] == "a" * 43
        assert response.headers["etag"] == '"1"'
        view = client.get(f"/api/v1/triggers/{row.id}")
    assert view.status_code == 200
    assert "webhook_token" not in view.json() and "token_hash" not in view.json()


@pytest.mark.parametrize(
    "authorization", [None, "Basic private", "Bearer short", "Bearer " + "!" * 43]
)
def test_webhook_requires_explicit_well_formed_bearer_without_session_fallback(
    authorization: str | None,
) -> None:
    client, service = api()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.post(
            f"/api/v1/hooks/{uuid4()}",
            json={},
            headers={
                "Idempotency-Key": "request",
                **({"Authorization": authorization} if authorization else {}),
            },
        )
    assert response.status_code == 401
    service.invoke.assert_not_called()


def test_webhook_accepts_raw_json_inputs_without_cookie_or_csrf() -> None:
    client, service = api()
    trigger_id = uuid4()
    service.invoke.return_value = TriggerAdmission(uuid4(), "QUEUED", 1, "b" * 64, False)
    with client:
        response = client.post(
            f"/api/v1/hooks/{trigger_id}",
            json={"message": "private payload"},
            headers={"Authorization": "Bearer " + "a" * 43, "Idempotency-Key": "external-request"},
        )
    assert response.status_code == 202
    assert service.invoke.call_args.args == (
        trigger_id,
        "a" * 43,
        {"message": "private payload"},
        "external-request",
    )
    assert "private payload" not in response.text and "a" * 43 not in response.text


def test_webhook_rejects_duplicate_authorization_headers_before_service_work() -> None:
    client, service = api()
    with client:
        response = client.post(
            f"/api/v1/hooks/{uuid4()}",
            json={},
            headers=[
                ("Authorization", "Bearer " + "a" * 43),
                ("Authorization", "Bearer " + "b" * 43),
                ("Idempotency-Key", "request"),
            ],
        )
    assert response.status_code == 401
    service.invoke.assert_not_called()


def test_webhook_requires_external_idempotency_key_before_service_work() -> None:
    client, service = api()
    with client:
        response = client.post(
            f"/api/v1/hooks/{uuid4()}",
            json={},
            headers={"Authorization": "Bearer " + "a" * 43},
        )
    assert response.status_code == 422
    service.invoke.assert_not_called()


@pytest.mark.parametrize("body", [b'{"x":1,"x":2}', b'{"x":NaN}', b"[]", b"null", b'{"x":1e999}'])
def test_webhook_rejects_nonobject_duplicate_or_nonfinite_json(body: bytes) -> None:
    client, service = api()
    with client:
        response = client.post(
            f"/api/v1/hooks/{uuid4()}",
            content=body,
            headers={
                "Authorization": "Bearer " + "a" * 43,
                "Idempotency-Key": "request",
                "Content-Type": "application/json",
            },
        )
    assert response.status_code == 422
    service.invoke.assert_not_called()


def test_webhook_body_is_bounded_before_admission() -> None:
    client, service = api()
    with client:
        response = client.post(
            f"/api/v1/hooks/{uuid4()}",
            content=b'{"x":"' + b"x" * 262_144 + b'"}',
            headers={
                "Authorization": "Bearer " + "a" * 43,
                "Idempotency-Key": "request",
                "Content-Type": "application/json",
            },
        )
    assert response.status_code == 413
    service.invoke.assert_not_called()


def test_pause_rejects_any_body_and_openapi_declares_create_and_activate_commands() -> None:
    client, service = api()
    with client:
        client.cookies.set(SESSION_COOKIE, TOKEN)
        response = client.post(
            f"/api/v1/triggers/{uuid4()}/pause",
            content=b"x",
            headers=headers(**{"If-Match": '"1"', "Idempotency-Key": "pause"}),
        )
        schema = client.get("/openapi.json").json()
    assert response.status_code == 422
    service.transition.assert_not_called()
    assert "requestBody" in schema["paths"]["/api/v1/workflows/{workflow_id}/triggers"]["post"]
    assert "requestBody" in schema["paths"]["/api/v1/triggers/{trigger_id}/activate"]["post"]
    hook = schema["paths"]["/api/v1/hooks/{trigger_id}"]["post"]
    assert "requestBody" in hook
    assert {item["name"] for item in hook["parameters"]} >= {"Authorization", "Idempotency-Key"}
