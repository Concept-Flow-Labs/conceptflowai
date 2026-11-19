"""Bounded host-loopback listeners over owned Docker-exec stdio, no publication."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import selectors
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from browser_tcp_relay import pump

LABEL = "io.conceptflowai.browser-fixture"
TARGET_PORTS = {"postgres": 5432, "redis": 56379, "silo": 9000}
MAX_CONNECTIONS = 16
MAX_LIFETIME_SECONDS = 7200
HELPER_SOURCE = Path(__file__).with_name("browser_tcp_relay.py").read_text()
HELPER_SHA256 = hashlib.sha256(HELPER_SOURCE.encode()).hexdigest()


class RelayError(RuntimeError):
    """Fixed diagnostic only; payloads/provider/CLI responses never leave relay."""


def connection_command(
    config: dict[str, Any], identifier: str, port: int
) -> tuple[list[str], dict[str, str]]:
    if (
        re.fullmatch(r"[0-9a-f]{32}", identifier) is None
        or port not in TARGET_PORTS.values()
        or not isinstance(config.get("docker_binary"), str)
        or not Path(config["docker_binary"]).is_absolute()
        or not isinstance(config.get("docker_host"), str)
        or not config["docker_host"].startswith("unix:///")
        or any(char in config["docker_host"] for char in "\n\r\x00")
        or re.fullmatch(r"[0-9a-f]{64}", config.get("container_id", "")) is None
        or re.fullmatch(r"[0-9a-f]{64}", config.get("namespace_owner_id", "")) is None
        or re.fullmatch(r"sha256:[0-9a-f]{64}", config.get("image_id", "")) is None
        or config.get("helper_sha256") != HELPER_SHA256
    ):
        raise RelayError("BROWSER_RELAY_SCOPE_INVALID")
    environment = {"PATH": os.defpath, "DOCKER_HOST": config["docker_host"]}
    try:
        result = subprocess.run(
            [config["docker_binary"], "container", "inspect", config["container_id"]],
            capture_output=True,
            timeout=5,
            check=False,
            env=environment,
        )
        if result.returncode or len(result.stdout) > 65_536:
            raise RelayError("BROWSER_RELAY_OWNERSHIP_UNAVAILABLE")
        values = json.loads(result.stdout)
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            raise RelayError("BROWSER_RELAY_OWNERSHIP_INVALID")
        document = values[0]
        labels = document.get("Config", {}).get("Labels", {})
        host = document.get("HostConfig", {})
        if (
            document.get("Id") != config["container_id"]
            or document.get("Image") != config["image_id"]
            or document.get("Name") != f"/cfa-browser-{identifier}-relay"
            or labels.get(LABEL) != identifier
            or labels.get(LABEL + ".role") != "relay"
            or host.get("NetworkMode") != "container:" + config["namespace_owner_id"]
            or host.get("PortBindings")
            or host.get("PublishAllPorts")
            or host.get("Privileged")
            or host.get("Binds")
            or document.get("Mounts")
            or host.get("ReadonlyRootfs") is not True
            or "ALL" not in (host.get("CapDrop") or [])
            or document.get("State", {}).get("Running") is not True
        ):
            raise RelayError("BROWSER_RELAY_OWNERSHIP_INVALID")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        raise RelayError("BROWSER_RELAY_OWNERSHIP_UNAVAILABLE") from None
    return [
        config["docker_binary"],
        "container",
        "exec",
        "--interactive",
        "--env",
        "CFA_BROWSER_FIXTURE_ID=" + identifier,
        config["container_id"],
        "python",
        "-u",
        "-c",
        HELPER_SOURCE,
        "--port",
        str(port),
        "--run-id",
        identifier,
    ], environment


def run_host_relay(
    config: dict[str, Any],
    identifier: str,
    listeners: dict[str, socket.socket],
    ready: Callable[[], None],
) -> None:
    validate_listeners(listeners)
    connection_command(config, identifier, 5432)  # ownership before admitting any client
    stopping = threading.Event()
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def forward(client: socket.socket, port: int) -> None:
        process: subprocess.Popen[bytes] | None = None
        try:
            command, environment = connection_command(config, identifier, port)
            process = subprocess.Popen(
                command,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            assert process.stdout is not None and process.stdin is not None
            pump(
                client,
                process.stdout.fileno(),
                process.stdin.fileno(),
                should_stop=stopping.is_set,
                close_writer=process.stdin.close,
            )
        except (Exception, KeyboardInterrupt):
            # The peer sees a closed transport. No bytes or diagnostic body are logged.
            pass
        finally:
            try:
                client.close()
                if process is not None:
                    for pipe in (process.stdin, process.stdout):
                        if pipe is not None:
                            with contextlib.suppress(OSError):
                                pipe.close()
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=3)
            finally:
                slots.release()

    started = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=MAX_CONNECTIONS, thread_name_prefix="fixture-relay")
    try:
        with selectors.DefaultSelector() as selector:
            for name, listener in listeners.items():
                listener.setblocking(False)
                selector.register(listener, selectors.EVENT_READ, name)
            ready()
            while time.monotonic() - started < MAX_LIFETIME_SECONDS:
                for key, _ in selector.select(1):
                    try:
                        client, _ = key.fileobj.accept()
                    except BlockingIOError:
                        continue
                    if slots.acquire(blocking=False):
                        executor.submit(forward, client, TARGET_PORTS[key.data])
                    else:
                        client.close()
    finally:
        stopping.set()
        for listener in listeners.values():
            listener.close()
        executor.shutdown(wait=True, cancel_futures=True)


def validate_listeners(listeners: dict[str, socket.socket]) -> None:
    if set(listeners) != set(TARGET_PORTS):
        raise RelayError("BROWSER_RELAY_LISTENER_INVALID")
    try:
        for listener in listeners.values():
            address = listener.getsockname()
            if (
                listener.family != socket.AF_INET
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                or address[0] != "127.0.0.1"
                or not 1 <= address[1] <= 65535
            ):
                raise RelayError("BROWSER_RELAY_LISTENER_INVALID")
            # SO_ACCEPTCONN is unavailable on macOS. Re-listening the inherited,
            # already bound TCP socket keeps its exact endpoint and backlog.
            listener.listen(MAX_CONNECTIONS)
    except OSError:
        raise RelayError("BROWSER_RELAY_LISTENER_INVALID") from None
