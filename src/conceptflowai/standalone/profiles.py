"""Build separate worker configurations from one private local-user configuration."""

from __future__ import annotations

import errno
import math
import os
import re
import socket
import stat
import tempfile
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import UUID

import psutil
from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.config import (
    ArtifactConfiguration,
    ConnectionWorkerSettings,
    DeliveryWorkerSettings,
    PlanningWorkerSettings,
    RuntimeWorkerSettings,
    Settings,
)
from conceptflowai.connections.configuration import ConnectionConfiguration
from conceptflowai.connectors.broker import implementation_digest
from conceptflowai.db import create_database_engine
from conceptflowai.delivery.configuration import DeliveryConfiguration
from conceptflowai.planning.configuration import ProviderDestination
from conceptflowai.planning.environment import provider_environment
from conceptflowai.planning.provider_presets import (
    AZURE_CONFIG_FIELDS,
    PRESET_KEY_FIELDS,
    configured_provider_presets,
)
from conceptflowai.scheduling.configuration import SchedulingConfiguration
from conceptflowai.standalone.postgres import PostgresDatabase
from conceptflowai.standalone.state import (
    MANAGED_SETTINGS,
    Installation,
    StandaloneError,
    private_directory,
    read_json,
    read_private,
    user_configuration,
    write_private,
)
from conceptflowai.tenancy.repository import TenancyRepository

ROLE_FORMAT = "conceptflowai-native-role-v1"
ROLES = frozenset(
    {
        "api",
        "artifact",
        "runtime",
        "scheduler",
        "planning",
        "delivery",
        "connections",
        "connectors",
        "sandbox",
    }
)


class _ExplicitSources:
    """Worker models accept only settings explicitly supplied by the supervisor."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


class _PlanningSettings(_ExplicitSources, PlanningWorkerSettings):
    pass


class NativeRuntimeSettings(_ExplicitSources, RuntimeWorkerSettings):
    redis_url: SecretStr | None = None


class NativeAPISettings(_ExplicitSources, Settings):
    redis_url: SecretStr | None = None


class _DeliverySettings(_ExplicitSources, DeliveryWorkerSettings):
    pass


class _ConnectionSettings(_ExplicitSources, ConnectionWorkerSettings):
    pass


def web_directory() -> Path:
    bundled = files("conceptflowai").joinpath("_web")
    if bundled.is_dir() and bundled.joinpath("index.html").is_file():
        return Path(str(bundled))
    checkout = Path(__file__).resolve().parents[3]
    candidate = checkout / "apps/web/dist"
    if (checkout / "pyproject.toml").is_file() and (candidate / "index.html").is_file():
        return candidate
    raise StandaloneError("STANDALONE_FRONTEND_MISSING")


def runtime_directory(installation: Installation) -> Path:
    directory = (
        Path(tempfile.gettempdir()).resolve() / f"cfa-run-{os.getuid()}-{installation.id.hex[:16]}"
    )
    if directory.is_symlink():
        raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
    created = not directory.exists()
    private_directory(directory, create=True)
    expected = {
        "format": "conceptflowai-native-runtime-v1",
        "installation_id": str(installation.id),
        "home": str(installation.home),
    }
    marker = directory / "owner.json"
    if created:
        write_private(marker, expected, replace=False)
    elif read_json(marker) != expected:
        raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
    _recover_runtime(installation, directory)
    return directory


def _runtime_worker(installation: Installation, role: str, record: Path) -> None:
    value = read_json(record)
    if (
        set(value) != {"format", "installation_id", "role", "pid", "created", "ready"}
        or value["format"] != "conceptflowai-native-worker-v1"
        or value["installation_id"] != str(installation.id)
        or value["role"] != role
        or type(value["pid"]) is not int
        or not 1 < value["pid"] <= 2_147_483_647
        or type(value["created"]) not in {int, float}
        or not math.isfinite(value["created"])
        or value["created"] <= 0
        or type(value["ready"]) is not bool
    ):
        raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
    try:
        process = psutil.Process(value["pid"])
        if (
            abs(process.create_time() - value["created"]) < 0.001
            and process.status() != psutil.STATUS_ZOMBIE
        ):
            # Never clean the paths of a matching live process, even if a stale
            # record says ready=false. No signalling authority is inferred here.
            raise StandaloneError("STANDALONE_RUNTIME_WORKER_ACTIVE")
    except psutil.NoSuchProcess:
        pass
    except psutil.Error:
        raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID") from None


def _runtime_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _recover_runtime(installation: Installation, directory: Path) -> None:
    """Remove only proven stale capability endpoints from this installation."""
    run = installation.home / "run"
    if run.exists() or run.is_symlink():
        private_directory(run)
    pending: list[tuple[Path, os.stat_result]] = []
    try:
        for role, name in (("connectors", "connectors.sock"), ("sandbox", "python.sock")):
            paths = (directory / name, directory / (name + ".capability"))
            existing = [
                (path, path.lstat()) for path in paths if path.exists() or path.is_symlink()
            ]
            record = run / (role + ".json")
            if record.exists() or record.is_symlink():
                _runtime_worker(installation, role, record)
            elif existing:
                raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
            for path, info in existing:
                is_socket = path.name == name
                if (
                    info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_nlink != 1
                    or not (
                        stat.S_ISSOCK(info.st_mode) if is_socket else stat.S_ISREG(info.st_mode)
                    )
                ):
                    raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
                if is_socket:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                        connection.settimeout(0.25)
                        try:
                            connection.connect(str(path))
                        except OSError as error:
                            if error.errno != errno.ECONNREFUSED:
                                raise StandaloneError(
                                    "STANDALONE_RUNTIME_DIRECTORY_INVALID"
                                ) from None
                        else:
                            raise StandaloneError("STANDALONE_RUNTIME_WORKER_ACTIVE")
                elif re.fullmatch(rb"[0-9a-f]{64}", read_private(path, limit=64)) is None:
                    raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
                pending.append((path, info))
        # Validate the complete plan before any mutation. Recheck identity to
        # refuse a replaced endpoint rather than unlink a newly created socket.
        if any(
            _runtime_identity(path.lstat()) != _runtime_identity(info) for path, info in pending
        ):
            raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
        for path, info in pending:
            if _runtime_identity(path.lstat()) != _runtime_identity(info):
                raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID")
            path.unlink()
    except (OSError, OverflowError):
        raise StandaloneError("STANDALONE_RUNTIME_DIRECTORY_INVALID") from None


def prepare_owner(installation: Installation, database: PostgresDatabase) -> tuple[UUID, UUID]:
    engine = create_database_engine(
        database.role_url("conceptflowai_app", installation.role_passwords["conceptflowai_app"])
    )
    try:
        store = AuthStore(engine)
        token, principal = store.sign_in(
            VerifiedIdentity(
                "urn:conceptflowai:local:" + str(installation.id), "owner", None, False
            ),
            60,
        )
        store.revoke(token)
        workspaces = TenancyRepository(engine).list_workspaces(principal.user_id)
        if len(workspaces) != 1:
            raise StandaloneError("STANDALONE_OWNER_INVALID")
        result = principal.user_id, workspaces[0].id
        write_private(
            installation.home / "owner.json",
            {"user_id": str(result[0]), "workspace_id": str(result[1])},
        )
        return result
    finally:
        engine.dispose()


def _bind_local_owner(policies: Any, owner: tuple[UUID, UUID]) -> None:
    if not isinstance(policies, list) or any(not isinstance(policy, dict) for policy in policies):
        raise StandaloneError("STANDALONE_CONFIGURATION_INVALID")
    for policy in policies:
        for key, identity in (("owner_user_id", owner[0]), ("workspace_id", owner[1])):
            if policy.get(key) == "local":
                policy[key] = str(identity)


def _planning_options(explicit: dict[str, Any]) -> dict[str, Any]:
    inherited = provider_environment(
        Path(".env"), environ=os.environ, include_providers="planning_providers" not in explicit
    )
    if "planning_providers" in explicit:
        # A reviewed list in config.json also governs launches from other directories.
        for field in (*PRESET_KEY_FIELDS, *AZURE_CONFIG_FIELDS):
            inherited.pop(field, None)
    elif "gemini_api_key" in explicit or "google_api_key" in explicit:
        # Both environment names address the same provider.
        inherited.pop("gemini_api_key", None)
        inherited.pop("google_api_key", None)
    return inherited | explicit


def _remove_previous_planning_profile(installation: Installation) -> None:
    path = installation.home / "profiles" / "planning.json"
    if not path.exists():
        return
    previous = read_json(path)
    if (
        previous.get("format") == ROLE_FORMAT
        and previous.get("installation_id") == str(installation.id)
        and previous.get("role") == "planning"
        and previous.get("home") == str(installation.home)
    ):
        path.unlink()


def build_profiles(
    installation: Installation,
    database: PostgresDatabase,
    *,
    port: int,
    parent_pid: int,
    native_python: bool,
    python_digest: str | None,
    owner: tuple[UUID, UUID],
    web_port: int | None = None,
) -> dict[str, Path]:
    if type(port) is not int or not 1024 <= port <= 65535 or parent_pid <= 1:
        raise StandaloneError("STANDALONE_STARTUP_INVALID")
    if native_python and not python_digest:
        raise StandaloneError("STANDALONE_PYTHON_POLICY_INVALID")
    user = user_configuration(installation)
    origin = f"http://localhost:{web_port if web_port is not None else port}"
    run = runtime_directory(installation)
    private_directory(installation.home / "profiles", create=True)
    private_directory(installation.home / "run", create=True)

    def db(role: str) -> str:
        return database.role_url(role, installation.role_passwords[role])

    storage = {
        "local_storage_directory": str(installation.home / "objects"),
        "local_storage_signing_key": installation.storage_key,
        "local_storage_public_origin": origin,
    }
    python = {
        "python_nodes_enabled": native_python,
        "sandbox_image_digest": python_digest,
        "sandbox_policy_version": "python-native-local-v1",
    }
    connector_digest = implementation_digest()
    connectors = {"connectors_enabled": True, "connector_broker_digest": connector_digest}
    api = {
        "app_public_origin": origin,
        "api_public_origin": origin,
        "database_url": db("conceptflowai_app"),
        "web_assets_directory": str(web_directory()) if web_port is None else None,
        "artifacts_enabled": True,
        "schedules_enabled": True,
        "json_triggers_enabled": True,
        "workspace_deletion_requests_enabled": False,
        **storage,
        **python,
        **connectors,
        "sandbox_socket_path": str(run / "python.sock") if native_python else None,
        "connector_socket_path": str(run / "connectors.sock"),
        **user["api"],
    }
    planning = {
        "planning_database_url": db("conceptflowai_planning_worker"),
        **python,
        **connectors,
        **_planning_options(user["planning"]),
    }
    configured_planning = _PlanningSettings(_env_file=None, **planning)
    runtime_key = configured_planning.openai_api_key
    provider_id = api.pop("ai_node_provider", None)
    reported_model = api.pop("ai_node_reported_model", None)
    if provider_id is not None:
        if not isinstance(provider_id, str):
            raise StandaloneError("STANDALONE_AI_NODE_PROVIDER_NOT_CONFIGURED")
        providers = (
            *configured_planning.planning_providers,
            *configured_provider_presets(configured_planning, provider_id=provider_id),
        )
        selected_provider = next((policy for policy in providers if policy.id == provider_id), None)
        if selected_provider is None:
            raise StandaloneError("STANDALONE_AI_NODE_PROVIDER_NOT_CONFIGURED")
        api["ai_node_route"] = selected_provider.model_dump(
            mode="json", include=set(ProviderDestination.model_fields)
        )
        api["ai_node_route"]["reported_model"] = reported_model
        runtime_key = selected_provider.api_key
    elif reported_model is not None:
        raise StandaloneError("STANDALONE_AI_NODE_PROVIDER_NOT_CONFIGURED")
    api.update(
        planning_enabled=configured_planning.planning_enabled,
        planning_external_workspace_denylist=[
            str(identity) for identity in configured_planning.planning_external_workspace_denylist
        ],
        planning_providers=[
            policy.model_dump(mode="json") for policy in configured_planning.provider_policies()
        ],
        **{
            name: getattr(configured_planning, name)
            for name in (
                "planning_external_processing_allowed",
                "planning_policy_version",
                "planning_daily_tokens",
                "planning_daily_cost_microusd",
                "planning_attempt_tokens",
                "planning_attempt_cost_microusd",
                "planning_max_attempts",
                "planning_max_output_tokens",
                "planning_timeout_seconds",
                "planning_retention_days",
            )
        },
    )
    runtime: dict[str, Any] = {
        "runtime_database_url": db("conceptflowai_runtime_worker"),
        **storage,
        **python,
        **connectors,
        "sandbox_socket_path": str(run / "python.sock") if native_python else None,
        "connector_socket_path": str(run / "connectors.sock"),
    }
    scheduler = {
        "scheduler_database_url": db("conceptflowai_scheduler_worker"),
        "schedules_enabled": True,
        "json_triggers_enabled": True,
        **python,
        **connectors,
    }
    artifact = {"artifact_database_url": db("conceptflowai_artifact_worker"), **storage}
    broker = {
        "connectors_enabled": True,
        "connector_database_url": db("conceptflowai_connector_worker"),
        "connector_socket_path": str(run / "connectors.sock"),
        "connector_vault_keys": {"local-v1": installation.vault_key},
        "connector_vault_active_key": "local-v1",
        **user["connectors"],
    }
    _bind_local_owner(broker.get("connector_policies", []), owner)
    delivery = {
        "delivery_database_url": db("conceptflowai_delivery_worker"),
        "app_public_origin": origin,
        "delivery_enabled": False,
        **user["delivery"],
    }
    connections = {
        "connection_database_url": db("conceptflowai_connection_worker"),
        "connections_enabled": False,
        **storage,
        **user["connections"],
    }
    _bind_local_owner(connections.get("connection_providers", []), owner)
    # Validate real credentials before writing any profiles. The API admits jobs
    # using the same policy metadata, with Pydantic's SecretStr masks only; real
    # provider credentials belong exclusively to the corresponding worker.
    configured_delivery = _DeliverySettings(_env_file=None, **delivery)
    configured_connections = _ConnectionSettings(_env_file=None, **connections)
    api.update(
        configured_delivery.model_dump(mode="json", include=set(DeliveryConfiguration.model_fields))
    )
    api.update(
        configured_connections.model_dump(
            mode="json", include=set(ConnectionConfiguration.model_fields)
        )
    )
    validated_api = NativeAPISettings(_env_file=None, **api)
    if validated_api.ai_node_model:
        model_metadata: dict[str, Any] = {"ai_node_model": validated_api.ai_node_model}
        if validated_api.ai_node_route:
            model_metadata["ai_node_route"] = validated_api.ai_node_route.model_dump(mode="json")
        runtime.update(
            **model_metadata,
            ai_node_api_key=runtime_key.get_secret_value() if runtime_key else None,
            planning_external_processing_allowed=validated_api.planning_external_processing_allowed,
            planning_external_workspace_denylist=api["planning_external_workspace_denylist"],
        )
        NativeRuntimeSettings(_env_file=None, **runtime)
        if validated_api.active_ai_node_model(validated_api.planning_external_processing_allowed):
            scheduler.update(model_metadata)
            planning.update(model_metadata)
    shared_fields = {
        name
        for name in ArtifactConfiguration.model_fields
        if name not in MANAGED_SETTINGS and not name.startswith("object_store_")
    }
    # Share only numeric limits. Managed storage credentials/paths retain their
    # original values; a SecretStr dump would replace usable keys with masks.
    if any(
        ArtifactConfiguration.model_fields[name].annotation not in {int, float}
        for name in shared_fields
    ):
        raise StandaloneError("STANDALONE_CONFIGURATION_INVALID")
    shared_limits = {name: getattr(validated_api, name) for name in shared_fields}
    for configuration in (api, artifact, runtime, connections):
        configuration.update(shared_limits)
    for name in ("run_artifact_max_bytes", "step_inline_json_max_bytes"):
        runtime[name] = getattr(validated_api, name)
    for name in (
        "runtime_max_active_runs",
        "run_artifact_max_bytes",
        "run_active_timeout_seconds",
        "step_inline_json_max_bytes",
    ):
        scheduler[name] = getattr(validated_api, name)
    for name in SchedulingConfiguration.model_fields.keys() - MANAGED_SETTINGS:
        scheduler[name] = getattr(validated_api, name)
    selected: dict[str, dict[str, Any]] = {
        "api": api,
        "artifact": artifact,
        "runtime": runtime,
        "scheduler": scheduler,
        "connectors": broker,
    }
    if native_python:
        selected["sandbox"] = {
            "state_directory": str(installation.home / "native-runner"),
            "socket_path": str(run / "python.sock"),
            "package_paths": [],
        }
    if configured_planning.planning_enabled:
        selected["planning"] = planning
    else:
        _remove_previous_planning_profile(installation)
    if configured_delivery.delivery_enabled:
        selected["delivery"] = delivery
    if configured_connections.connections_enabled:
        selected["connections"] = connections
    result = {}
    for role, settings in selected.items():
        value = {
            "format": ROLE_FORMAT,
            "role": role,
            "installation_id": str(installation.id),
            "parent_pid": parent_pid,
            "home": str(installation.home),
            "settings": settings,
        }
        if role == "api":
            value["local_auth"] = {"password_hash": installation.password_hash}
            if web_port is not None:
                value["listen_port"] = port
        path = installation.home / "profiles" / f"{role}.json"
        write_private(path, value)
        result[role] = path
    return result
