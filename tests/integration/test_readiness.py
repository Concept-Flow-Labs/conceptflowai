"""Run against actual dependencies, never an in-memory substitute."""

import os

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conceptflowai.api.app import create_app
from conceptflowai.config import Settings

pytestmark = pytest.mark.integration


def test_real_dependency_readiness() -> None:
    try:
        settings = Settings()
    except ValidationError:
        if os.environ.get("CFA_REQUIRE_INTEGRATION") == "1":
            pytest.fail("Integration checks require valid DATABASE_URL and REDIS_URL configuration")
        pytest.skip("Configure .env or DATABASE_URL and REDIS_URL for real dependency tests")
    with TestClient(create_app(settings)) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200, response.text
    checks = {"database": "ok", "redis": "ok"}
    if settings.artifacts_enabled:
        checks["object_store"] = "ok"
    assert response.json() == {"status": "ready", "checks": checks}
