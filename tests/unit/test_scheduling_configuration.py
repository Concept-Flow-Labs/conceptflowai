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


def test_scheduler_enablement_requires_installed_report_runtime() -> None:
    with pytest.raises(ValidationError, match="installed report nodes"):
        SchedulerWorkerSettings(
            _env_file=None,
            scheduler_database_url="postgresql://fixture:fixture@localhost/fixture",
            schedules_enabled=True,
        )
    with pytest.raises(ValidationError, match="installed report nodes"):
        Settings(
            _env_file=None,
            database_url="postgresql://fixture:fixture@localhost/fixture",
            redis_url="redis://localhost:6379/0",
            schedules_enabled=True,
        )
