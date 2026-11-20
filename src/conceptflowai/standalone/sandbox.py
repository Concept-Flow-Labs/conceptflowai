"""Fail-closed native local Python policy, separate from the Docker policy.

Seatbelt/bubblewrap supply filesystem, network and process confinement. RSS is
monitored by the trusted parent; this is not a cgroup hard-memory guarantee.
No unrestricted subprocess fallback exists on unsupported hosts.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import json
import os
import platform
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from conceptflowai.sandbox.broker import SandboxServer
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

POLICY = "python-native-local-v1"
MEMORY_BYTES = 268_435_456
MAX_NATIVE_THREADS = 16
_BOOTSTRAP = Path(__file__).with_name("native_runner.py")
_MAC_POLICY = """(version 1)
(deny default)
(allow process-exec (literal (param "PYTHON")))
(allow file-read-metadata)
(allow file-read* (literal "/") (subpath "/System/Library")
    (subpath "/usr/lib") (subpath (param "RUNTIME")) (literal (param "PYTHON"))
    (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))
(deny file-read* (subpath (param "SITE")))
(allow file-write-data (literal "/dev/null"))
"""


def _private_directory(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts:
        raise SandboxError("SANDBOX_POLICY_INVALID")
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise SandboxError("SANDBOX_POLICY_INVALID")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise SandboxError("SANDBOX_POLICY_INVALID")
    return path


def _hash_tree(digest: Any, root: Path, label: str) -> None:
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(
            part in {"site-packages", "__pycache__"} or part.startswith(".")
            for part in relative.parts
        ):
            continue
        if path.is_symlink():
            # Runtime binary symlinks are resolved separately; package code must
            # not quietly point outside its explicitly reviewed readonly root.
            continue
        if path.is_file() and path.suffix in {".py", ".so", ".dylib", ".zip"}:
            digest.update((label + "/" + str(relative)).encode() + b"\0")
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(131072), b""):
                    digest.update(chunk)


class NativeRunner:
    def __init__(self, state_directory: Path, *, package_paths: tuple[Path, ...] = ()) -> None:
        self.system = platform.system()
        if self.system not in {"Darwin", "Linux"} or os.getuid() == 0:
            raise SandboxError("SANDBOX_NATIVE_UNAVAILABLE")
        self.state_directory = _private_directory(state_directory)
        self.runtime = Path(sys.base_prefix).resolve()
        self.stdlib = Path(sysconfig.get_path("stdlib")).resolve()
        executable = Path(sys.executable).resolve()
        framework = self.runtime / "Resources/Python.app/Contents/MacOS/Python"
        self.executable = (
            framework if self.system == "Darwin" and framework.is_file() else executable
        )
        self.package_paths = tuple(path.resolve() for path in package_paths)
        if any(
            path.name not in {"site-packages", "dist-packages"} or not path.is_dir()
            for path in self.package_paths
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        if any(path.is_symlink() for root in self.package_paths for path in root.rglob("*")):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        if any(path.is_relative_to(self.stdlib / "site-packages") for path in self.package_paths):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.read_roots = (self.runtime, *self.package_paths)
        if any(self.state_directory.is_relative_to(path) for path in self.read_roots):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.helper = (
            Path("/usr/bin/sandbox-exec")
            if self.system == "Darwin"
            else Path(shutil.which("bwrap") or "/unavailable/bwrap")
        )
        if (
            not self.helper.is_file()
            or self.helper.is_symlink()
            or not os.access(self.helper, os.X_OK)
        ):
            raise SandboxError("SANDBOX_NATIVE_UNAVAILABLE")
        self._fingerprint = self._digest()
        self.image = "sha256:" + self._fingerprint
        self.ready_checked = False
        self.unhealthy = False

    def _digest(self) -> str:
        digest = hashlib.sha256()
        metadata = {
            "policy": POLICY,
            "python": sys.version,
            "system": self.system,
            "os": platform.version(),
            "machine": platform.machine(),
            "runtime": str(self.runtime),
            "executable": str(self.executable),
            "packages": [str(path) for path in self.package_paths],
            "rss_limit": MEMORY_BYTES,
            "thread_limit": MAX_NATIVE_THREADS,
            "psutil": importlib.metadata.version("psutil"),
            "mac_policy": _MAC_POLICY,
        }
        digest.update(json.dumps(metadata, sort_keys=True).encode())
        package = Path(__file__).resolve().parents[1]
        helpers = tuple(
            package / "sandbox" / name
            for name in ("broker.py", "client.py", "contract.py", "errors.py")
        )
        for path in (Path(__file__), _BOOTSTRAP, self.helper, self.executable, *helpers):
            digest.update(path.name.encode() + b"\0" + path.read_bytes())
        _hash_tree(digest, self.stdlib, "stdlib")
        for index, path in enumerate(self.package_paths):
            _hash_tree(digest, path, "packages/" + str(index))
        return digest.hexdigest()

    def _command(self) -> list[str]:
        bootstrap = [str(self.executable), "-I", "-S", "-B", "-u", "-c", _BOOTSTRAP.read_text()]
        if self.system == "Darwin":
            if self.package_paths:
                # Each reviewed dependency root is readonly. No home/config/data
                # root is implicitly added to the generated-code filesystem.
                extra = "\n".join(
                    '(allow file-read* (subpath (param "PACKAGE' + str(i) + '")))'
                    for i in range(len(self.package_paths))
                )
            else:
                extra = ""
            command = [
                str(self.helper),
                "-p",
                _MAC_POLICY + extra,
                "-D",
                "PYTHON=" + str(self.executable),
                "-D",
                "RUNTIME=" + str(self.runtime),
                "-D",
                "SITE=" + str(self.stdlib / "site-packages"),
            ]
            for index, path in enumerate(self.package_paths):
                command.extend(["-D", f"PACKAGE{index}={path}"])
            return command + bootstrap
        command = [
            str(self.helper),
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/bin:/bin",
            "--setenv",
            "LANG",
            "C.UTF-8",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
        ]
        roots = [self.runtime, *self.package_paths, Path("/usr/lib"), Path("/lib"), Path("/lib64")]
        for path in dict.fromkeys(roots):
            if path.exists():
                command.extend(["--ro-bind", str(path), str(path)])
        global_packages = self.stdlib / "site-packages"
        if global_packages.is_dir():
            command.extend(["--tmpfs", str(global_packages)])
        command.extend(["--dir", "/tmp", "--chdir", "/tmp", "--remount-ro", "/", "--"])
        return command + bootstrap

    def recover(self) -> None:
        for path in self.state_directory.glob("job-*.json"):
            try:
                info = path.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_nlink != 1
                    or info.st_size > 4096
                ):
                    raise ValueError
                record = decode_json(path.read_bytes(), 4096, "SANDBOX_POLICY_INVALID")
                if (
                    not isinstance(record, dict)
                    or set(record) != {"pid", "created", "image"}
                    or type(record["pid"]) is not int
                    or record["pid"] <= 1
                    or type(record["created"]) not in {float, int}
                    or record["image"] != self.image
                ):
                    raise ValueError
                try:
                    process = psutil.Process(record["pid"])
                except psutil.NoSuchProcess:
                    path.unlink()
                    continue
                if (
                    process.create_time() != record["created"]
                    or process.uids().real != os.getuid()
                    or os.getpgid(process.pid) != process.pid
                ):
                    raise ValueError
                os.killpg(process.pid, signal.SIGKILL)
                with contextlib.suppress(psutil.NoSuchProcess):
                    process.wait(timeout=2)
                if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                    raise ValueError
                path.unlink()
            except (OSError, ValueError, psutil.Error, SandboxError):
                self.unhealthy = True
                raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN") from None

    def _recover_probe_marker(self) -> None:
        marker = self.state_directory / "confinement-marker"
        if not marker.exists() and not marker.is_symlink():
            return
        try:
            info = marker.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or info.st_size != len(b"synthetic-native-probe")
                or marker.read_bytes() != b"synthetic-native-probe"
            ):
                raise ValueError
            marker.unlink()
        except (OSError, ValueError):
            self.unhealthy = True
            raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN") from None

    def _run(
        self, request: dict[str, Any], seconds: float, cancelled: Callable[[], bool] | None = None
    ) -> Any:
        if self.unhealthy:
            raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN")
        process: subprocess.Popen[bytes] | None = None
        journal: Path | None = None
        try:
            payload = encode_json(
                request | {"parent_pid": os.getpid(), "timeout_seconds": seconds},
                MAX_FRAME_BYTES,
                "SANDBOX_INPUT_INVALID",
            )
            with tempfile.TemporaryDirectory(
                prefix="native-", dir=self.state_directory
            ) as directory:
                process = subprocess.Popen(
                    self._command(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                    cwd=directory,
                    close_fds=True,
                    start_new_session=True,
                )
                child = psutil.Process(process.pid)
                record = {"pid": process.pid, "created": child.create_time(), "image": self.image}
                candidate = self.state_directory / ("job-" + str(process.pid) + ".json")
                descriptor = os.open(
                    candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                )
                journal = candidate
                with os.fdopen(descriptor, "w") as journal_stream:
                    os.fchmod(journal_stream.fileno(), 0o600)
                    journal_stream.write(json.dumps(record))
                    journal_stream.flush()
                    os.fsync(journal_stream.fileno())
                assert process.stdin and process.stdout and process.stderr
                output = bytearray()
                error_count = offset = 0
                deadline = time.monotonic() + seconds
                streams = {
                    "input": process.stdin,
                    "output": process.stdout,
                    "error": process.stderr,
                }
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
                        try:
                            descendants = child.children(recursive=True)
                            if (
                                len(descendants) > 3
                                or sum(p.num_threads() for p in [child, *descendants])
                                > MAX_NATIVE_THREADS
                                or sum(p.memory_info().rss for p in [child, *descendants])
                                > MEMORY_BYTES
                            ):
                                raise SandboxError("SANDBOX_RESOURCE_LIMIT")
                        except (psutil.NoSuchProcess, psutil.ZombieProcess):
                            pass
                        for key, _ in selector.select(0.05):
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
                                if len(output) > MAX_OUTPUT_BYTES + 1024:
                                    raise SandboxError("SANDBOX_OUTPUT_LIMIT")
                            else:
                                error_count += len(chunk)
                                if error_count > 16384:
                                    raise SandboxError("SANDBOX_OUTPUT_LIMIT")
                if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                    raise SandboxError("SANDBOX_EXECUTION_FAILED")
                reply = decode_json(
                    bytes(output), MAX_OUTPUT_BYTES + 1024, "SANDBOX_OUTPUT_INVALID"
                )
                if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                    raise SandboxError("SANDBOX_OUTPUT_INVALID")
                if reply["ok"] and set(reply) == {"ok", "result"}:
                    encode_json(reply["result"], MAX_OUTPUT_BYTES, "SANDBOX_OUTPUT_LIMIT")
                    return reply["result"]
                if (
                    not reply["ok"]
                    and set(reply) == {"ok", "code"}
                    and reply["code"] in {"SANDBOX_EXECUTION_FAILED", "SANDBOX_OUTPUT_LIMIT"}
                ):
                    raise SandboxError(reply["code"])
                raise SandboxError("SANDBOX_OUTPUT_INVALID")
        except subprocess.TimeoutExpired:
            raise SandboxError("SANDBOX_TIMEOUT") from None
        except (OSError, ValueError, psutil.Error):
            raise SandboxError("SANDBOX_NATIVE_UNAVAILABLE") from None
        finally:
            if process is not None:
                if process.poll() is None:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.unhealthy = True
                    threading.Thread(target=process.wait, daemon=True).start()
                for remaining_stream in (process.stdin, process.stdout, process.stderr):
                    if remaining_stream and not remaining_stream.closed:
                        remaining_stream.close()
                if not self.unhealthy and journal is not None:
                    journal.unlink(missing_ok=True)

    def ready(self) -> None:
        if self.unhealthy:
            raise SandboxError("SANDBOX_CLEANUP_UNCERTAIN")
        try:
            if self._digest() != self._fingerprint:
                raise SandboxError("SANDBOX_POLICY_INVALID")
        except OSError:
            raise SandboxError("SANDBOX_POLICY_INVALID") from None
        if self.ready_checked:
            return
        self.recover()
        self._recover_probe_marker()
        marker = self.state_directory / "confinement-marker"
        created = False
        try:
            descriptor = os.open(
                marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            created = True
            with os.fdopen(descriptor, "w") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write("synthetic-native-probe")
            result = self._run({"operation": "probe", "marker": str(marker)}, 5)
            if (
                result
                != {
                    "read_denied": True,
                    "write_denied": True,
                    "network_denied": True,
                    "fork_denied": True,
                    "environment_clean": True,
                }
                or marker.read_text() != "synthetic-native-probe"
            ):
                raise SandboxError("SANDBOX_NATIVE_UNAVAILABLE")
            self.ready_checked = True
        except OSError:
            raise SandboxError("SANDBOX_NATIVE_UNAVAILABLE") from None
        finally:
            if created:
                marker.unlink(missing_ok=True)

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
        return self._run(
            {
                "operation": "execute",
                "source": source,
                "inputs": inputs,
                "package_paths": [str(p) for p in self.package_paths],
            },
            seconds,
            cancelled,
        )


class NativeSandboxServer(SandboxServer):
    def __init__(self, path: Path, runner: NativeRunner) -> None:
        super().__init__(path, runner, policy_version=POLICY)
