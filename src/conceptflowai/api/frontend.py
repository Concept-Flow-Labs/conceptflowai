"""Serve the built same-origin browser app without exposing source or private data."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles


def mount_frontend(app: FastAPI, directory: Path | None) -> None:
    if directory is None:
        return
    root = directory.resolve()
    if not (root / "index.html").is_file() or not (root / "assets").is_dir():
        raise ValueError("The configured frontend build must contain index.html and assets")
    app.mount("/app/assets", StaticFiles(directory=root / "assets"), name="web-assets")

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/app", status_code=303)

    @app.api_route("/app", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/app/{page:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def browser_app(page: str = "") -> FileResponse:
        # The client router owns application paths. Never map path text to files.
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-store"})
