"""Local capability-authenticated broker; its Docker authority is a trusted boundary.

Run separately from API/runtime identities. Same-UID processes are not an OS
isolation boundary. This local profile is not production sandbox certification.
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import os
import secrets
import select
import socket
import socketserver
import stat
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from conceptflowai.sandbox.client import capability_path, receive_frame, send_frame
from conceptflowai.sandbox.contract import MAX_FRAME_BYTES, decode_json
from conceptflowai.sandbox.docker import POLICY, DockerCommands, DockerRunner
from conceptflowai.sandbox.errors import SandboxError


class SandboxRunner(Protocol):
    image: str

    def ready(self) -> None: ...
    def execute(
        self,
        source: str,
        inputs: Any,
        *,
        timeout_seconds: float = 10,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any: ...


class SandboxServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 8

    def __init__(self, path: Path, runner: SandboxRunner, *, policy_version: str = POLICY) -> None:
        self.runner = runner
        self.policy_version = policy_version
        self.execution_lock = threading.Lock()
        self.requests = threading.BoundedSemaphore(8)
        self.closing = threading.Event()
        self.socket_path = path.absolute()
        self.token_path = capability_path(self.socket_path)
        parent = self.socket_path.parent
        if (
            parent.is_symlink()
            or not parent.is_dir()
            or parent.stat().st_uid != os.getuid()
            or stat.S_IMODE(parent.stat().st_mode) != 0o700
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        if (
            self.socket_path.exists()
            or self.socket_path.is_symlink()
            or self.token_path.exists()
            or self.token_path.is_symlink()
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.capability = secrets.token_hex(32)
        self._created_token = False
        self._bound_socket = False
        try:
            descriptor = os.open(
                self.token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(self.capability)
            self._created_token = True
            super().__init__(str(self.socket_path), SandboxHandler, bind_and_activate=False)
            self.server_bind()
            self._bound_socket = True
            self.socket_path.chmod(0o600)
            self.server_activate()
        except (OSError, ValueError):
            if self._created_token:
                self.token_path.unlink(missing_ok=True)
            if self._bound_socket:
                self.socket_path.unlink(missing_ok=True)
            raise SandboxError() from None

    def server_close(self) -> None:
        self.closing.set()
        super().server_close()
        if self._bound_socket:
            self.socket_path.unlink(missing_ok=True)
        if self._created_token:
            self.token_path.unlink(missing_ok=True)

    def dispatch(self, request: Any, connection: socket.socket) -> dict[str, Any]:
        if (
            not isinstance(request, dict)
            or request.get("version") != 1
            or not isinstance(request.get("capability"), str)
            or not hmac.compare_digest(request["capability"], self.capability)
        ):
            raise SandboxError("SANDBOX_REQUEST_INVALID")
        operation = request.get("operation")
        expected = {"version", "operation", "capability"}
        if operation == "execute":
            expected |= {"source", "inputs", "timeout_seconds", "expected_image_digest"}
            if request.get("expected_policy_version", POLICY) != self.policy_version:
                raise SandboxError("SANDBOX_POLICY_INVALID")
            if "expected_policy_version" in request:
                expected.add("expected_policy_version")
        if operation not in {"execute", "readiness"} or set(request) != expected:
            raise SandboxError("SANDBOX_REQUEST_INVALID")
        if operation == "execute" and request["expected_image_digest"] != self.runner.image:
            raise SandboxError("SANDBOX_POLICY_INVALID")

        def disconnected() -> bool:
            if self.closing.is_set():
                return True
            try:
                return bool(select.select([connection], [], [], 0)[0])
            except (OSError, ValueError):
                return True

        # One bounded code container at a time; API admission owns tenant quotas.
        while not self.execution_lock.acquire(timeout=0.05):
            if disconnected():
                raise SandboxError("SANDBOX_CANCELLED")
        try:
            if disconnected():
                raise SandboxError("SANDBOX_CANCELLED")
            if operation == "readiness":
                self.runner.ready()
                result: Any = {
                    "ready": True,
                    "image_digest": self.runner.image,
                    "policy_version": self.policy_version,
                }
            else:
                result = self.runner.execute(
                    request["source"],
                    request["inputs"],
                    timeout_seconds=request["timeout_seconds"],
                    cancelled=disconnected,
                )
            return {
                "ok": True,
                "result": result,
                "image_digest": self.runner.image,
                "policy_version": self.policy_version,
            }
        finally:
            self.execution_lock.release()


class SandboxHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = self.server
        if not isinstance(server, SandboxServer) or not server.requests.acquire(blocking=False):
            return
        try:
            self.request.settimeout(2)
            request = decode_json(
                receive_frame(self.request, time.monotonic() + 2),
                MAX_FRAME_BYTES,
                "SANDBOX_REQUEST_INVALID",
            )
            reply = server.dispatch(request, self.request)
        except SandboxError as error:
            reply = {"ok": False, "code": error.code}
        except Exception:
            reply = {"ok": False, "code": "SANDBOX_UNAVAILABLE"}
        finally:
            server.requests.release()
        with contextlib.suppress(OSError, SandboxError):
            self.request.settimeout(2)
            send_frame(self.request, reply)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the separate local Python sandbox broker.")
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--docker-host", default="unix:///var/run/docker.sock")
    parser.add_argument("--docker", default="/usr/local/bin/docker")
    arguments = parser.parse_args(argv)
    # The broker never loads any application env file. Remove ambient credentials
    # before creating engine clients; the code container receives only image env.
    os.environ.clear()
    commands: DockerCommands | None = None
    try:
        commands = DockerCommands(arguments.docker_host, arguments.docker)
        runner = DockerRunner(
            arguments.image, commands, arguments.socket.absolute().parent / "jobs"
        )
        runner.ready()
        with (
            SandboxServer(arguments.socket, runner) as server,
            contextlib.suppress(KeyboardInterrupt),
        ):
            server.serve_forever(poll_interval=0.05)
        return 0
    except Exception:
        print("The isolated Python broker could not start safely.", file=sys.stderr)
        return 1
    finally:
        if commands is not None:
            commands.close()


if __name__ == "__main__":
    raise SystemExit(main())
