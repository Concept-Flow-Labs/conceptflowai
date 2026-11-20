"""Bounded Unix-socket client; no Docker or application credentials are loaded."""

from __future__ import annotations

import os
import re
import select
import socket
import stat
import struct
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from conceptflowai.sandbox.contract import (
    MAX_FRAME_BYTES,
    MAX_INPUT_BYTES,
    decode_json,
    encode_json,
    source_issues,
    timeout_value,
)
from conceptflowai.sandbox.errors import SandboxError


def capability_path(path: Path) -> Path:
    return path.with_name(path.name + ".capability")


def read_capability(path: Path) -> str:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError
            data = stream.read(129)
        token = data.decode("ascii")
        if len(token) != 64 or any(character not in "0123456789abcdef" for character in token):
            raise ValueError
        return token
    except (OSError, ValueError, UnicodeError):
        raise SandboxError() from None


def receive_frame(
    connection: socket.socket, deadline: float, cancelled: Callable[[], bool] | None = None
) -> bytes:
    def receive(count: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < count:
            if cancelled and cancelled():
                raise SandboxError("SANDBOX_CANCELLED")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SandboxError("SANDBOX_TIMEOUT")
            if not select.select([connection], [], [], min(0.05, remaining))[0]:
                continue
            chunk = connection.recv(count - len(chunks))
            if not chunk:
                raise SandboxError()
            chunks.extend(chunk)
        return bytes(chunks)

    size = struct.unpack("!I", receive(4))[0]
    if not 0 < size <= MAX_FRAME_BYTES:
        raise SandboxError("SANDBOX_REQUEST_INVALID")
    return receive(size)


def send_frame(connection: socket.socket, value: Any) -> None:
    data = encode_json(value, MAX_FRAME_BYTES, "SANDBOX_REQUEST_INVALID")
    connection.sendall(struct.pack("!I", len(data)) + data)


class SandboxClient:
    def __init__(
        self,
        socket_path: str | Path,
        *,
        expected_image_digest: str | None = None,
        expected_policy_version: str = "python-function-v1",
    ) -> None:
        self.socket_path = Path(socket_path)
        if (
            expected_image_digest is not None
            and re.fullmatch(r"sha256:[0-9a-f]{64}", expected_image_digest) is None
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        if expected_policy_version not in {"python-function-v1", "python-native-local-v1"}:
            raise SandboxError("SANDBOX_POLICY_INVALID")
        self.expected_policy_version = expected_policy_version
        self.expected_image_digest = expected_image_digest

    def _request(
        self, body: dict[str, Any], timeout: float, cancelled: Callable[[], bool] | None = None
    ) -> Any:
        token = read_capability(capability_path(self.socket_path))
        request = {"version": 1, "capability": token, **body}
        try:
            info = self.socket_path.lstat()
            if (
                not stat.S_ISSOCK(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise SandboxError()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(2)
                connection.connect(str(self.socket_path))
                send_frame(connection, request)
                connection.settimeout(None)
                reply = decode_json(
                    receive_frame(connection, time.monotonic() + timeout + 15, cancelled),
                    MAX_FRAME_BYTES,
                    "SANDBOX_OUTPUT_INVALID",
                )
            if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                raise SandboxError("SANDBOX_OUTPUT_INVALID")
            if reply["ok"] and set(reply) == {"ok", "result", "image_digest", "policy_version"}:
                image = reply["image_digest"]
                if (
                    not isinstance(image, str)
                    or re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None
                    or reply["policy_version"] != self.expected_policy_version
                    or self.expected_image_digest is not None
                    and image != self.expected_image_digest
                ):
                    raise SandboxError("SANDBOX_POLICY_INVALID")
                self.expected_image_digest = image
                return reply["result"]
            if not reply["ok"] and set(reply) == {"ok", "code"}:
                raise SandboxError(
                    reply["code"] if isinstance(reply["code"], str) else "SANDBOX_UNAVAILABLE"
                )
            raise SandboxError("SANDBOX_OUTPUT_INVALID")
        except (OSError, ValueError, OverflowError):
            raise SandboxError() from None

    def readiness(self) -> dict[str, Any]:
        result = self._request({"operation": "readiness"}, 10)
        if (
            not isinstance(result, dict)
            or set(result) != {"ready", "image_digest", "policy_version"}
            or result["ready"] is not True
            or result["image_digest"] != self.expected_image_digest
            or result["policy_version"] != self.expected_policy_version
        ):
            raise SandboxError("SANDBOX_POLICY_INVALID")
        return result

    def execute(
        self,
        source: str,
        inputs: Any,
        *,
        timeout_seconds: float = 10,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any:
        timeout = timeout_value(timeout_seconds)
        if source_issues(source):
            raise SandboxError("SANDBOX_SOURCE_INVALID")
        encode_json(inputs, MAX_INPUT_BYTES, "SANDBOX_INPUT_INVALID")
        if self.expected_image_digest is None:
            self.readiness()
        return self._request(
            {
                "operation": "execute",
                "source": source,
                "inputs": inputs,
                "timeout_seconds": timeout,
                "expected_image_digest": self.expected_image_digest,
                **(
                    {"expected_policy_version": self.expected_policy_version}
                    if self.expected_policy_version != "python-function-v1"
                    else {}
                ),
            },
            timeout,
            cancelled,
        )
