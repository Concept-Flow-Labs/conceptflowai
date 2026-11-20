"""Shared fixtures for workflow catalog discovery tests."""

import json

import pytest

from conceptflowai.workflows import templates


@pytest.fixture
def listed_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise an installation that lists all its pinned template versions."""
    read_asset = templates._read_asset
    index = json.loads(read_asset("catalog.v1.json"))
    for record in index["versions"]:
        record["listed"] = True

    def read(name: str) -> str:
        return json.dumps(index) if name == "catalog.v1.json" else read_asset(name)

    monkeypatch.setattr(templates, "_read_asset", read)
