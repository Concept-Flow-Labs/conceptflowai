"""Recover only stale owned native endpoints; fixtures never touch real services."""

from __future__ import annotations

import os
import select
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil
import pytest

from conceptflowai.standalone import profiles
from conceptflowai.standalone.postgres import PostgresDatabase
from conceptflowai.standalone.state import (
    Installation,
    StandaloneError,
    initialize,
    read_json,
    write_private,
)


@pytest.fixture
def owned(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Installation, Path]]:
    # Keep real AF_UNIX fixtures below Darwin's socket-path length bound.
    with tempfile.TemporaryDirectory(prefix="cfa-recover-", dir="/private/tmp") as temporary:
        root = Path(temporary).resolve()
        monkeypatch.chdir(root)
        monkeypatch.setattr(os, "environ", {"PATH": os.defpath})
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(root))
        installation, _ = initialize(root / "home")
        directory = profiles.runtime_directory(installation)
        (installation.home / "run").mkdir(mode=0o700)
        yield installation, directory


def record(installation: Installation, role: str = "connectors", **changes: Any) -> Path:
    assert not psutil.pid_exists(2_147_483_000)
    path = installation.home / "run" / (role + ".json")
    write_private(
        path,
        {
            "format": "conceptflowai-native-worker-v1",
            "installation_id": str(installation.id),
            "role": role,
            "pid": 2_147_483_000,
            "created": 1.0,
            "ready": True,
            **changes,
        },
    )
    return path


def endpoints(directory: Path, role: str = "connectors") -> tuple[Path, Path]:
    name = "connectors.sock" if role == "connectors" else "python.sock"
    return directory / name, directory / (name + ".capability")


def stale(directory: Path, role: str = "connectors") -> tuple[Path, Path]:
    endpoint, capability = endpoints(directory, role)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(endpoint))
        endpoint.chmod(0o600)
        server.listen()
    capability.write_text("a" * 64)
    capability.chmod(0o600)
    return endpoint, capability


def test_crashed_actual_server_endpoints_are_recovered_and_can_bind_again(
    owned: tuple[Installation, Path],
) -> None:
    installation, directory = owned
    endpoint, capability = endpoints(directory)
    source = """import os, pathlib, socket, sys, time
endpoint, capability = map(pathlib.Path, sys.argv[1:])
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(str(endpoint)); os.chmod(endpoint, 0o600); s.listen()
capability.write_text('a' * 64); os.chmod(capability, 0o600)
print('ready', flush=True)
time.sleep(60)
"""
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", source, str(endpoint), str(capability)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": os.defpath},
        cwd=installation.home,
    )
    try:
        assert process.stdout is not None
        assert select.select([process.stdout], [], [], 5)[0]
        assert process.stdout.readline() == b"ready\n"
        created = psutil.Process(process.pid).create_time()
        record(installation, pid=process.pid, created=created)
        process.kill()
        process.wait(timeout=5)
        assert endpoint.exists() and capability.exists()
        assert profiles.runtime_directory(installation) == directory
        assert not endpoint.exists() and not capability.exists()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as replacement:
            replacement.bind(str(endpoint))
        endpoint.unlink()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()


def test_normal_stopped_records_and_unknown_files_are_preserved(
    owned: tuple[Installation, Path],
) -> None:
    installation, directory = owned
    paths = [record(installation, role, ready=False) for role in ("connectors", "sandbox")]
    unknown = directory / "unrelated.private"
    unknown.write_text("synthetic private data")
    unknown.chmod(0o600)
    before = [path.read_bytes() for path in paths]
    assert profiles.runtime_directory(installation) == directory
    assert unknown.read_text() == "synthetic private data"
    assert [path.read_bytes() for path in paths] == before


@pytest.mark.parametrize("ready", [True, False])
def test_matching_live_worker_prevents_recovery_even_without_paths(
    owned: tuple[Installation, Path], ready: bool
) -> None:
    installation, _ = owned
    record(installation, pid=os.getpid(), created=psutil.Process().create_time(), ready=ready)
    with pytest.raises(StandaloneError, match="RUNTIME_WORKER_ACTIVE"):
        profiles.runtime_directory(installation)


def test_reused_pid_birth_time_does_not_block_proven_stale_endpoints(
    owned: tuple[Installation, Path],
) -> None:
    installation, directory = owned
    paths = stale(directory)
    record(installation, pid=os.getpid(), created=psutil.Process().create_time() - 100)
    profiles.runtime_directory(installation)
    assert not any(path.exists() for path in paths)


def test_live_socket_replacement_is_preserved_despite_a_dead_worker_record(
    owned: tuple[Installation, Path],
) -> None:
    installation, directory = owned
    endpoint, capability = endpoints(directory)
    record(installation)
    capability.write_text("a" * 64)
    capability.chmod(0o600)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(endpoint))
        endpoint.chmod(0o600)
        server.listen()
        with pytest.raises(StandaloneError, match="RUNTIME_WORKER_ACTIVE"):
            profiles.runtime_directory(installation)
        assert endpoint.exists() and capability.read_text() == "a" * 64


def test_unrecorded_endpoints_are_never_adopted(owned: tuple[Installation, Path]) -> None:
    installation, directory = owned
    paths = stale(directory)
    with pytest.raises(StandaloneError):
        profiles.runtime_directory(installation)
    assert all(path.exists() for path in paths)


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "foreign"},
        {"installation_id": str(uuid4())},
        {"role": "api"},
        {"pid": True},
        {"pid": 10**1000},
        {"created": True},
        {"created": 0},
        {"created": 10**1000},
        {"ready": "false"},
        {"unknown": "private"},
    ],
)
def test_malformed_readiness_records_preserve_all_endpoints(
    owned: tuple[Installation, Path], changes: dict[str, Any]
) -> None:
    installation, directory = owned
    paths = stale(directory)
    path = record(installation)
    write_private(path, read_json(path) | changes)
    with pytest.raises(StandaloneError):
        profiles.runtime_directory(installation)
    assert all(path.exists() for path in paths)


@pytest.mark.parametrize("invalid", ["capability", "mode", "hardlink", "symlink", "socket_type"])
def test_unsafe_endpoint_paths_preserve_every_path(
    owned: tuple[Installation, Path], invalid: str
) -> None:
    installation, directory = owned
    endpoint, capability = stale(directory)
    record(installation)
    if invalid == "capability":
        capability.write_text("malformed")
    elif invalid == "mode":
        capability.chmod(0o644)
    elif invalid == "hardlink":
        (directory / "other").hardlink_to(capability)
    elif invalid == "symlink":
        target = directory / "target"
        capability.rename(target)
        capability.symlink_to(target)
    else:
        endpoint.unlink()
        endpoint.write_text("foreign regular file")
        endpoint.chmod(0o600)
    with pytest.raises(StandaloneError):
        profiles.runtime_directory(installation)
    assert endpoint.exists() and capability.exists()


def test_all_roles_are_validated_before_any_endpoint_is_removed(
    owned: tuple[Installation, Path],
) -> None:
    installation, directory = owned
    paths = [*stale(directory), *stale(directory, "sandbox")]
    record(installation)
    record(installation, "sandbox")
    paths[-1].write_text("malformed")
    marker = read_json(directory / "owner.json")
    with pytest.raises(StandaloneError):
        profiles.runtime_directory(installation)
    assert all(path.exists() for path in paths)
    assert read_json(directory / "owner.json") == marker


@pytest.mark.parametrize(
    "service,key",
    [("connectors", "connector_policies"), ("connections", "connection_providers")],
)
@pytest.mark.parametrize("value", [None, {}, "invalid", [None], ["invalid"], [[]]])
def test_invalid_local_policy_collections_produce_fixed_configuration_errors(
    owned: tuple[Installation, Path],
    monkeypatch: pytest.MonkeyPatch,
    service: str,
    key: str,
    value: Any,
) -> None:
    installation, _ = owned
    write_private(
        installation.home / "config.json",
        {"format": "conceptflowai-native-config-v1", service: {key: value}},
    )
    monkeypatch.setattr(profiles, "web_directory", lambda: installation.home)
    database = PostgresDatabase(
        "postgresql://fixture-owner:fixture-secret@db.example.test/fixture?sslmode=verify-full"
    )
    with pytest.raises(StandaloneError, match="STANDALONE_CONFIGURATION_INVALID"):
        profiles.build_profiles(
            installation,
            database,
            port=8000,
            parent_pid=os.getpid(),
            native_python=False,
            python_digest=None,
            owner=(uuid4(), uuid4()),
        )
    assert not list((installation.home / "profiles").glob("*.json"))
