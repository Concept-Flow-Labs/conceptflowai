"""Docker plans and confinement checks use a deterministic fake engine only."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.docker import (
    ENTRYPOINT,
    MEMORY,
    PIDS,
    DockerCommands,
    DockerRunner,
)

IMAGE = "sha256:" + "a" * 64
SOURCE = "def main(inputs): return inputs"


class FakeDocker:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.containers: dict[str, dict[str, Any]] = {}
        self.info: dict[str, Any] = {
            "OSType": "linux",
            "CgroupVersion": "2",
            "CgroupDriver": "systemd",
            "MemoryLimit": True,
            "SwapLimit": True,
            "PidsLimit": True,
            "CpuCfsQuota": True,
            "SecurityOptions": ["name=seccomp,profile=builtin"],
        }
        self.image: dict[str, Any] = {
            "Id": IMAGE,
            "Os": "linux",
            "Config": {
                "User": "10001:10001",
                "Entrypoint": ENTRYPOINT,
                "Cmd": [],
                "WorkingDir": "/",
                "Env": [
                    "PATH=/usr/local/bin:/usr/bin:/bin",
                    "LANG=C.UTF-8",
                    "PYTHON_VERSION=3.13.18",
                ],
            },
        }
        self.probe: dict[str, Any] = {
            "uid": 10001,
            "nnp": "1",
            "seccomp": "2",
            "caps": "0000000000000000",
            "interfaces": ["lo"],
            "interface_flags": {"lo": 9},
            "interface_states": {"lo": "unknown"},
            "ipv4_address_interfaces": ["lo"],
            "ipv6_address_interfaces": ["lo"],
            "route_interfaces": ["lo"],
            "root_read_only": True,
            "cgroups": {
                "memory.max": str(MEMORY),
                "pids.max": str(PIDS),
                "cpu.max": "100000 100000",
            },
        }
        self.mutate: Callable[[dict[str, Any]], None] | None = None
        self.failure: str | None = None
        self.cleanup_failure = False
        self.user_requests: list[dict[str, Any]] = []

    def capture(self, arguments: list[str], *, timeout_seconds: float = 5) -> bytes:
        self.calls.append(arguments)
        if arguments[0] == "info":
            return json.dumps(self.info).encode()
        if arguments[:2] == ["image", "inspect"]:
            return json.dumps([self.image]).encode()
        if arguments[:2] == ["container", "create"]:
            identifier = format(len(self.containers) + 1, "064x")
            name = arguments[arguments.index("--name") + 1]
            labels = dict(
                arguments[index + 1].split("=", 1)
                for index, value in enumerate(arguments)
                if value == "--label"
            )
            value: dict[str, Any] = {
                "Id": identifier,
                "Image": IMAGE,
                "Name": "/" + name,
                "Mounts": [],
                "Config": {**self.image["Config"], "Labels": labels},
                "State": {"Running": False, "ExitCode": 0, "OOMKilled": False},
                "HostConfig": {
                    "ReadonlyRootfs": True,
                    "CapDrop": ["ALL"],
                    "NetworkMode": "none",
                    "IpcMode": "none",
                    "CgroupnsMode": "private",
                    "Memory": MEMORY,
                    "MemorySwap": MEMORY,
                    "NanoCpus": 1_000_000_000,
                    "PidsLimit": PIDS,
                    "SecurityOpt": ["no-new-privileges=true"],
                    "LogConfig": {"Type": "none"},
                    "RestartPolicy": {"Name": "no"},
                },
            }
            if self.mutate:
                self.mutate(value)
            self.containers[identifier] = value
            return identifier.encode()
        identifier = arguments[-1]
        if arguments[:2] == ["container", "inspect"]:
            inspected = self.containers.get(identifier) or next(
                (entry for entry in self.containers.values() if entry["Name"] == "/" + identifier),
                None,
            )
            if inspected is None:
                raise SandboxError()
            return json.dumps([inspected]).encode()
        if self.cleanup_failure:
            raise SandboxError()
        if arguments[:2] == ["container", "kill"]:
            self.containers[identifier]["State"]["Running"] = False
            return b""
        if arguments[:2] == ["container", "rm"]:
            del self.containers[identifier]
            return b""
        raise AssertionError(arguments)

    def attached(
        self,
        arguments: list[str],
        payload: bytes,
        *,
        timeout_seconds: float,
        cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        self.calls.append(arguments)
        request = json.loads(payload)
        if request["operation"] == "probe":
            result = self.probe
        else:
            self.user_requests.append(request)
            if self.failure:
                self.containers[arguments[-1]]["State"]["Running"] = True
                raise SandboxError(self.failure)
            if cancelled and cancelled():
                raise SandboxError("SANDBOX_CANCELLED")
            result = request["inputs"]
        return json.dumps({"ok": True, "result": result}).encode()


@pytest.fixture
def runner(tmp_path: Path) -> tuple[DockerRunner, FakeDocker]:
    commands = FakeDocker()
    return DockerRunner(IMAGE, commands, tmp_path / "jobs"), commands


def test_execute_checks_probe_then_fixed_policy_and_never_sends_source_in_argv(
    runner: tuple[DockerRunner, FakeDocker],
) -> None:
    service, commands = runner
    assert service.execute(SOURCE, {"private": "value"}) == {"private": "value"}
    assert not commands.containers
    assert len(commands.user_requests) == 1
    create = next(call for call in commands.calls if call[:2] == ["container", "create"])
    assert create[-1] == IMAGE
    assert "--network" in create and "--read-only" in create and "--cap-drop" in create
    assert "--volume" not in create and "--mount" not in create and "--env" not in create
    assert all(
        SOURCE not in argument and "private-payload-marker" not in argument for argument in create
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("OSType", "windows"),
        ("CgroupVersion", "1"),
        ("CgroupDriver", "none"),
        ("MemoryLimit", False),
        ("SwapLimit", False),
        ("PidsLimit", False),
        ("CpuCfsQuota", False),
        ("SecurityOptions", ["name=seccomp,profile=unconfined"]),
    ],
)
def test_missing_host_controls_fail_closed(
    runner: tuple[DockerRunner, FakeDocker], field: str, value: Any
) -> None:
    service, commands = runner
    commands.info[field] = value
    with pytest.raises(SandboxError):
        service.execute(SOURCE, {})
    assert not commands.user_requests


@pytest.mark.parametrize(
    "field,value",
    [
        ("User", "0"),
        ("Env", ["OPENAI_API_KEY=private-secret"]),
        ("Volumes", {"/work": {}}),
        ("Entrypoint", ["/bin/sh"]),
        ("Cmd", ["private"]),
        ("OnBuild", ["RUN private"]),
        ("Healthcheck", {"Test": ["CMD", "private"]}),
    ],
)
def test_unapproved_image_config_never_starts(
    runner: tuple[DockerRunner, FakeDocker], field: str, value: Any
) -> None:
    service, commands = runner
    commands.image["Config"][field] = value
    with pytest.raises(SandboxError):
        service.ready()
    assert not any(call[:2] == ["container", "create"] for call in commands.calls)


@pytest.mark.parametrize(
    "field,value",
    [
        ("Privileged", True),
        ("ReadonlyRootfs", False),
        ("CapAdd", ["SYS_ADMIN"]),
        ("CapDrop", []),
        ("NetworkMode", "host"),
        ("IpcMode", "host"),
        ("PidMode", "host"),
        ("CgroupnsMode", "host"),
        ("Memory", 0),
        ("MemorySwap", -1),
        ("NanoCpus", 0),
        ("PidsLimit", 0),
        ("SecurityOpt", ["seccomp=unconfined"]),
        ("Binds", ["/:/host"]),
        ("Devices", [{"PathOnHost": "/dev/private"}]),
        ("PortBindings", {"80/tcp": [{}]}),
    ],
)
def test_created_container_inspected_before_start_and_owned_cleanup_still_works(
    runner: tuple[DockerRunner, FakeDocker], field: str, value: Any
) -> None:
    service, commands = runner
    commands.mutate = lambda document: document["HostConfig"].__setitem__(field, value)
    with pytest.raises(SandboxError) as failure:
        service.ready()
    assert failure.value.code == "SANDBOX_POLICY_INVALID"
    assert not commands.containers
    assert not any(call[:2] == ["container", "start"] for call in commands.calls)


@pytest.mark.parametrize(
    "field,value",
    [
        ("uid", 0),
        ("nnp", "0"),
        ("seccomp", "0"),
        ("caps", "0000000000000001"),
        ("interfaces", ["lo", "eth0"]),
        ("root_read_only", False),
        ("cgroups", {"memory.max": "max", "pids.max": "max", "cpu.max": "max 100000"}),
    ],
)
def test_effective_probe_must_match_policy_before_any_user_code(
    runner: tuple[DockerRunner, FakeDocker], field: str, value: Any
) -> None:
    service, commands = runner
    commands.probe[field] = value
    with pytest.raises(SandboxError):
        service.execute(SOURCE, {})
    assert not commands.user_requests
    assert not commands.containers


@pytest.mark.parametrize("code", ["SANDBOX_TIMEOUT", "SANDBOX_CANCELLED", "SANDBOX_OUTPUT_LIMIT"])
def test_failed_execution_kills_and_removes_owned_container(
    runner: tuple[DockerRunner, FakeDocker], code: str
) -> None:
    service, commands = runner
    service.ready()
    commands.failure = code
    with pytest.raises(SandboxError) as failure:
        service.execute(SOURCE, {})
    assert failure.value.code == code
    assert any(call[:2] == ["container", "kill"] for call in commands.calls)
    assert not commands.containers


def test_cleanup_uncertainty_blocks_later_admissions(
    runner: tuple[DockerRunner, FakeDocker],
) -> None:
    service, commands = runner
    service.ready()
    commands.cleanup_failure = True
    with pytest.raises(SandboxError) as failure:
        service.execute(SOURCE, {})
    assert failure.value.code == "SANDBOX_CLEANUP_UNCERTAIN"
    count = len(commands.calls)
    with pytest.raises(SandboxError):
        service.execute(SOURCE, {})
    assert len(commands.calls) == count


@pytest.mark.parametrize("image", ["python:latest", "sha256:abc", "SHA256:" + "a" * 64])
def test_image_must_be_immutable_id(tmp_path: Path, image: str) -> None:
    with pytest.raises(SandboxError):
        DockerRunner(image, FakeDocker(), tmp_path / "jobs")


@pytest.mark.parametrize(
    "script,code",
    [
        ("import time;time.sleep(2)", "SANDBOX_TIMEOUT"),
        ("print('x'*200000)", "SANDBOX_OUTPUT_LIMIT"),
        ("import sys;sys.stderr.write('private-secret');sys.exit(3)", "SANDBOX_UNAVAILABLE"),
    ],
)
def test_command_streams_are_bounded_without_error_leak(script: str, code: str) -> None:
    # Fixed synthetic transport peers, never generated/user Python on the host.
    commands = DockerCommands(executable=sys.executable)
    commands.prefix = [sys.executable, "-c", script]
    started = time.monotonic()
    try:
        with pytest.raises(SandboxError) as failure:
            commands.capture([], timeout_seconds=0.15)
        assert failure.value.code == code
        assert "private-secret" not in str(failure.value)
        assert time.monotonic() - started < 2
    finally:
        commands.close()


@pytest.mark.parametrize("fault", [None, "up", "address", "route", "unknown"])
def test_dormant_kernel_tunnels_do_not_grant_network_egress(
    runner: tuple[DockerRunner, FakeDocker], fault: str | None
) -> None:
    service, commands = runner
    commands.probe.update(
        interfaces=["ip6tnl0", "lo", "tunl0"],
        interface_flags={"lo": 9, "tunl0": 128, "ip6tnl0": 128},
        interface_states={"lo": "unknown", "tunl0": "down", "ip6tnl0": "down"},
    )
    if fault == "up":
        commands.probe["interface_flags"]["tunl0"] = 129
    elif fault == "address":
        commands.probe["ipv4_address_interfaces"].append("tunl0")
    elif fault == "route":
        commands.probe["route_interfaces"].append("tunl0")
    elif fault == "unknown":
        commands.probe["interfaces"].append("eth0")
    if fault is None:
        service.ready()
    else:
        with pytest.raises(SandboxError):
            service.execute(SOURCE, {})
        assert not commands.user_requests
    assert not commands.containers
