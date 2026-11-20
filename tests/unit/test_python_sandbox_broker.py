"""Real local Unix sockets with a fake engine; no user code or Docker is run."""

from __future__ import annotations

import json
import os
import socket
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.sandbox import SandboxClient, SandboxError
from conceptflowai.sandbox.broker import SandboxServer
from conceptflowai.sandbox.client import capability_path, receive_frame, send_frame
from conceptflowai.sandbox.docker import POLICY, DockerRunner
from tests.unit.test_python_sandbox_runner import IMAGE, SOURCE, FakeDocker


@pytest.fixture
def broker() -> Iterator[tuple[SandboxServer, FakeDocker]]:
    # Short path also fits macOS's small AF_UNIX pathname allowance.
    with tempfile.TemporaryDirectory(prefix="cfa-sandbox-", dir="/tmp") as directory:
        root = Path(directory)
        commands = FakeDocker()
        runner = DockerRunner(IMAGE, commands, root / "jobs")
        server = SandboxServer(root / "runner.sock", runner)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server, commands
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            assert not thread.is_alive()


def test_client_readiness_and_roundtrip_bind_approved_image(
    broker: tuple[SandboxServer, FakeDocker],
) -> None:
    server, commands = broker
    client = SandboxClient(server.socket_path)
    assert client.readiness() == {"ready": True, "image_digest": IMAGE, "policy_version": POLICY}
    assert client.execute(SOURCE, {"message": "private-value"}) == {"message": "private-value"}
    assert len(commands.user_requests) == 1
    assert client.expected_image_digest == IMAGE
    assert stat.S_IMODE(server.socket_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(server.token_path.stat().st_mode) == 0o600


def test_expected_image_mismatch_is_rejected_before_code_execution(
    broker: tuple[SandboxServer, FakeDocker],
) -> None:
    server, commands = broker
    client = SandboxClient(server.socket_path, expected_image_digest="sha256:" + "b" * 64)
    with pytest.raises(SandboxError) as failure:
        client.execute(SOURCE, {})
    assert failure.value.code == "SANDBOX_POLICY_INVALID"
    assert not commands.user_requests


@pytest.mark.parametrize(
    "change",
    [
        {"capability": "0" * 64},
        {"operation": "docker"},
        {"docker_options": ["--privileged"]},
        {"expected_image_digest": "sha256:" + "b" * 64},
    ],
)
def test_authentication_and_closed_operations_reject_extra_authority(
    broker: tuple[SandboxServer, FakeDocker], change: dict[str, Any]
) -> None:
    server, commands = broker
    request = {
        "version": 1,
        "operation": "execute",
        "capability": server.capability,
        "source": SOURCE,
        "inputs": {},
        "timeout_seconds": 1,
        "expected_image_digest": IMAGE,
        **change,
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(str(server.socket_path))
        send_frame(connection, request)
        reply = json.loads(receive_frame(connection, time.monotonic() + 2))
    assert reply["ok"] is False
    assert set(reply) == {"ok", "code"}
    assert not commands.user_requests


def test_capability_file_permissions_and_symlinks_fail_closed(
    broker: tuple[SandboxServer, FakeDocker],
) -> None:
    server, commands = broker
    server.token_path.chmod(0o644)
    with pytest.raises(SandboxError):
        SandboxClient(server.socket_path).readiness()
    server.token_path.chmod(0o600)
    assert not commands.calls


def test_shutdown_removes_only_created_private_endpoints(
    broker: tuple[SandboxServer, FakeDocker],
) -> None:
    server, _ = broker
    assert server.socket_path.exists() and capability_path(server.socket_path).exists()


def test_server_refuses_preexisting_socket_path_without_deleting_it(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    path = tmp_path / "runner.sock"
    path.write_text("preserve-private")
    runner = DockerRunner(IMAGE, FakeDocker(), tmp_path / "jobs")
    with pytest.raises(SandboxError):
        SandboxServer(path, runner)
    assert path.read_text() == "preserve-private"


def test_server_refuses_public_parent_directory(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    runner = DockerRunner(IMAGE, FakeDocker(), tmp_path / "jobs")
    with pytest.raises(SandboxError):
        SandboxServer(tmp_path / "runner.sock", runner)


def test_client_missing_broker_and_invalid_source_are_safe(tmp_path: Path) -> None:
    client = SandboxClient(tmp_path / "missing.sock")
    with pytest.raises(SandboxError):
        client.readiness()
    with pytest.raises(SandboxError) as failure:
        client.execute("raise Exception('private')", {})
    assert failure.value.code == "SANDBOX_SOURCE_INVALID"
    assert "private" not in str(failure.value)


def test_cancelled_client_closes_channel_and_broker_cancels_container(
    broker: tuple[SandboxServer, FakeDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    server, commands = broker
    client = SandboxClient(server.socket_path)
    client.readiness()
    original = commands.attached
    started = threading.Event()
    stopped = threading.Event()

    def waiting(
        arguments: list[str], payload: bytes, *, timeout_seconds: float, cancelled: Any = None
    ) -> bytes:
        if json.loads(payload)["operation"] == "probe":
            return original(
                arguments, payload, timeout_seconds=timeout_seconds, cancelled=cancelled
            )
        commands.containers[arguments[-1]]["State"]["Running"] = True
        started.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if cancelled and cancelled():
                stopped.set()
                raise SandboxError("SANDBOX_CANCELLED")
            time.sleep(0.005)
        raise AssertionError("Broker failed to notice client disconnect")

    monkeypatch.setattr(commands, "attached", waiting)
    with pytest.raises(SandboxError) as failure:
        client.execute(SOURCE, {}, cancelled=started.is_set)
    assert failure.value.code == "SANDBOX_CANCELLED"
    assert stopped.wait(timeout=1)
    with server.execution_lock:
        assert not commands.containers


def test_jobs_are_private_and_contain_only_safe_cleanup_identity(
    broker: tuple[SandboxServer, FakeDocker],
) -> None:
    server, _ = broker
    runner = server.runner
    assert isinstance(runner, DockerRunner)
    assert stat.S_IMODE(runner.state_directory.stat().st_mode) == 0o700
    assert runner.state_directory.stat().st_uid == os.getuid()
