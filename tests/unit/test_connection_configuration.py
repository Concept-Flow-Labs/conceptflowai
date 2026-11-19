from pathlib import Path

import pytest
from pydantic import ValidationError

from conceptflowai.config import ConnectionWorkerSettings, Settings
from conceptflowai.connections.configuration import ConnectionConfiguration
from tests.unit.test_connection_broker import harness


def worker(**updates: object) -> ConnectionWorkerSettings:
    return ConnectionWorkerSettings.model_validate(
        {
            "connection_database_url": "postgresql://fixture:fixture@localhost/fixture",
            **updates,
        }
    )


def test_disabled_source_worker_requires_no_provider_or_object_credentials() -> None:
    settings = worker()
    assert not settings.connections_enabled and settings.connection_providers == ()
    assert settings.model_config["env_file"] == ".env.connections"
    assert "fixture:fixture" not in repr(settings)


@pytest.mark.parametrize(
    "updates",
    [
        {"connection_database_url": "mysql://fixture:fixture@localhost/fixture"},
        {"connections_enabled": True},
        {"connection_lease_seconds": 61},
        {"connection_max_active_imports": 6},
        {"connection_heartbeat_seconds": 15, "connection_lease_seconds": 30},
        {"database_url": "postgresql://fixture:fixture@localhost/fixture"},
        {"openai_api_key": "private-fixture-secret"},
        {"object_store_access_key": "too-broad-api-key"},
    ],
)
def test_invalid_or_foreign_worker_credentials_are_rejected(updates: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        worker(**updates)


def test_duplicate_operator_ids_are_rejected_and_secrets_are_hidden() -> None:
    broker, _, _, _ = harness()
    with pytest.raises(ValidationError):
        ConnectionConfiguration(connection_providers=(broker.policy, broker.policy))
    result = ConnectionConfiguration(connection_providers=(broker.policy,))
    assert "private-fixture-secret" not in repr(result)


def test_api_cannot_enable_imports_without_private_collections() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql://fixture:fixture@localhost/fixture",
            redis_url="redis://localhost:6379/0",
            connections_enabled=True,
        )


def test_worker_does_not_load_general_api_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "OPENAI_API_KEY=private-fixture-secret\nCONNECTIONS_ENABLED=true\n"
    )
    settings = ConnectionWorkerSettings(
        connection_database_url="postgresql://fixture:fixture@localhost/fixture"
    )
    assert not settings.connections_enabled
