from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
