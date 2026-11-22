"""Fixed Docker policy. Only the separately operated broker holds engine access."""

from __future__ import annotations

import contextlib
import json
import os
import re
import selectors
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from conceptflowai.sandbox.bootstrap import network_is_isolated
from conceptflowai.sandbox.contract import (
    MAX_FRAME_BYTES,
    MAX_INPUT_BYTES,
    MAX_OUTPUT_BYTES,
    decode_json,
    encode_json,
    source_issues,
    timeout_value,
)
from conceptflowai.sandbox.errors import SandboxError

IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
CONTAINER = re.compile(r"[0-9a-f]{64}\Z")
ENTRYPOINT = ["/usr/local/bin/python", "-I", "-B", "-u", "/opt/conceptflowai-python/bootstrap.py"]
MEMORY = 268_435_456
PIDS = 16
POLICY = "python-function-v1"
LABEL = "io.conceptflowai.python-sandbox"


class Commands(Protocol):
    def capture(self, arguments: list[str], *, timeout_seconds: float = 5) -> bytes: ...
    def attached(
        self,
        arguments: list[str],
        payload: bytes,
        *,
        timeout_seconds: float,
        cancelled: Callable[[], bool] | None = None,
    ) -> bytes: ...


class DockerCommands:
    def __init__(
        self, host: str = "unix:///var/run/docker.sock", executable: str = "/usr/local/bin/docker"
    ) -> None:
        if (
            not host.startswith("unix:///")
            or "\n" in host
            or "\x00" in host
            or not Path(executable).is_absolute()
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.configuration = tempfile.TemporaryDirectory(prefix="conceptflowai-docker-")
        Path(self.configuration.name, "config.json").write_text("{}\n")
        self.prefix = [executable, "--config", self.configuration.name, "--host", host]

    def close(self) -> None:
        self.configuration.cleanup()

    def capture(self, arguments: list[str], *, timeout_seconds: float = 5) -> bytes:
        return self._process(arguments, b"", timeout_seconds, None, 131_072)

    def attached(
        self,
        arguments: list[str],
        payload: bytes,
        *,
        timeout_seconds: float,
        cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        return self._process(
            arguments, payload, timeout_seconds, cancelled, MAX_OUTPUT_BYTES + 1024
        )

    def _process(
        self,
        arguments: list[str],
        payload: bytes,
        seconds: float,
        cancelled: Callable[[], bool] | None,
        maximum: int,
    ) -> bytes:
        process: subprocess.Popen[bytes] | None = None
        try:
            process = subprocess.Popen(
                self.prefix + arguments,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
                close_fds=True,
                start_new_session=True,
            )
            assert (
                process.stdin is not None
                and process.stdout is not None
                and process.stderr is not None
            )
            output = bytearray()
            error_count = 0
            offset = 0
            deadline = time.monotonic() + seconds
            streams = {"input": process.stdin, "output": process.stdout, "error": process.stderr}
            with selectors.DefaultSelector() as selector:
                for stream, event, role in (
                    (process.stdin, selectors.EVENT_WRITE, "input"),
                    (process.stdout, selectors.EVENT_READ, "output"),
                    (process.stderr, selectors.EVENT_READ, "error"),
                ):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, event, role)
                while selector.get_map():
                    if cancelled and cancelled():
                        raise SandboxError("SANDBOX_CANCELLED")
                    if time.monotonic() >= deadline:
                        raise SandboxError("SANDBOX_TIMEOUT")
                    for key, _ in selector.select(min(0.05, max(0, deadline - time.monotonic()))):
                        stream = streams[key.data]
                        if key.data == "input":
                            if offset == len(payload):
                                selector.unregister(stream)
                                stream.close()
                            else:
                                try:
                                    offset += os.write(key.fd, payload[offset : offset + 8192])
                                except BrokenPipeError:
                                    selector.unregister(stream)
                                    stream.close()
                            continue
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(stream)
                        elif key.data == "output":
                            output.extend(chunk)
                            if len(output) > maximum:
                                raise SandboxError("SANDBOX_OUTPUT_LIMIT")
                        else:
                            error_count += len(chunk)
                            if error_count > 16_384:
                                raise SandboxError("SANDBOX_OUTPUT_LIMIT")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SandboxError("SANDBOX_TIMEOUT")
                if process.wait(timeout=remaining) != 0:
                    raise SandboxError()
            return bytes(output)
        except subprocess.TimeoutExpired:
            raise SandboxError("SANDBOX_TIMEOUT") from None
        except (OSError, ValueError):
            raise SandboxError() from None
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=1)
                for remaining_stream in (process.stdin, process.stdout, process.stderr):
                    if remaining_stream is not None:
                        remaining_stream.close()


def _environment(environment: Any) -> bool:
    if not isinstance(environment, list) or len(environment) > 12:
        return False
    names: set[str] = set()
    rules = {
        "PATH": (
            r"/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
            r"|/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin|/usr/local/bin:/usr/bin:/bin"
        ),
        "LANG": r"C\.UTF-8",
        "PYTHON_VERSION": r"3\.13\.[0-9]+",
        "PYTHON_SHA256": r"[0-9a-f]{64}",
        "GPG_KEY": r"[0-9A-F]{40}",
        "PYTHONDONTWRITEBYTECODE": r"1",
        "PYTHONUNBUFFERED": r"1",
    }
    for item in environment:
        if not isinstance(item, str) or "=" not in item:
            return False
        name, value = item.split("=", 1)
        if name in names or name not in rules or re.fullmatch(rules[name], value) is None:
            return False
        names.add(name)
    return True


class DockerRunner:
    """One broker's bounded execution policy; no application configuration imports."""

    def __init__(self, image: str, commands: Commands, state_directory: Path) -> None:
        if not isinstance(image, str) or IMAGE.fullmatch(image) is None:
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.image, self.commands, self.state_directory = image, commands, state_directory
        self.state_directory.mkdir(mode=0o700, parents=False, exist_ok=True)
        if (
            self.state_directory.is_symlink()
            or self.state_directory.stat().st_uid != os.getuid()
            or self.state_directory.stat().st_mode & 0o077
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.ready_checked = False
        self.unhealthy = False

    def _document(self, arguments: list[str]) -> dict[str, Any]:
        value = decode_json(self.commands.capture(arguments), 131_072, "SANDBOX_POLICY_INVALID")
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if not isinstance(value, dict):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        return value

    def _image(self) -> dict[str, Any]:
        image = self._document(["image", "inspect", self.image])
        config = image.get("Config", {})
        if (
            image.get("Id") != self.image
            or image.get("Os") != "linux"
            or not isinstance(config, dict)
            or config.get("User") != "10001:10001"
            or config.get("Entrypoint") != ENTRYPOINT
            or config.get("Cmd") not in (None, [])
            or config.get("WorkingDir") != "/"
            or config.get("Volumes")
            or config.get("OnBuild")
            or config.get("Healthcheck")
            or not _environment(config.get("Env"))
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        return config

    def _inspect(self, identifier: str, name: str, job: str) -> dict[str, Any]:
        value = self._document(["container", "inspect", identifier])
        config, host = value.get("Config", {}), value.get("HostConfig", {})
        if (
            not isinstance(config, dict)
            or not isinstance(host, dict)
            or value.get("Id") != identifier
            or value.get("Name") != "/" + name
            or value.get("Image") != self.image
            or config.get("Labels") != {LABEL: POLICY, LABEL + ".job": job}
            or config.get("User") != "10001:10001"
            or config.get("Entrypoint") != ENTRYPOINT
            or config.get("Cmd") not in (None, [])
            or not _environment(config.get("Env"))
            or value.get("Mounts")
            or host.get("Binds")
            or host.get("Mounts")
            or host.get("VolumesFrom")
            or host.get("Devices")
            or host.get("DeviceRequests")
            or host.get("PortBindings")
            or host.get("PublishAllPorts")
            or host.get("Privileged")
            or host.get("CapAdd")
            or host.get("ReadonlyRootfs") is not True
            or host.get("CapDrop") != ["ALL"]
            or host.get("NetworkMode") != "none"
            or host.get("IpcMode") != "none"
            or host.get("PidMode") not in (None, "", "private")
            or host.get("UTSMode") not in (None, "", "private")
            or host.get("CgroupnsMode") != "private"
            or host.get("Memory") != MEMORY
            or host.get("MemorySwap") != MEMORY
            or host.get("NanoCpus") != 1_000_000_000
            or host.get("PidsLimit") != PIDS
            or host.get("SecurityOpt") not in (["no-new-privileges=true"], ["no-new-privileges"])
            or host.get("LogConfig", {}).get("Type") != "none"
            or host.get("RestartPolicy", {}).get("Name") != "no"
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        return value

    def _cleanup(self, identifier: str, name: str, job: str) -> None:
        try:
            value = self._document(["container", "inspect", identifier])
            if (
                value.get("Id") != identifier
                or value.get("Image") != self.image
                or value.get("Name") != "/" + name
                or value.get("Config", {}).get("Labels") != {LABEL: POLICY, LABEL + ".job": job}
            ):
                raise SandboxError()
            if value.get("State", {}).get("Running"):
                self.commands.capture(["container", "kill", identifier])
                confirmed = self._document(["container", "inspect", identifier])
                if (
                    confirmed.get("Id") != identifier
                    or confirmed.get("Image") != self.image
                    or confirmed.get("Name") != "/" + name
                    or confirmed.get("Config", {}).get("Labels")
                    != {LABEL: POLICY, LABEL + ".job": job}
                    or confirmed.get("State", {}).get("Running")
                ):
                    raise SandboxError()
            self.commands.capture(["container", "rm", identifier])
        except SandboxError:
            self.unhealthy = True
            raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN") from None

    def recover(self) -> None:
        for path in self.state_directory.glob("*.json"):
            try:
                if (
                    path.is_symlink()
                    or path.stat().st_uid != os.getuid()
                    or path.stat().st_mode & 0o077
                ):
                    raise ValueError
                record = decode_json(path.read_bytes(), 4096, "SANDBOX_POLICY_INVALID")
                if (
                    not isinstance(record, dict)
                    or set(record) != {"job", "name", "image", "identifier"}
                    or record["image"] != self.image
                    or re.fullmatch(r"[0-9a-f]{32}", record["job"]) is None
                    or record["name"] != "cfa-python-" + record["job"]
                ):
                    raise ValueError
                identifier = record["identifier"]
                if identifier is None:
                    # A lost create response cannot safely be assumed not created.
                    matches = self._document(["container", "inspect", record["name"]])
                    identifier = matches.get("Id")
                if not isinstance(identifier, str) or CONTAINER.fullmatch(identifier) is None:
                    raise ValueError
                self._cleanup(identifier, record["name"], record["job"])
                path.unlink()
            except (SandboxError, OSError, ValueError, TypeError):
                self.unhealthy = True
                raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN") from None

    def _container(
        self, payload: bytes, seconds: float, cancelled: Callable[[], bool] | None = None
    ) -> Any:
        if self.unhealthy:
            raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN")
        self._image()
        job = uuid4().hex
        name = "cfa-python-" + job
        journal = self.state_directory / (job + ".json")
        record: dict[str, Any] = {"job": job, "name": name, "image": self.image, "identifier": None}
        with journal.open("x", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        identifier = None
        try:
            arguments = [
                "container",
                "create",
                "--pull=never",
                "--name",
                name,
                "--label",
                LABEL + "=" + POLICY,
                "--label",
                LABEL + ".job=" + job,
                "--user",
                "10001:10001",
                "--read-only",
                "--network",
                "none",
                "--ipc",
                "none",
                "--cgroupns",
                "private",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges=true",
                "--memory",
                str(MEMORY),
                "--memory-swap",
                str(MEMORY),
                "--cpus",
                "1",
                "--pids-limit",
                str(PIDS),
                "--ulimit",
                "nofile=64:64",
                "--ulimit",
                "core=0:0",
                "--restart",
                "no",
                "--log-driver",
                "none",
                "--no-healthcheck",
                "--interactive",
                self.image,
            ]
            identifier = self.commands.capture(arguments).decode("ascii").strip()
            if CONTAINER.fullmatch(identifier) is None:
                identifier = None
                raise SandboxError()
            record["identifier"] = identifier
            with journal.open("w", encoding="utf-8") as stream:
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            self._inspect(identifier, name, job)
            raw = self.commands.attached(
                ["container", "start", "--attach", "--interactive", identifier],
                payload,
                timeout_seconds=seconds,
                cancelled=cancelled,
            )
            state = self._inspect(identifier, name, job).get("State", {})
            if (
                state.get("Running") is not False
                or state.get("ExitCode") != 0
                or state.get("OOMKilled") is not False
            ):
                raise SandboxError("SANDBOX_EXECUTION_FAILED")
            reply = decode_json(raw, MAX_OUTPUT_BYTES + 1024, "SANDBOX_OUTPUT_INVALID")
            if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                raise SandboxError("SANDBOX_OUTPUT_INVALID")
            if reply["ok"] and set(reply) == {"ok", "result"}:
                encode_json(reply["result"], MAX_OUTPUT_BYTES, "SANDBOX_OUTPUT_LIMIT")
                return reply["result"]
            if (
                not reply["ok"]
                and set(reply) == {"ok", "code"}
                and reply["code"]
                in {"SANDBOX_EXECUTION_FAILED", "SANDBOX_OUTPUT_LIMIT", "SANDBOX_OUTPUT_INVALID"}
            ):
                raise SandboxError(reply["code"])
            raise SandboxError("SANDBOX_OUTPUT_INVALID")
        finally:
            if identifier is not None:
                self._cleanup(identifier, name, job)
                journal.unlink()
            else:
                self.unhealthy = True

    def ready(self) -> None:
        if self.unhealthy:
            raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN")
        if self.ready_checked:
            return
        self.recover()
        info = self._document(["info", "--format", "{{json .}}"])
        security = info.get("SecurityOptions", [])
        if (
            info.get("OSType") != "linux"
            or info.get("CgroupVersion") != "2"
            or info.get("CgroupDriver") in (None, "none", "")
            or any(
                info.get(field) is not True
                for field in ("MemoryLimit", "SwapLimit", "PidsLimit", "CpuCfsQuota")
            )
            or not isinstance(security, list)
            or not any(
                isinstance(item, str) and "seccomp" in item and "unconfined" not in item
                for item in security
            )
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        # The trusted startup probe includes Docker Desktop cold-start latency.
        probe = self._container(b'{"operation":"probe"}', 30)
        if (
            not isinstance(probe, dict)
            or probe.get("uid") != 10001
            or probe.get("nnp") != "1"
            or probe.get("seccomp") != "2"
            or probe.get("caps") != "0000000000000000"
            or probe.get("root_read_only") is not True
            or not network_is_isolated(probe)
            or probe.get("cgroups", {}).get("memory.max") != str(MEMORY)
            or probe.get("cgroups", {}).get("pids.max") != str(PIDS)
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        try:
            quota, period = probe["cgroups"]["cpu.max"].split()
            if int(quota) <= 0 or int(period) <= 0 or int(quota) != int(period):
                raise ValueError
        except (KeyError, AttributeError, ValueError, TypeError):
            raise SandboxError("SANDBOX_POLICY_INVALID") from None
        self.ready_checked = True

    def execute(
        self,
        source: str,
        inputs: Any,
        *,
        timeout_seconds: float = 10,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any:
        seconds = timeout_value(timeout_seconds)
        if source_issues(source):
            raise SandboxError("SANDBOX_SOURCE_INVALID")
        encode_json(inputs, MAX_INPUT_BYTES, "SANDBOX_INPUT_INVALID")
        self.ready()
        return self._container(
            encode_json(
                {"operation": "execute", "source": source, "inputs": inputs},
                MAX_FRAME_BYTES,
                "SANDBOX_INPUT_INVALID",
            ),
            seconds,
            cancelled,
        )
