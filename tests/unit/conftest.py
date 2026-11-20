"""Keep developer credentials out of unit tests that exercise automatic discovery."""

import os

import pytest

from conceptflowai.planning.provider_presets import PRESET_KEY_FIELDS


@pytest.fixture(autouse=True)
def isolate_provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.lower() in PRESET_KEY_FIELDS:
            monkeypatch.delenv(name)
