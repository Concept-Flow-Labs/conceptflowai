from pathlib import Path

import pytest
from pydantic import ValidationError

from conceptflowai.config import SchedulerWorkerSettings, Settings


def test_scheduler_configuration_has_no_provider_or_storage_credentials() -> None:
    settings = SchedulerWorkerSettings(
        _env_file=None,
        scheduler_database_url="postgresql://fixture:secret-fixture@localhost/fixture",
    )
    assert settings.schedules_enabled is False
    assert "secret-fixture" not in repr(settings)
    assert not any(
        "key" in name or "secret" in name for name in SchedulerWorkerSettings.model_fields
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("scheduler_max_bindings_per_workspace", 101),
        ("input_collection_max_items", 10_001),
        ("scheduler_misfire_grace_seconds", 901),
        ("runtime_max_active_runs", 11),
        ("scheduler_batch_size", 101),
    ],
)
def test_scheduler_settings_reject_unbounded_values(
    field: str, value: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValidationError):
        SchedulerWorkerSettings.model_validate(
            {
                "scheduler_database_url": "postgresql://fixture:fixture@localhost/fixture",
                field: value,
            }
        )


def test_scheduler_enablement_requires_an_installed_execution_profile() -> None:
    with pytest.raises(ValidationError, match="installed report or Python/JSON trigger profile"):
        SchedulerWorkerSettings(
            _env_file=None,
            scheduler_database_url="postgresql://fixture:fixture@localhost/fixture",
            schedules_enabled=True,
        )
    with pytest.raises(ValidationError, match="installed report or Python/JSON trigger profile"):
        Settings(
            _env_file=None,
            database_url="postgresql://fixture:fixture@localhost/fixture",
            redis_url="redis://localhost:6379/0",
            schedules_enabled=True,
        )


def test_json_only_scheduling_configuration_needs_no_artifact_credentials() -> None:
    image = "sha256:" + "a" * 64
    api = Settings(
        _env_file=None,
        database_url="postgresql://fixture:fixture@localhost/fixture",
        redis_url="redis://localhost:6379/0",
        schedules_enabled=True,
        python_nodes_enabled=True,
        json_triggers_enabled=True,
        sandbox_image_digest=image,
        sandbox_socket_path=Path("/fixture/runner.sock"),
    )
    worker = SchedulerWorkerSettings(
        _env_file=None,
        scheduler_database_url="postgresql://fixture:fixture@localhost/fixture",
        schedules_enabled=True,
        python_nodes_enabled=True,
        json_triggers_enabled=True,
        sandbox_image_digest=image,
    )
    assert api.artifacts_enabled is False and api.report_nodes_enabled is False
    assert worker.report_nodes_enabled is False
    assert "sandbox_socket_path" not in SchedulerWorkerSettings.model_fields
