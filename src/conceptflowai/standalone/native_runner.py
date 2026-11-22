"""Trusted stdlib-only entrypoint supplied to an OS-confined Python process.

This module is sent as trusted bootstrap source, not imported from the host by
workflow code. OS confinement is provided and probed by the parent runner.
"""

import ast
import errno
import json
import math
import os
import resource
import signal
import socket
import sys
import threading
import time
from typing import Any

MAX_REQUEST = 1_048_576
MAX_RESULT = 262_144


def bounded(value: Any, depth: int = 0, budget: list[int] | None = None) -> None:
    remaining = budget if budget is not None else [10_000]
    remaining[0] -= 1
    if depth > 32 or remaining[0] < 0:
        raise ValueError
    if value is None or type(value) is bool:
        return
    if type(value) is int and abs(value) <= 9_007_199_254_740_991:
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is str:
        value.encode("utf-8")
        return
    if type(value) is list:
        for item in value:
            bounded(item, depth + 1, remaining)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for key, item in value.items():
            key.encode("utf-8")
            bounded(item, depth + 1, remaining)
        return
    raise ValueError


def limits(seconds: float) -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    cpu = max(1, math.ceil(seconds))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    # Kernel fork denial is independently required by the readiness probe.
    resource.setrlimit(resource.RLIMIT_NPROC, (1, 1))


def watch_parent(parent: int) -> None:
    def watch() -> None:
        while True:
            if os.getppid() != parent:
                os.kill(os.getpid(), signal.SIGKILL)
            time.sleep(0.1)

    threading.Thread(target=watch, daemon=True).start()


def probe(marker: str) -> dict[str, bool]:
    result = {
        "read_denied": False,
        "write_denied": False,
        "network_denied": False,
        "fork_denied": False,
        "environment_clean": set(os.environ) <= {"PATH", "LANG"},
    }
    for name, mode in (("read_denied", "rb"), ("write_denied", "wb")):
        try:
            with open(marker, mode):
                pass
        except OSError as error:
            result[name] = error.errno in {errno.EACCES, errno.EPERM, errno.ENOENT, errno.EROFS}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.2)
            connection.connect(("127.0.0.1", 9))
    except OSError as error:
        result["network_denied"] = error.errno in {errno.EACCES, errno.EPERM, errno.ENETUNREACH}
    try:
        identifier = os.fork()
    except OSError as error:
        result["fork_denied"] = error.errno in {errno.EACCES, errno.EPERM, errno.EAGAIN}
    else:
        if identifier == 0:
            os._exit(0)
        os.waitpid(identifier, 0)
    return result


def main() -> None:
    original = os.dup(1)
    reply: dict[str, Any] = {"ok": False, "code": "SANDBOX_EXECUTION_FAILED"}
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise ValueError
        request = json.loads(raw)
        watch_parent(request["parent_pid"])
        limits(request["timeout_seconds"])
        if request["operation"] == "probe":
            reply = {"ok": True, "result": probe(request["marker"])}
        elif request["operation"] == "execute":
            # Only explicitly approved installed dependencies are placed on path.
            sys.path.extend(request["package_paths"])
            with open(os.devnull, "w") as sink:
                os.dup2(sink.fileno(), 1)
                os.dup2(sink.fileno(), 2)
            scope: dict[str, Any] = {"__name__": "__python_function__"}
            tree = ast.parse(request["source"], "<python-function>")
            entry = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == "main"
            )
            args = entry.args
            keyword_inputs = not (
                [arg.arg for arg in args.posonlyargs + args.args] == ["inputs"]
                and not (args.kwarg or args.kwonlyargs or args.defaults)
            )
            exec(compile(tree, "<python-function>", "exec"), scope)
            value = (
                scope["main"](**request["inputs"])
                if keyword_inputs
                else scope["main"](request["inputs"])
            )
            bounded(value)
            encoded = json.dumps(
                value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
            reply = (
                {"ok": True, "result": value}
                if len(encoded) <= MAX_RESULT
                else {"ok": False, "code": "SANDBOX_OUTPUT_LIMIT"}
            )
    except BaseException:
        pass
    try:
        encoded = json.dumps(
            reply, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        with os.fdopen(original, "wb", closefd=True) as output:
            output.write(encoded)
    except BaseException:
        pass


if __name__ == "__main__":
    main()
