from typing import Any, cast

import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.config import RuntimeWorkerSettings, Settings


def configuration(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": SecretStr("postgresql://tester:private-password@localhost/test"),
        "redis_url": SecretStr("redis://:private-password@localhost:6379/0"),
        **overrides,
    }
    # Invalid runtime values are intentional in configuration validation tests.
    return Settings(_env_file=None, **cast(Any, values))


def test_defaults_and_secret_redaction() -> None:
    settings = configuration()
    assert settings.upload_max_bytes == 26_214_400
    assert "private-password" not in repr(settings)
    assert "private-password" not in settings.model_dump_json()


def test_environment_is_loaded_and_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UPLOAD_MAX_BYTES", "1234")
    assert configuration().upload_max_bytes == 1234


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("app_env", "production"),
        ("database_url", "https://private-password@localhost/test"),
        ("database_url", "postgresql+asyncpg://tester:private-password@localhost/test"),
        ("redis_url", "https://private-password@localhost/test"),
        ("upload_max_bytes", 0),
        ("upload_max_bytes", 26_214_401),
        ("table_max_rows", 10_001),
        ("graph_max_nodes", 101),
        ("graph_max_edges", 201),
        ("dependency_timeout_seconds", 0),
        ("dependency_timeout_seconds", 11),
        ("run_active_timeout_seconds", 1801),
        ("step_inline_json_max_bytes", 262_145),
        ("app_public_origin", "http://localhost:8000/path"),
        ("app_public_origin", "http://private-password@localhost:8000"),
        ("app_public_origin", "http://example.com"),
        ("app_public_origin", "http://localhost:invalid"),
        ("app_public_origin", "http://localhost:99999"),
        ("api_public_origin", "http://localhost:9000"),
        ("oidc_client_id", "client-without-issuer"),
        ("oidc_issuer_url", "http://localhost:8081/realms/test"),
        ("oidc_client_secret", "private-password"),
        ("auth_session_ttl_seconds", 0),
        ("auth_login_ttl_seconds", 601),
        ("artifacts_enabled", True),
        ("artifact_upload_ttl_seconds", 901),
        ("artifact_download_ttl_seconds", 301),
        ("artifact_retention_days", 0),
        ("artifact_orphan_grace_seconds", 100),
    ],
)
def test_invalid_configuration_fails_without_exposing_input(field: str, value: object) -> None:
    with pytest.raises(ValidationError) as error:
        configuration(**{field: value})
    assert "private-password" not in str(error.value)


def test_oidc_settings_derive_a_fixed_callback() -> None:
    settings = configuration(
        oidc_issuer_url="http://localhost:8081/realms/test",
        oidc_client_id="local-client",
    )
    assert settings.oidc_redirect_uri == "http://localhost:8000/api/v1/auth/callback"


@pytest.mark.parametrize(
    "issuer",
    [
        "http://other.example/realm",
        "http://localhost:8081/realm/",
        "http://private-password@localhost/realm",
        "http://localhost:99999/realm",
        "http://localhost:8081/realm?query=1",
    ],
)
def test_invalid_oidc_issuers_are_rejected(issuer: str) -> None:
    with pytest.raises(ValidationError):
        configuration(oidc_issuer_url=issuer, oidc_client_id="local-client")


def test_required_dependencies_have_no_implicit_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_redis_backed_settings_use_fixture_default_and_accept_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = SecretStr("postgresql://tester:synthetic-password@localhost/test")
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert (
        Settings(_env_file=None, database_url=db).require_redis_url() == "redis://localhost:56379/0"
    )
    assert (
        RuntimeWorkerSettings(_env_file=None, runtime_database_url=db).require_redis_url()
        == "redis://localhost:56379/0"
    )
    override = "rediss://other.example.test:6380/2"
    monkeypatch.setenv("REDIS_URL", override)
    assert Settings(_env_file=None, database_url=db).require_redis_url() == override
    assert (
        RuntimeWorkerSettings(_env_file=None, runtime_database_url=db).require_redis_url()
        == override
    )


def test_runtime_worker_uses_separate_principal_and_redacts_credentials() -> None:
    settings = RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=SecretStr("postgresql://worker:private-password@localhost/db"),
        redis_url=SecretStr("redis://:private-password@localhost:6379/0"),
    )
    assert settings.runtime_lease_seconds == 30
    assert "private-password" not in repr(settings)
    assert "private-password" not in settings.model_dump_json()


@pytest.mark.parametrize(
    "field,value",
    [
        ("runtime_lease_seconds", 0),
        ("runtime_heartbeat_seconds", 20),
        ("runtime_poll_seconds", 0),
        ("runtime_shutdown_grace_seconds", 11),
        ("runtime_database_url", SecretStr("https://user:private-password@localhost/db")),
    ],
)
def test_invalid_runtime_worker_settings_fail_safely(field: str, value: Any) -> None:
    values: dict[str, Any] = {
        "runtime_database_url": SecretStr("postgresql://worker:private-password@localhost/db"),
        "redis_url": SecretStr("redis://localhost:6379/0"),
        field: value,
    }
    with pytest.raises(ValidationError) as caught:
        RuntimeWorkerSettings(_env_file=None, **values)
    assert "private-password" not in str(caught.value)


@pytest.mark.parametrize("value", [0, 11])
def test_runtime_workspace_quota_is_bounded(value: int) -> None:
    with pytest.raises(ValidationError):
        configuration(runtime_max_active_runs=value)


def test_legacy_report_setting_does_not_require_private_artifacts() -> None:
    assert not configuration(report_nodes_enabled=True).artifacts_enabled


@pytest.mark.parametrize("value", [0, 104_857_601])
def test_total_run_artifact_budget_is_bounded(value: int) -> None:
    with pytest.raises(ValidationError):
        configuration(run_artifact_max_bytes=value)


def test_report_worker_uses_separate_storage_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OBJECT_STORE_RUNTIME_ACCESS_KEY", "runtime-only")
    monkeypatch.setenv("OBJECT_STORE_RUNTIME_SECRET_KEY", "private-password")
    settings = RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=SecretStr("postgresql://worker:private-password@localhost/db"),
        redis_url=SecretStr("redis://localhost:6379/0"),
        report_nodes_enabled=True,
        object_store_endpoint="http://localhost:9000",
        object_store_bucket="private-bucket",
    )
    assert settings.object_store_access_key is not None
    assert settings.object_store_access_key.get_secret_value() == "runtime-only"
    assert "private-password" not in repr(settings)


def test_nonempty_planning_key_enables_the_provider_and_stays_private() -> None:
    settings = configuration(openai_api_key=SecretStr("private-provider-secret"))
    assert settings.planning_enabled
    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "private-provider-secret"
    assert "private-provider-secret" not in repr(settings)
    assert "private-provider-secret" not in settings.model_dump_json()
