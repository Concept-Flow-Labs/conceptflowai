from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conceptflowai.api.errors import APIError
from conceptflowai.api.notifications import ReadNotifications, notifications_router
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.operations.notifications import (
    NotificationError,
    NotificationsRepository,
    notification,
)
from tests.unit.test_scheduling_api import ORIGIN, TOKEN, Reader, headers
from tests.unit.test_scheduling_service import settings


def test_dedupe_key_is_stable_and_payload_never_becomes_notification_content() -> None:
    identifier, at = uuid4(), datetime(2026, 11, 19, tzinfo=UTC)
    first = notification(
        "run",
        identifier,
        "FAILED",
        "private customer data",
        at,
        f"/app/runs/{identifier}",
        "Run needs attention",
    )
    again = notification(
        "run",
        identifier,
        "FAILED",
        "INPUT_INVALID",
        at,
        f"/app/runs/{identifier}",
        "Run needs attention",
    )
    assert first.event_key == again.event_key and len(first.event_key) == 64
    assert first.error_code is None and again.error_code == "INPUT_INVALID"
    assert "private customer data" not in repr(first)
    assert (
        notification("run", identifier, "SUCCEEDED", None, at, first.target, first.title).event_key
        != first.event_key
    )


@pytest.mark.parametrize("keys", [(), ("bad",), ("a" * 64, "a" * 64), ("a" * 64,) * 101])
def test_invalid_read_keys_never_access_database(keys: tuple[str, ...]) -> None:
    repository = NotificationsRepository(Mock())
    with pytest.raises(NotificationError) as error:
        repository.mark_read(uuid4(), uuid4(), keys)
    assert error.value.status == 422
    assert repository.engine.mock_calls == []  # type: ignore[attr-defined]


def api() -> tuple[TestClient, Mock]:
    configuration = settings().model_copy(update={"app_public_origin": ORIGIN})
    repository, app = Mock(spec=NotificationsRepository), FastAPI()

    @app.exception_handler(APIError)
    async def safe_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"code": error.code})

    app.include_router(notifications_router(repository, SessionSecurity(configuration, Reader())))
    return TestClient(app, base_url=ORIGIN), repository


def test_private_http_reads_and_mutations_require_session_and_csrf() -> None:
    client, repository = api()
    path = f"/api/v1/workspaces/{uuid4()}/notifications"
    with client:
        assert client.get(path).status_code == 401
        assert client.post(path + "/read", json={"event_keys": ["a" * 64]}).status_code == 401
        client.cookies.set(SESSION_COOKIE, TOKEN)
        assert client.post(path + "/read", json={"event_keys": ["a" * 64]}).status_code == 403
        assert repository.mock_calls == []
        repository.mark_read.return_value = 1
        result = client.post(path + "/read", json={"event_keys": ["a" * 64]}, headers=headers())
    assert result.status_code == 200 and result.json() == {"marked": 1}
    assert repository.mark_read.call_args.args[-1] == ("a" * 64,)


@pytest.mark.parametrize(
    "body",
    [
        {"event_keys": [1]},
        {"event_keys": []},
        {"event_keys": ["a"], "recipient_user_id": str(uuid4())},
    ],
)
def test_read_request_preserves_strict_elements_and_actor_binding(body: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ReadNotifications.model_validate(body)
