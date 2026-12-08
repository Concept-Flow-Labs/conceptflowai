import asyncio
from typing import cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from conceptflowai.api.app import create_app
from conceptflowai.api.health import check_readiness
from conceptflowai.api.security import LOGIN_COOKIE
from conceptflowai.artifacts.storage import ObjectStorage, S3Storage
from conceptflowai.config import Settings
from conceptflowai.standalone.auth import (
    LocalIdentityProvider,
    LocalLoginLimiter,
    local_auth_router,
)


class Probe:
    def __init__(self, *, database_unavailable: bool = False, redis_slow: bool = False) -> None:
        self.database_unavailable = database_unavailable
        self.redis_slow = redis_slow
        self.calls = 0

    async def database(self) -> None:
        self.calls += 1
        if self.database_unavailable:
            raise ConnectionError("postgresql://user:secret@private-host/internal-db")

    async def redis(self) -> None:
        self.calls += 1
        if self.redis_slow:
            await asyncio.sleep(10)


def settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr("postgresql://test:test@localhost/test"),
        redis_url=SecretStr("redis://localhost:6379/0"),
        upload_max_bytes=1000,
        dependency_timeout_seconds=0.01,
    )


def test_liveness_does_not_probe_dependencies() -> None:
    probe = Probe(database_unavailable=True)
    with TestClient(create_app(settings(), probe)) as client:
        response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert probe.calls == 0


def test_native_login_form_preserves_browser_origin_without_referring_state() -> None:
    configuration = settings()
    provider = LocalIdentityProvider(configuration.app_public_origin, uuid4(), password="admin")
    state = "s" * 43
    provider.authorization_url(state, "n" * 43, "v" * 43)
    limiter = LocalLoginLimiter()
    app = create_app(configuration, Probe(), identity_provider=provider, login_limiter=limiter)
    app.include_router(local_auth_router(provider, limiter))
    with TestClient(app, base_url=configuration.app_public_origin) as client:
        client.cookies.set(LOGIN_COOKIE, "c" * 43)
        form = client.get("/api/v1/local-auth/login", params={"state": state})
        assert form.status_code == 200
        assert form.headers["Referrer-Policy"] == "strict-origin"
        assert form.headers["Cache-Control"] == "no-store"
        denied = client.post(
            "/api/v1/local-auth/login",
            data={"state": state, "username": "admin", "password": "admin"},
            headers={"Origin": "null"},
        )
        assert denied.status_code == 403
        assert denied.headers["Referrer-Policy"] == "no-referrer"


def test_ready_when_both_dependencies_respond() -> None:
    with TestClient(create_app(settings(), Probe())) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok", "redis": "ok"}}


@pytest.mark.parametrize("mode", ["failure", "timeout"])
def test_dependency_failure_is_bounded_and_redacted(mode: str) -> None:
    probe = Probe(database_unavailable=mode == "failure", redis_slow=mode == "timeout")
    with TestClient(create_app(settings(), probe)) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert "secret" not in response.text
    assert "private-host" not in response.text
    assert "unavailable" in response.text
    assert probe.calls == 2


def test_capabilities_reports_only_implemented_runtime_features() -> None:
    with TestClient(create_app(settings(), Probe())) as client:
        response = client.get("/api/v1/capabilities")
    assert response.status_code == 200
    result = response.json()
    assert result["limits"]["upload_max_bytes"] == 1000
    assert result["graph_schema_versions"] == ["1.0"]
    assert result["executable_node_types"] == [
        "data.map_fields",
        "logic.if",
        "logic.join",
        "logic.match",
        "logic.merge",
    ]
    assert result["model_providers"] == []
    assert result["features"].pop("workflow_persistence") is True
    assert result["features"].pop("connector_catalog") is True
    assert result["features"].pop("execution") is True
    assert not any(result["features"].values())


@pytest.mark.parametrize("external_processing", [True, False])
def test_capabilities_advertise_ai_node_only_when_external_processing_is_enabled(
    external_processing: bool,
) -> None:
    model = "gpt-test-2026-01-15"
    configured = settings().model_copy(
        update={
            "ai_node_model": model,
            "planning_external_processing_allowed": external_processing,
        }
    )
    with TestClient(create_app(configured, Probe())) as client:
        response = client.get("/api/v1/capabilities")
    assert response.status_code == 200
    expected = ["data.map_fields", "logic.if", "logic.join", "logic.match", "logic.merge"]
    assert response.json()["executable_node_types"] == (
        ["ai.analyze", *expected] if external_processing else expected
    )
    assert model not in response.text


def test_workflow_and_run_mutations_require_login() -> None:
    with TestClient(create_app(settings(), Probe())) as client:
        assert client.post("/api/v1/workspaces/ws_test/workflows", json={}).status_code == 401
        assert client.post("/api/v1/workflows/wf_test/runs", json={}).status_code == 401


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/templates"),
        ("GET", "/api/v1/connector-catalog"),
        ("GET", "/api/v1/connectors/oauth/callback?state=" + "s" * 43 + "&code=private"),
        ("POST", "/api/v1/templates/00000000-0000-4000-8000-000000000001/instantiate"),
        ("GET", "/api/v1/triggers/00000000-0000-4000-8000-000000000001"),
        ("GET", "/api/v1/triggers/00000000-0000-4000-8000-000000000001/preview"),
        ("POST", "/api/v1/hooks/00000000-0000-4000-8000-000000000001"),
    ],
)
def test_private_template_and_trigger_routes_never_cache_errors(method: str, path: str) -> None:
    probe = Probe()
    with TestClient(create_app(settings(), probe)) as client:
        response = client.request(method, path)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]
    assert probe.calls == 0


def test_probe_does_not_swallow_cancellation() -> None:
    async def cancelled() -> None:
        task = asyncio.create_task(check_readiness(Probe(redis_slow=True), 5))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled())


def test_readiness_rejects_unsafe_object_store_without_exposing_details() -> None:
    storage = Mock(spec=S3Storage)
    storage.check_ready.side_effect = RuntimeError("private storage key and signed URL")
    result = asyncio.run(check_readiness(Probe(), 0.1, cast(ObjectStorage, storage)))
    assert result.status == "not_ready"
    assert result.checks["object_store"] == "unavailable"
    assert "private storage key" not in result.model_dump_json()
