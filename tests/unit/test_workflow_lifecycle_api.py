"""Lifecycle tokens stay independent of draft tokens and require authenticated commands."""

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from conceptflowai.api.app import create_app
from conceptflowai.api.errors import APIError
from conceptflowai.api.workflows import lifecycle_version
from tests.unit.test_api import Probe, settings


def request(values: list[str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/workflows/00000000-0000-4000-8000-000000000001/archive",
            "headers": [(b"if-match", value.encode("latin-1")) for value in values],
        }
    )


@pytest.mark.parametrize("value", [1, 2, 2_147_483_647])
def test_exact_positive_lifecycle_version(value: int) -> None:
    assert lifecycle_version(request([f'"{value}"'])) == value


@pytest.mark.parametrize(
    "values",
    [
        [],
        [""],
        ["1"],
        ['"0"'],
        ['"-1"'],
        ['"01"'],
        ['"+1"'],
        ['" 1"'],
        ['"1.0"'],
        ['"2147483648"'],
        ['"' + "9" * 10000 + '"'],
        ['W/"1"'],
        ["*"],
        ['"1", "2"'],
        ['"1"', '"1"'],
        ['"00000000-0000-4000-8000-000000000001"'],
    ],
)
def test_lifecycle_version_rejects_missing_weak_duplicate_or_draft_tokens(
    values: list[str],
) -> None:
    with pytest.raises(APIError) as error:
        lifecycle_version(request(values))
    assert error.value.status == (428 if not values else 422)
    assert error.value.code == (
        "WORKFLOW_LIFECYCLE_VERSION_REQUIRED"
        if not values
        else "WORKFLOW_LIFECYCLE_VERSION_INVALID"
    )


@pytest.mark.parametrize("action", ["archive", "unarchive", "delete"])
def test_lifecycle_commands_require_login_and_keep_errors_private(action: str) -> None:
    probe = Probe()
    with TestClient(create_app(settings(), probe)) as client:
        path = "/api/v1/workflows/00000000-0000-4000-8000-000000000001"
        response = client.delete(path) if action == "delete" else client.post(f"{path}/{action}")
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert probe.calls == 0
