from pathlib import Path
from typing import Literal

import pytest
from fastapi.testclient import TestClient

from conceptflowai.api import app as implementation
from conceptflowai.api.app import create_app
from tests.unit.test_api import Probe, settings


def frontend(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log('static app')")
    (tmp_path / "index.html").write_text(
        "<!doctype html><title>ConceptFlow</title><div id='root'></div>"
    )
    return tmp_path


def test_built_app_routes_share_index_without_file_path_resolution(tmp_path: Path) -> None:
    root = frontend(tmp_path)
    configuration = settings().model_copy(update={"web_assets_directory": root})
    with TestClient(create_app(configuration, Probe())) as client:
        assert client.get("/", follow_redirects=False).headers["location"] == "/app"
        for path in ["/app", "/app/workflows/unknown", "/app/runs/id"]:
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert "script-src 'self'" in response.headers["content-security-policy"]
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert client.get("/app/assets/app.js").status_code == 200
        assert client.get("/app/assets/unknown.js").status_code == 404
        assert client.get("/app/assets/../../pyproject.toml").status_code == 404
        assert client.get("/api/v1/auth/session").status_code == 401
        assert client.get("/health/live").json() == {"status": "ok"}


def test_frontend_configuration_fails_closed_for_missing_build(tmp_path: Path) -> None:
    configuration = settings().model_copy(update={"web_assets_directory": tmp_path})
    with pytest.raises(ValueError, match="frontend build"):
        create_app(configuration, Probe())


def test_woff2_assets_have_a_media_type_without_system_mime_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = frontend(tmp_path)
    (root / "assets" / "font.woff2").write_bytes(b"wOF2")
    monkeypatch.setattr("starlette.responses.guess_type", lambda _: (None, None))
    configuration = settings().model_copy(update={"web_assets_directory": root})
    with TestClient(create_app(configuration, Probe())) as client:
        path = "/app/assets/font.woff2"
        response = client.get(path)
        assert response.status_code == 200 and response.content == b"wOF2"
        assert response.headers["content-type"] == "font/woff2"
        assert client.head(path).headers["content-type"] == "font/woff2"
        assert (
            client.get(path, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
        )


def test_native_backend_leaves_browser_routes_to_vite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = tmp_path / "apps/web/dist"
    build.mkdir(parents=True)
    frontend(build)
    monkeypatch.setattr(implementation, "__file__", str(tmp_path / "src/conceptflowai/api/app.py"))
    configuration = settings().model_copy(update={"web_assets_directory": None})
    cases: tuple[tuple[Literal["local_foundation", "native_standalone"], int], ...] = (
        ("local_foundation", 200),
        ("native_standalone", 404),
    )
    for profile, status in cases:
        with TestClient(create_app(configuration, Probe(), deployment_profile=profile)) as client:
            assert client.get("/app/").status_code == status
            assert client.get("/health/live").status_code == 200
