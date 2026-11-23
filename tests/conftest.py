"""Shared fixtures for workflow catalog discovery tests."""

import json
from pathlib import Path

import pytest

from conceptflowai.workflows import templates


@pytest.fixture
def template_catalog_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Load the test recipes in place of the empty application catalog."""
    directory = Path(__file__).parent / "fixtures" / "workflow_templates"
    monkeypatch.setattr(templates, "_read_asset", lambda name: (directory / name).read_text())


@pytest.fixture
def listed_catalog(template_catalog_assets: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise an installation that lists all its pinned template versions."""
    read_asset = templates._read_asset
    index = json.loads(read_asset("catalog.v1.json"))
    for record in index["versions"]:
        record["listed"] = True

    def read(name: str) -> str:
        return json.dumps(index) if name == "catalog.v1.json" else read_asset(name)

    monkeypatch.setattr(templates, "_read_asset", read)
