"""Configuration and immutable execution-policy boundaries for native installation."""

import asyncio
import base64
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from conceptflowai.api.health import InfrastructureProbe, check_readiness
from conceptflowai.config import (
    PlanningWorkerSettings,
    RuntimeWorkerSettings,
    SchedulerWorkerSettings,
    Settings,
)
from conceptflowai.nodes import registry
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.standalone.health import NativeInfrastructureProbe
from conceptflowai.workflows.documents import publication_snapshot
from tests.unit.test_python_function_workflow import definition

IMAGE = "sha256:" + "1" * 64
KEY = base64.b64encode(bytes(range(32))).decode()
DOCKER_POLICY = "python-function-v1"
NATIVE_POLICY = "python-native-local-v1"
type PythonSettings = (
    Settings | RuntimeWorkerSettings | SchedulerWorkerSettings | PlanningWorkerSettings
)
PYTHON_SETTINGS = (Settings, RuntimeWorkerSettings, SchedulerWorkerSettings, PlanningWorkerSettings)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(os, "environ", {"PATH": os.defpath})
    yield


def configuration(model: type[PythonSettings] = Settings, **changes: Any) -> PythonSettings:
    database_field = {
        Settings: "database_url",
        RuntimeWorkerSettings: "runtime_database_url",
        SchedulerWorkerSettings: "scheduler_database_url",
        PlanningWorkerSettings: "planning_database_url",
    }[model]
    values: dict[str, Any] = {
        database_field: "postgresql://fixture:synthetic-password@localhost/fixture",
    }
    if model in {Settings, RuntimeWorkerSettings}:
        values["redis_url"] = "redis://localhost/0"
    return model(_env_file=None, **(values | changes))


def storage_configuration(directory: Path, **changes: Any) -> Settings:
    result = configuration(
        artifacts_enabled=True,
        local_storage_directory=directory,
        local_storage_signing_key=KEY,
        **changes,
    )
    assert isinstance(result, Settings)
    return result


@pytest.mark.parametrize(
    "origin",
    ["http://localhost:8765", "http://127.0.0.1:8765/", "https://[::1]:8765"],
)
def test_private_native_storage_accepts_exact_loopback_origin_and_redacts_key(
    tmp_path: Path, origin: str
) -> None:
    settings = storage_configuration(tmp_path, local_storage_public_origin=origin)
    assert settings.local_storage_directory == tmp_path
    assert settings.local_storage_public_origin == origin
    assert KEY not in repr(settings) + settings.model_dump_json()
    settings.require_object_store()


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com",
        "http://localhost.evil.example",
        "http://127.0.0.2:8765",
        "http://localhost:bad",
        "http://localhost:70000",
        "http://synthetic-secret@localhost:8765",
        "http://localhost:8765/uploads",
        "http://localhost:8765/?token=synthetic-secret",
        "http://localhost:8765/#fragment",
        "file://localhost/",
    ],
)
def test_native_storage_rejects_nonorigin_or_nonloopback_urls(tmp_path: Path, origin: str) -> None:
    with pytest.raises(ValidationError) as failure:
        storage_configuration(tmp_path, local_storage_public_origin=origin)
    assert "synthetic-secret" not in str(failure.value)


@pytest.mark.parametrize("key", [None, "", "not-base64", base64.b64encode(b"short").decode()])
def test_native_storage_requires_a_valid_32byte_signing_key(tmp_path: Path, key: Any) -> None:
    with pytest.raises(ValidationError):
        configuration(
            artifacts_enabled=True,
            local_storage_directory=tmp_path,
            local_storage_signing_key=key,
        )


@pytest.mark.parametrize(
    "mixed",
    [
        {"object_store_endpoint": "http://localhost:9000"},
        {"object_store_bucket": "fixture-bucket"},
        {"object_store_access_key": "synthetic-secret"},
        {"object_store_secret_key": "synthetic-secret"},
    ],
)
def test_native_and_s3_storage_cannot_be_combined(tmp_path: Path, mixed: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as failure:
        storage_configuration(tmp_path, **mixed)
    assert "synthetic-secret" not in str(failure.value)


def test_signing_key_without_native_directory_does_not_silently_select_s3() -> None:
    with pytest.raises(ValidationError, match="private directory"):
        configuration(artifacts_enabled=True, local_storage_signing_key=KEY)


def test_existing_server_storage_profile_remains_supported() -> None:
    settings = configuration(
        artifacts_enabled=True,
        object_store_endpoint="http://localhost:9000",
        object_store_bucket="fixture-bucket",
        object_store_access_key="synthetic-access-key",
        object_store_secret_key="synthetic-secret-key",
    )
    assert isinstance(settings, Settings)
    assert settings.local_storage_directory is None
    settings.require_object_store()


@pytest.mark.parametrize("model", PYTHON_SETTINGS)
def test_all_admitting_settings_preserve_docker_default_and_accept_explicit_native_policy(
    model: type[PythonSettings],
) -> None:
    assert configuration(model).sandbox_policy_version == DOCKER_POLICY
    settings = configuration(
        model,
        sandbox_policy_version=NATIVE_POLICY,
        sandbox_image_digest=IMAGE,
        python_nodes_enabled=True,
        **(
            {"sandbox_socket_path": "/fixture/sandbox.sock"}
            if model in {Settings, RuntimeWorkerSettings}
            else {}
        ),
    )
    assert settings.sandbox_policy_version == NATIVE_POLICY
    assert settings.sandbox_image_digest == IMAGE


@pytest.mark.parametrize("model", PYTHON_SETTINGS)
def test_unknown_policy_is_rejected_by_every_admitting_role(model: type[PythonSettings]) -> None:
    with pytest.raises(ValidationError):
        configuration(model, sandbox_policy_version="unrestricted-python")


@pytest.mark.parametrize("model", [Settings, RuntimeWorkerSettings, SchedulerWorkerSettings])
def test_native_mode_needs_an_immutable_environment_pin_when_python_is_enabled(
    model: type[PythonSettings],
) -> None:
    with pytest.raises(ValidationError):
        configuration(
            model,
            sandbox_policy_version=NATIVE_POLICY,
            python_nodes_enabled=True,
            **(
                {"sandbox_socket_path": "/fixture/sandbox.sock"}
                if model in {Settings, RuntimeWorkerSettings}
                else {}
            ),
        )


@pytest.mark.parametrize("available", [False, True])
def test_native_readiness_checks_database_and_durable_queue_without_redis(
    monkeypatch: pytest.MonkeyPatch, available: bool
) -> None:
    settings = configuration()
    assert isinstance(settings, Settings)
    probe = NativeInfrastructureProbe(settings)
    database = AsyncMock(side_effect=None if available else OSError("synthetic-private-dsn"))
    redis = AsyncMock(side_effect=AssertionError("Redis is not a native dependency"))
    monkeypatch.setattr(probe, "database", database)
    monkeypatch.setattr(probe, "redis", redis)
    result = asyncio.run(check_readiness(probe, 1))
    expected = "ok" if available else "unavailable"
    assert result.checks == {"database": expected, "queue": expected}
    assert result.status == ("ready" if available else "not_ready")
    assert database.await_count == 2
    redis.assert_not_awaited()
    assert "synthetic-private-dsn" not in result.model_dump_json()
    assert InfrastructureProbe.dependency_names == ("database", "redis")


def test_default_and_explicit_docker_kernel_policy_have_the_same_existing_contract() -> None:
    implicit = registry.installed_kernel(python_image_digest=IMAGE, include_reports=False)
    explicit = registry.installed_kernel(
        python_image_digest=IMAGE, include_reports=False, python_policy_version=DOCKER_POLICY
    )
    assert implicit.installed_implementations() == explicit.installed_implementations()
    entry = implicit.installed_implementations()["python.function", "1.0.0"]
    assert entry.asset_digests == {"sandbox:image": IMAGE[7:]}
    snapshot = publication_snapshot(definition(), 1, implicit.installed_implementations())
    assert explicit.verify_snapshot(
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    ) == ("transform",)


def test_native_policy_is_pinned_and_cannot_execute_a_docker_publication_or_vice_versa() -> None:
    docker = registry.installed_kernel(python_image_digest=IMAGE, include_reports=False)
    native = registry.installed_kernel(
        python_image_digest=IMAGE, include_reports=False, python_policy_version=NATIVE_POLICY
    )
    native_entry = native.installed_implementations()["python.function", "1.0.0"]
    assert set(native_entry.asset_digests) == {"sandbox:image", "sandbox:policy"}
    assert native_entry != docker.installed_implementations()["python.function", "1.0.0"]
    for publisher, executor in ((docker, native), (native, docker)):
        snapshot = publication_snapshot(definition(), 1, publisher.installed_implementations())
        with pytest.raises(KernelError) as failure:
            executor.verify_snapshot(
                snapshot.definition,
                snapshot.definition_hash,
                snapshot.execution_hash,
                snapshot.pinned_dependencies,
            )
        assert failure.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"


def test_native_publication_cannot_run_under_a_different_environment_pin() -> None:
    original = registry.installed_kernel(
        python_image_digest=IMAGE, include_reports=False, python_policy_version=NATIVE_POLICY
    )
    snapshot = publication_snapshot(definition(), 1, original.installed_implementations())
    changed = registry.installed_kernel(
        python_image_digest="sha256:" + "2" * 64,
        include_reports=False,
        python_policy_version=NATIVE_POLICY,
    )
    with pytest.raises(KernelError) as failure:
        changed.verify_snapshot(
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )
    assert failure.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"


@pytest.mark.parametrize("policy", [DOCKER_POLICY, NATIVE_POLICY])
def test_both_policy_kernels_recheck_source_pins_before_a_published_run(
    monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    kernel = registry.installed_kernel(
        python_image_digest=IMAGE, include_reports=False, python_policy_version=policy
    )
    snapshot = publication_snapshot(definition(), 1, kernel.installed_implementations())
    monkeypatch.setattr(registry, "_SOURCE_MODULES", ())
    with pytest.raises(KernelError) as failure:
        kernel.verify_snapshot(
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )
    assert failure.value.code == "NODE_IMPLEMENTATION_CHANGED"


def test_kernel_rejects_an_unknown_python_confinement_policy() -> None:
    with pytest.raises(ValueError, match="supported Python confinement policy"):
        registry.installed_kernel(
            python_image_digest=IMAGE,
            include_reports=False,
            python_policy_version="unrestricted-python",
        )
