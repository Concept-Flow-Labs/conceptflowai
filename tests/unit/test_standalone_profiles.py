"""Curated role credentials, source pins and private local configuration projection."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from conceptflowai.config import (
    ArtifactConfiguration,
    ArtifactWorkerSettings,
    ConnectionWorkerSettings,
    DeliveryWorkerSettings,
    PlanningWorkerSettings,
    SchedulerWorkerSettings,
)
from conceptflowai.connectors.broker import BrokerSettings, implementation_digest
from conceptflowai.standalone import profiles
from conceptflowai.standalone.postgres import PostgresDatabase
from conceptflowai.standalone.state import (
    MANAGED_SETTINGS,
    Installation,
    StandaloneError,
    initialize,
    read_json,
    write_private,
)


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Installation]:
    home = tmp_path.resolve() / "installation"
    result, _ = initialize(home)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>")
    monkeypatch.setattr(profiles, "web_directory", lambda: web)
    # Test configuration provenance independently of a developer's shell.
    monkeypatch.setattr(os, "environ", {"PATH": os.defpath})
    monkeypatch.chdir(tmp_path)
    yield result
    run = profiles.runtime_directory(result)
    for path in run.iterdir():
        assert path.name == "owner.json"
        path.unlink()
    run.rmdir()


def build(installation: Installation, **changes: Any) -> dict[str, dict[str, Any]]:
    database = PostgresDatabase(
        "postgresql://fixture-owner:fixture-secret@db.example.test/fixture?sslmode=verify-full"
    )
    options: dict[str, Any] = {
        "port": 8010,
        "parent_pid": os.getpid(),
        "native_python": False,
        "python_digest": None,
        "owner": (uuid4(), uuid4()),
    }
    options.update(changes)
    paths = profiles.build_profiles(installation, database, **options)
    return {role: read_json(path) for role, path in paths.items()}


def configure(installation: Installation, **services: dict[str, Any]) -> None:
    write_private(
        installation.home / "config.json",
        {"format": "conceptflowai-native-config-v1", **services},
    )


def smtp() -> dict[str, Any]:
    return {
        "id": "smtp",
        "label": "Approved mail",
        "profile": "smtp",
        "sender": "sender@example.com",
        "sender_verified": True,
        "account_identity": "local-test",
        "smtp_host": "smtp.example.com",
        "smtp_allowed_servers": [["smtp.example.com", 587]],
        "smtp_auth": "plain",
        "smtp_username": "sender@example.com",
        "smtp_credential": "smtp-private-sentinel",
    }


def ses() -> dict[str, Any]:
    return {
        "id": "ses",
        "label": "AWS mail",
        "profile": "ses_v2",
        "sender": "sender@example.com",
        "sender_verified": True,
        "account_identity": "local-test",
        "endpoint": "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails",
        "allowed_origins": ["https://email.us-east-1.amazonaws.com"],
        "aws_region": "us-east-1",
        "aws_access_key": "aws-access-private-sentinel",
        "aws_secret_key": "aws-secret-private-sentinel",
        "aws_session_token": "aws-session-private-sentinel",
    }


def imap(owner: tuple[UUID, UUID]) -> dict[str, Any]:
    return {
        "id": "imap",
        "label": "Approved inbox",
        "workspace_id": str(owner[1]),
        "owner_user_id": str(owner[0]),
        "credential_version": 7,
        "source": {
            "host": "imap.example.com",
            "folder": "INBOX",
            "account_identity": "owner@example.com",
            "username": "owner@example.com",
            "credential": "imap-private-sentinel",
            "auth": "plain",
            "allowed_servers": [["imap.example.com", 993]],
        },
    }


def test_split_profile_uses_the_web_origin_for_identity_and_local_storage(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing_web() -> Path:
        raise AssertionError("Vite supplies the frontend")

    monkeypatch.setattr(profiles, "web_directory", missing_web)
    documents = build(installation, web_port=8090)
    api = documents["api"]
    assert api["listen_port"] == 8010
    settings = api["settings"]
    for field in ("app_public_origin", "api_public_origin", "local_storage_public_origin"):
        assert settings[field] == "http://localhost:8090"
    assert settings["web_assets_directory"] is None
    for role in ("artifact", "runtime"):
        assert (
            documents[role]["settings"]["local_storage_public_origin"]
            == settings["local_storage_public_origin"]
        )
    assert all("listen_port" not in profile for role, profile in documents.items() if role != "api")


def test_default_role_profiles_use_only_their_own_database_credential(
    installation: Installation,
) -> None:
    documents = build(installation)
    assert set(documents) == {"api", "artifact", "runtime", "scheduler", "connectors"}
    assigned = {
        "api": ("database_url", "conceptflowai_app"),
        "artifact": ("artifact_database_url", "conceptflowai_artifact_worker"),
        "runtime": ("runtime_database_url", "conceptflowai_runtime_worker"),
        "scheduler": ("scheduler_database_url", "conceptflowai_scheduler_worker"),
        "connectors": ("connector_database_url", "conceptflowai_connector_worker"),
    }
    for role, document in documents.items():
        assert document["format"] == profiles.ROLE_FORMAT
        assert document["role"] == role and document["parent_pid"] == os.getpid()
        assert document["installation_id"] == str(installation.id)
        assert document["home"] == str(installation.home)
        field, database_role = assigned[role]
        url = make_url(document["settings"][field])
        assert url.username == database_role
        assert url.password == installation.role_passwords[database_role]
        encoded = json.dumps(document)
        assert "fixture-secret" not in encoded
        assert url.host == "db.example.test" and url.database == "fixture"
        assert url.query["sslmode"] == "verify-full"
        assert read_json(installation.home / "login.json")["password"] not in encoded
        assert all(
            password not in encoded
            for other, password in installation.role_passwords.items()
            if other != database_role
        )
        assert (installation.home / "profiles" / (role + ".json")).stat().st_mode & 0o077 == 0
    assert documents["api"]["local_auth"] == {"password_hash": installation.password_hash}
    assert all(
        "local_auth" not in document for role, document in documents.items() if role != "api"
    )
    assert installation.vault_key not in json.dumps(documents["api"])
    scheduler = documents["scheduler"]["settings"]
    assert not any("storage" in key or "secret" in key or "socket" in key for key in scheduler)


def test_default_profiles_validate_with_the_existing_role_setting_models(
    installation: Installation,
) -> None:
    documents = build(installation)
    models = {
        "api": profiles.NativeAPISettings,
        "artifact": ArtifactWorkerSettings,
        "runtime": profiles.NativeRuntimeSettings,
        "scheduler": SchedulerWorkerSettings,
        "connectors": BrokerSettings,
    }
    for role, model in models.items():
        model(_env_file=None, **documents[role]["settings"])


def test_native_profiles_have_no_redis_url_and_ignore_the_fixture_environment(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://fixture.example.test:6380/2")
    documents = build(installation)
    for role, model in (
        ("api", profiles.NativeAPISettings),
        ("runtime", profiles.NativeRuntimeSettings),
    ):
        settings = documents[role]["settings"]
        assert "redis_url" not in settings
        assert model(_env_file=None, **settings).redis_url is None


def test_shared_artifact_limits_are_identical_for_api_scanner_runtime_and_imap(
    installation: Installation,
) -> None:
    owner = uuid4(), uuid4()
    limits = {
        "table_max_rows": 7,
        "artifact_max_columns": 3,
        "upload_max_bytes": 12345,
        "artifact_max_field_characters": 123,
        "artifact_preview_rows": 2,
        "artifact_retention_days": 12,
        "artifact_poll_seconds": 0.3,
    }
    configure(
        installation,
        api=limits | {"auth_session_ttl_seconds": 120},
        connections={"connections_enabled": True, "connection_providers": [imap(owner)]},
    )
    documents = build(installation, owner=owner)
    models = {
        "api": profiles.NativeAPISettings,
        "artifact": ArtifactWorkerSettings,
        "runtime": profiles.NativeRuntimeSettings,
        "connections": ConnectionWorkerSettings,
    }
    expected_names = {
        name
        for name in ArtifactConfiguration.model_fields
        if name not in MANAGED_SETTINGS and not name.startswith("object_store_")
    }
    for role, model in models.items():
        settings = documents[role]["settings"]
        validated = model(_env_file=None, **settings)
        assert {name: getattr(validated, name) for name in limits} == limits
        assert expected_names <= settings.keys()
        assert settings["local_storage_signing_key"] == installation.storage_key
        if role != "api":
            assert "auth_session_ttl_seconds" not in settings
            assert "database_url" not in settings
            assert "planning_providers" not in settings
    assert "imap-private-sentinel" not in json.dumps(documents["api"])
    assert "imap-private-sentinel" in json.dumps(documents["connections"])


def test_run_limits_match_manual_admission_scheduler_and_runtime(
    installation: Installation,
) -> None:
    limits = {
        "runtime_max_active_runs": 2,
        "run_artifact_max_bytes": 10000,
        "run_active_timeout_seconds": 60,
        "step_inline_json_max_bytes": 4096,
        "scheduler_misfire_grace_seconds": 0,
        "scheduler_max_bindings_per_workspace": 3,
        "input_collection_max_items": 7,
    }
    configure(installation, api=limits)
    documents = build(installation)
    for role, model in (
        ("api", profiles.NativeAPISettings),
        ("scheduler", SchedulerWorkerSettings),
    ):
        configured = model(_env_file=None, **documents[role]["settings"])
        assert {name: getattr(configured, name) for name in limits} == limits
    runtime = profiles.NativeRuntimeSettings(_env_file=None, **documents["runtime"]["settings"])
    assert runtime.run_artifact_max_bytes == limits["run_artifact_max_bytes"]
    assert runtime.step_inline_json_max_bytes == limits["step_inline_json_max_bytes"]


@pytest.mark.parametrize(
    "api",
    [
        {"table_max_rows": 0},
        {"artifact_max_columns": 201},
        {"artifact_retention_days": 31},
        {"unknown_setting": "private-config-sentinel"},
    ],
)
def test_invalid_composed_api_configuration_fails_before_writing_any_profiles(
    installation: Installation, api: dict[str, Any]
) -> None:
    configure(installation, api=api)
    with pytest.raises(ValidationError) as error:
        build(installation)
    assert "private-config-sentinel" not in str(error.value)
    assert not list((installation.home / "profiles").glob("*.json"))


@pytest.mark.parametrize(
    "service,key,role",
    [
        ("delivery", "delivery_enabled", "delivery"),
        ("connections", "connections_enabled", "connections"),
    ],
)
def test_false_string_optional_flags_do_not_launch_disabled_workers(
    installation: Installation, service: str, key: str, role: str
) -> None:
    configure(installation, **{service: {key: "false"}})
    documents = build(installation)
    assert role not in documents
    assert documents["api"]["settings"][key] is False


def test_profiles_discover_only_planning_settings_and_isolate_provider_credentials(
    installation: Installation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "OPENAI_API_KEY=dotenv-openai-secret\n"
        "ANTHROPIC_API_KEY=dotenv-anthropic-secret\n"
        "DATABASE_URL=private-url-ignored\nDELIVERY_ENABLED=true\n"
        "PLANNING_DAILY_TOKENS=499999\n"
    )
    dotenv.chmod(0o600)
    monkeypatch.setenv("OPENAI_API_KEY", "environment-openai-secret")
    documents = build(installation)
    api = documents["api"]["settings"]
    worker = documents.pop("planning")["settings"]
    assert api["planning_enabled"]
    assert {policy["id"] for policy in api["planning_providers"]} == {"openai", "anthropic"}
    validated_worker = PlanningWorkerSettings(_env_file=None, **worker)
    assert api["planning_daily_tokens"] == validated_worker.planning_daily_tokens == 499999
    assert worker["openai_api_key"] == "environment-openai-secret"
    assert worker["anthropic_api_key"] == "dotenv-anthropic-secret"
    assert "dotenv-openai-secret" not in json.dumps(worker)
    assert "delivery" not in documents
    public = json.dumps(documents)
    assert "openai-secret" not in public and "anthropic-secret" not in public
    assert "private-url-ignored" not in public


def test_dotenv_custom_models_reach_api_and_private_worker(
    installation: Installation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = [{"id": name, "label": name} for name in ("model-a", "model-b")]
    policies = [
        {
            "id": "openai",
            "label": "OpenAI",
            "profile": "openai_responses",
            "endpoint": "https://api.openai.com/v1/responses",
            "allowed_origins": ["https://api.openai.com"],
            "models": models,
            "api_key": "custom-worker-key",
        }
    ]
    (tmp_path / ".env").write_text(
        "PLANNING_ENABLED=true\nPLANNING_PROVIDERS='" + json.dumps(policies) + "'\n"
    )
    documents = build(installation)
    worker = documents.pop("planning")["settings"]
    assert worker["planning_providers"] == policies
    (provider,) = documents["api"]["settings"]["planning_providers"]
    assert [model["id"] for model in provider["models"]] == ["model-a", "model-b"]
    assert "custom-worker-key" not in json.dumps(documents)

    monkeypatch.setenv("PLANNING_PROVIDERS", "[]")
    assert build(installation)["api"]["settings"]["planning_providers"] == []


@pytest.mark.parametrize("value", ["not-json-secret", '{"api_key":"invalid-secret"}'])
def test_invalid_dotenv_provider_list_is_rejected_without_showing_values(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("PLANNING_PROVIDERS", value)
    with pytest.raises(ValueError, match="^PLANNING_PROVIDERS must be a JSON array$"):
        build(installation)
    configure(installation, planning={"planning_providers": []})
    assert build(installation)["api"]["settings"]["planning_providers"] == []


def test_private_planning_settings_override_discovered_keys_and_limits(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "environment-gemini-secret")
    monkeypatch.setenv("PLANNING_DAILY_TOKENS", "499999")
    configure(
        installation,
        planning={"gemini_api_key": "json-gemini-secret", "planning_daily_tokens": 40000},
    )
    documents = build(installation)
    worker = documents.pop("planning")["settings"]
    assert worker["gemini_api_key"] == "json-gemini-secret"
    assert (
        worker["planning_daily_tokens"]
        == documents["api"]["settings"]["planning_daily_tokens"]
        == 40000
    )
    assert "environment-gemini-secret" not in json.dumps(worker)
    assert "gemini-secret" not in json.dumps(documents)


def test_explicit_native_provider_allowlist_and_disable_override_environment(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "environment-openai-secret")
    monkeypatch.setenv("PLANNING_ENABLED", "true")
    configure(installation, planning={"planning_providers": []})
    documents = build(installation)
    assert documents["api"]["settings"]["planning_providers"] == []
    assert "environment-openai-secret" not in json.dumps(documents)
    configure(installation, planning={"planning_enabled": False})
    documents = build(installation)
    assert "planning" not in documents
    assert not documents["api"]["settings"]["planning_enabled"]
    assert not (installation.home / "profiles/planning.json").exists()


def test_removing_dotenv_credentials_revokes_discovery_and_removes_generated_worker_profile(
    installation: Installation, tmp_path: Path
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("OPENAI_API_KEY=temporary-openai-secret\n")
    dotenv.chmod(0o600)
    assert "planning" in build(installation)
    dotenv.unlink()
    documents = build(installation)
    assert not documents["api"]["settings"]["planning_enabled"]
    assert "planning" not in documents
    assert not (installation.home / "profiles/planning.json").exists()
    assert "temporary-openai-secret" not in json.dumps(read_json(installation.home / "config.json"))


def test_discovery_preserves_explicit_privacy_controls(installation: Installation) -> None:
    dotenv = Path(".env")
    dotenv.write_text(
        "OPENAI_API_KEY=temporary-openai-secret\nPLANNING_EXTERNAL_PROCESSING_ALLOWED=false\n"
    )
    dotenv.chmod(0o600)
    api = build(installation)["api"]["settings"]
    assert not api["planning_external_processing_allowed"]
    assert api["planning_providers"] == []
    dotenv.write_text("OPENAI_API_KEY=temporary-openai-secret\nPLANNING_ENABLED=false\n")
    assert "planning" not in build(installation)


def test_disabled_planning_preserves_a_file_from_another_installation(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "temporary-openai-secret")
    previous = build(installation)["planning"] | {"installation_id": str(uuid4())}
    path = installation.home / "profiles/planning.json"
    write_private(path, previous)
    monkeypatch.delenv("OPENAI_API_KEY")
    assert "planning" not in build(installation)
    assert read_json(path) == previous


@pytest.mark.parametrize("port", [False, 0, 1023, 65536, "8010"])
def test_invalid_ports_do_not_write_worker_profiles(installation: Installation, port: Any) -> None:
    with pytest.raises(StandaloneError, match="STARTUP_INVALID"):
        build(installation, port=port)
    assert not (installation.home / "profiles").exists()


def test_native_python_policy_and_connector_source_pins_match_all_admitting_roles(
    installation: Installation,
) -> None:
    digest = "sha256:" + "b" * 64
    documents = build(installation, native_python=True, python_digest=digest)
    assert "sandbox" in documents
    for role in ("api", "runtime", "scheduler"):
        settings = documents[role]["settings"]
        assert settings["python_nodes_enabled"] is True
        assert settings["sandbox_policy_version"] == "python-native-local-v1"
        assert settings["sandbox_image_digest"] == digest
        assert settings["connector_broker_digest"] == implementation_digest()
    api = documents["api"]["settings"]
    runtime = documents["runtime"]["settings"]
    sandbox = documents["sandbox"]["settings"]
    assert api["sandbox_socket_path"] == runtime["sandbox_socket_path"] == sandbox["socket_path"]
    assert api["connector_socket_path"] == runtime["connector_socket_path"]
    assert sandbox["package_paths"] == []
    assert "database_url" not in sandbox and installation.vault_key not in json.dumps(sandbox)


def test_native_python_requires_a_reviewed_pin_before_profile_creation(
    installation: Installation,
) -> None:
    with pytest.raises(StandaloneError, match="PYTHON_POLICY_INVALID"):
        build(installation, native_python=True)
    assert not (installation.home / "profiles").exists()


def test_key_only_planning_configuration_is_projected_without_provider_credentials(
    installation: Installation,
) -> None:
    denied_workspace = uuid4()
    configure(
        installation,
        planning={
            "planning_enabled": True,
            "openai_api_key": "planning-private-sentinel",
            "planning_external_workspace_denylist": [str(denied_workspace)],
        },
    )
    documents = build(installation)
    assert documents["api"]["settings"]["planning_external_workspace_denylist"] == [
        str(denied_workspace)
    ]
    api = profiles.NativeAPISettings(_env_file=None, **documents["api"]["settings"])
    worker = PlanningWorkerSettings(_env_file=None, **documents["planning"]["settings"])
    assert api.planning_enabled and worker.planning_enabled
    assert len(api.provider_policies()) == len(worker.provider_policies()) == 1
    assert api.provider_policies()[0].id == worker.provider_policies()[0].id == "openai"
    assert api.provider_policies()[0].models == worker.provider_policies()[0].models
    assert "planning-private-sentinel" not in json.dumps(documents["api"])
    assert "planning-private-sentinel" in json.dumps(documents["planning"])


def test_delivery_credentials_stay_only_in_the_validated_delivery_profile(
    installation: Installation,
) -> None:
    configure(
        installation,
        delivery={"delivery_enabled": True, "delivery_providers": [smtp(), ses()]},
    )
    documents = build(installation)
    api = profiles.NativeAPISettings(_env_file=None, **documents["api"]["settings"])
    worker = DeliveryWorkerSettings(_env_file=None, **documents["delivery"]["settings"])
    assert len(api.delivery_policies()) == len(worker.delivery_policies()) == 2
    assert [policy.sender_identity_hash for policy in api.delivery_policies()] == [
        policy.sender_identity_hash for policy in worker.delivery_policies()
    ]
    for secret in (
        "smtp-private-sentinel",
        "aws-access-private-sentinel",
        "aws-secret-private-sentinel",
        "aws-session-private-sentinel",
    ):
        assert secret not in json.dumps(documents["api"])
        assert secret in json.dumps(documents["delivery"])
    public_credential = api.delivery_policies()[0].smtp_credential
    private_credential = worker.delivery_policies()[0].smtp_credential
    assert public_credential is not None and private_credential is not None
    assert public_credential.get_secret_value() != "smtp-private-sentinel"
    assert private_credential.get_secret_value() == "smtp-private-sentinel"
    assert worker.app_public_origin == "http://localhost:8010"


def test_imap_version_and_binding_match_without_disclosing_its_credential(
    installation: Installation,
) -> None:
    owner = uuid4(), uuid4()
    configure(
        installation,
        connections={"connections_enabled": True, "connection_providers": [imap(owner)]},
    )
    documents = build(installation, owner=owner)
    api = profiles.NativeAPISettings(_env_file=None, **documents["api"]["settings"])
    worker = ConnectionWorkerSettings(_env_file=None, **documents["connections"]["settings"])
    public_policy = api.connection_providers[0]
    private_policy = worker.connection_providers[0]
    assert public_policy.credential_version == private_policy.credential_version == 7
    assert public_policy.binding_hash() == private_policy.binding_hash()
    assert "imap-private-sentinel" not in json.dumps(documents["api"])
    assert "imap-private-sentinel" in json.dumps(documents["connections"])


@pytest.mark.parametrize("service", ["smtp", "ses", "imap"])
def test_invalid_private_provider_policy_fails_before_any_profile_is_written(
    installation: Installation, service: str
) -> None:
    if service == "imap":
        policy = imap((uuid4(), uuid4()))
        policy["source"]["allowed_servers"] = []
        configure(
            installation,
            connections={"connections_enabled": True, "connection_providers": [policy]},
        )
    else:
        policy = smtp() if service == "smtp" else ses()
        if service == "smtp":
            policy["smtp_credential"] = None
        else:
            policy["aws_secret_key"] = None
        configure(installation, delivery={"delivery_enabled": True, "delivery_providers": [policy]})
    with pytest.raises((ValidationError, StandaloneError)):
        build(installation)
    assert not list((installation.home / "profiles").glob("*.json"))


def test_connector_local_owner_is_resolved_only_in_private_broker_profile(
    installation: Installation,
) -> None:
    owner = uuid4(), uuid4()
    configure(
        installation,
        connectors={
            "connector_secrets": {"LOCAL_TOKEN": "connector-private-sentinel"},
            "connector_policies": [
                {
                    "id": "http",
                    "label": "Approved API",
                    "provider": "http",
                    "workspace_id": "local",
                    "owner_user_id": "local",
                    "base_url": "https://api.example.com",
                    "allowed_origins": ["https://api.example.com"],
                    "allowed_operations": ["http.request"],
                    "credential_ref": "LOCAL_TOKEN",
                    "credential_version": 3,
                }
            ],
        },
    )
    before = (installation.home / "config.json").read_bytes()
    documents = build(installation, owner=owner)
    broker = BrokerSettings(_env_file=None, **documents["connectors"]["settings"])
    assert broker.connector_policies[0].owner_user_id == owner[0]
    assert broker.connector_policies[0].workspace_id == owner[1]
    assert broker.connector_policies[0].credential_version == 3
    assert (
        broker.connector_secrets["LOCAL_TOKEN"].get_secret_value() == "connector-private-sentinel"
    )
    assert (installation.home / "config.json").read_bytes() == before
    for role, document in documents.items():
        if role != "connectors":
            assert "connector-private-sentinel" not in json.dumps(document)
            assert installation.vault_key not in json.dumps(document)


def test_runtime_namespace_is_short_private_and_bound_to_full_installation(
    installation: Installation,
) -> None:
    directory = profiles.runtime_directory(installation)
    assert directory == profiles.runtime_directory(installation)
    assert directory.stat().st_mode & 0o077 == 0
    assert len(os.fsencode(directory / "connectors.sock")) < 103
    marker = read_json(directory / "owner.json")
    assert marker["installation_id"] == str(installation.id)
    assert marker["home"] == str(installation.home)
    write_private(directory / "owner.json", marker | {"home": "/different/installation"})
    with pytest.raises(StandaloneError, match="RUNTIME_DIRECTORY_INVALID"):
        profiles.runtime_directory(installation)
    assert read_json(directory / "owner.json")["home"] == "/different/installation"
    write_private(directory / "owner.json", marker)


@pytest.mark.parametrize("kind", ["unmarked", "symlink", "hardlink", "shared"])
def test_runtime_directory_never_adopts_foreign_namespace_state(
    installation: Installation, tmp_path: Path, kind: str
) -> None:
    other = replace(installation, id=uuid4())
    directory = Path(tempfile.gettempdir()).resolve() / f"cfa-run-{os.getuid()}-{other.id.hex[:16]}"
    target = tmp_path / "foreign"
    target.mkdir(mode=0o700)
    original = target / "preserve.json"
    write_private(original, {"preserve": True})
    original_bytes = original.read_bytes()
    if kind == "symlink":
        directory.symlink_to(target, target_is_directory=True)
    else:
        directory.mkdir(mode=0o700)
        if kind == "hardlink":
            (directory / "owner.json").hardlink_to(original)
        elif kind == "shared":
            directory.chmod(0o755)
    try:
        with pytest.raises(StandaloneError):
            profiles.runtime_directory(other)
        assert original.read_bytes() == original_bytes
        assert not list(target.glob("*.tmp"))
    finally:
        if directory.is_symlink():
            directory.unlink()
        else:
            (directory / "owner.json").unlink(missing_ok=True)
            directory.rmdir()


def test_web_bundle_uses_packaged_resources_and_reports_missing_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "package"
    web = package / "_web"
    web.mkdir(parents=True)
    (web / "index.html").write_text("<html></html>")
    monkeypatch.setattr(profiles, "files", lambda name: package)
    assert profiles.web_directory() == web
    (web / "index.html").unlink()
    fake_module = tmp_path / "checkout/src/conceptflowai/standalone/profiles.py"
    fake_module.parent.mkdir(parents=True)
    fake_module.write_text("")
    monkeypatch.setattr(profiles, "__file__", str(fake_module))
    with pytest.raises(StandaloneError, match="FRONTEND_MISSING"):
        profiles.web_directory()


def test_ai_node_model_and_credentials_are_projected_to_worker_roles(
    installation: Installation,
) -> None:
    model = "gpt-test-2026-01-15"
    key = "synthetic-runtime-key"
    workspace = str(uuid4())
    configure(
        installation,
        api={"ai_node_model": model},
        planning={"openai_api_key": key, "planning_external_workspace_denylist": [workspace]},
    )
    roles = build(installation)
    assert all(
        roles[role]["settings"]["ai_node_model"] == model
        for role in ("api", "runtime", "scheduler")
    )
    assert roles["runtime"]["settings"]["ai_node_api_key"] == key
    assert roles["runtime"]["settings"]["planning_external_workspace_denylist"] == [workspace]
    assert key not in json.dumps(roles["api"])
    assert key not in json.dumps(roles["scheduler"])


def test_ai_node_uses_selected_provider_even_when_planning_is_disabled(
    installation: Installation, tmp_path: Path
) -> None:
    key = "synthetic-gemini-runtime-key"
    (tmp_path / ".env").write_text(f"GEMINI_API_KEY={key}\nAZURE_OPENAI_API_KEY=unused-key\n")
    configure(
        installation,
        api={"ai_node_provider": "gemini", "ai_node_model": "gemini-3.8-flash"},
        planning={"planning_enabled": False},
    )
    roles = build(installation)
    assert "planning" not in roles
    settings = {role: roles[role]["settings"] for role in ("api", "runtime", "scheduler")}
    route = settings["runtime"]["ai_node_route"]
    assert route["id"] == "gemini"
    assert route["profile"] == "gemini_interactions"
    assert route["endpoint"] == "https://generativelanguage.googleapis.com/v1/interactions"
    assert settings["api"]["ai_node_route"] == settings["scheduler"]["ai_node_route"] == route
    assert settings["runtime"]["ai_node_api_key"] == key
    for role in roles.keys() - {"runtime"}:
        assert key not in json.dumps(roles[role])
    assert "unused-key" not in json.dumps(roles)


def test_unknown_ai_node_provider_does_not_fall_back_to_openai(installation: Installation) -> None:
    configure(
        installation,
        api={"ai_node_provider": "anthropic", "ai_node_model": "requested-model"},
        planning={"openai_api_key": "synthetic-openai-key"},
    )
    with pytest.raises(StandaloneError, match="STANDALONE_AI_NODE_PROVIDER_NOT_CONFIGURED"):
        build(installation)


def test_local_runtime_route_is_projected_with_external_processing_disabled(
    installation: Installation,
) -> None:
    configure(
        installation,
        api={"ai_node_provider": "ollama", "ai_node_model": "local-model:tag"},
        planning={
            "planning_enabled": True,
            "planning_external_processing_allowed": False,
            "planning_providers": [
                {
                    "id": "ollama",
                    "label": "Ollama",
                    "profile": "ollama_chat",
                    "endpoint": "http://localhost:11434/api/chat",
                    "allowed_origins": ["http://localhost:11434"],
                    "allow_local_http": True,
                    "models": [{"id": "local-model:tag", "label": "Local model"}],
                }
            ],
        },
    )
    roles = build(installation)
    route = roles["api"]["settings"]["ai_node_route"]
    for role in ("planning", "runtime", "scheduler"):
        assert roles[role]["settings"]["ai_node_route"] == route
        assert roles[role]["settings"]["ai_node_model"] == "local-model:tag"
    assert roles["runtime"]["settings"]["ai_node_api_key"] is None
