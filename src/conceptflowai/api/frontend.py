"""Serve the built same-origin browser app without exposing source or private data."""

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope


class _FrontendAssets(StaticFiles):
    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        if isinstance(response, FileResponse) and Path(full_path).suffix.lower() == ".woff2":
            # Minimal Linux images may omit the system MIME table.
            response.headers["content-type"] = "font/woff2"
        return response


def mount_frontend(app: FastAPI, directory: Path | None) -> None:
    if directory is None:
        return
    root = directory.resolve()
    if not (root / "index.html").is_file() or not (root / "assets").is_dir():
        raise ValueError("The configured frontend build must contain index.html and assets")
    app.mount("/app/assets", _FrontendAssets(directory=root / "assets"), name="web-assets")

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/app", status_code=303)

    @app.api_route("/app", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/app/{page:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def browser_app(page: str = "") -> FileResponse:
        # The client router owns application paths. Never map path text to files.
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-store"})
