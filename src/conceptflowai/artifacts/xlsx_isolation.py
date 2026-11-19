"""Process limits for the trusted XLSX parser, with JSON/bytes-only IPC."""

from __future__ import annotations

import contextlib
import json
import math
import multiprocessing
import os
import resource
import sys
import threading
import time
from multiprocessing.connection import Connection
from typing import Any

import psutil

from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.process_safety import scrub_environment, silence_output, watch_parent

MAX_REPLY_BYTES = 33_554_432


def _child(connection: Connection, parent_pid: int) -> None:
    scrub_environment()
    silence_output()
    threading.Thread(target=watch_parent, args=(parent_pid,), daemon=True).start()
    try:
        request = json.loads(connection.recv_bytes(8192))
        limits = request["limits"]
        memory = limits["memory_bytes"]
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        cpu = max(1, math.ceil(limits["timeout_seconds"]) + 1)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        data = connection.recv_bytes(limits["max_bytes"])
        # Import the maintained parser only after removing service credentials.
        from conceptflowai.artifacts.xlsx_parser import parse

        result = parse(request["operation"], data, limits, request["options"])
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_bytes = peak if sys.platform == "darwin" else peak * 1024
        if peak_bytes > memory:
            raise ScanRejected("XLSX_MEMORY_LIMIT_EXCEEDED")
        reply = {"ok": True, "result": result}
        encoded = json.dumps(
            reply, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        if len(encoded) > MAX_REPLY_BYTES:
            raise ScanRejected("XLSX_OUTPUT_LIMIT_EXCEEDED")
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_bytes = peak if sys.platform == "darwin" else peak * 1024
        if peak_bytes > memory:
            raise ScanRejected("XLSX_MEMORY_LIMIT_EXCEEDED")
        connection.send_bytes(encoded)
    except ScanRejected as error:
        connection.send_bytes(json.dumps({"ok": False, "code": error.code}).encode())
    except MemoryError:
        connection.send_bytes(b'{"ok":false,"code":"XLSX_MEMORY_LIMIT_EXCEEDED"}')
    except BaseException:
        with contextlib.suppress(OSError, ValueError):
            connection.send_bytes(b'{"ok":false,"code":"XLSX_MALFORMED"}')
    finally:
        connection.close()


def run_parser(
    operation: str, data: bytes, limits: dict[str, Any], options: dict[str, Any]
) -> dict[str, Any]:
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_child, args=(child, os.getpid()), daemon=True)
    stopped = threading.Event()
    failure: list[str] = []
    started = time.monotonic()
    process.start()
    child.close()

    def monitor() -> None:
        try:
            assert process.pid is not None
            observed = psutil.Process(process.pid)
            while not stopped.is_set():
                if time.monotonic() - started > limits["timeout_seconds"]:
                    failure.append("XLSX_TIMEOUT")
                    process.kill()
                    return
                try:
                    rss = observed.memory_info().rss
                except psutil.NoSuchProcess:
                    return
                if rss > limits["memory_bytes"]:
                    failure.append("XLSX_MEMORY_LIMIT_EXCEEDED")
                    process.kill()
                    return
                stopped.wait(0.01)
        except (psutil.Error, OSError, ValueError):
            failure.append("XLSX_RESOURCE_MONITOR_FAILED")
            if process.is_alive():
                process.kill()

    watcher = threading.Thread(target=monitor, daemon=True)
    watcher.start()
    try:
        request = {"operation": operation, "limits": limits, "options": options}
        parent.send_bytes(json.dumps(request, allow_nan=False).encode())
        parent.send_bytes(data)
        encoded = parent.recv_bytes(MAX_REPLY_BYTES)
        if failure:
            raise ScanRejected(failure[0])
        reply = json.loads(encoded)
        if not reply["ok"]:
            raise ScanRejected(reply["code"])
        return dict(reply["result"])
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        raise ScanRejected(failure[0] if failure else "XLSX_PARSER_FAILED") from None
    finally:
        stopped.set()
        parent.close()
        watcher.join(timeout=1)
        process.join(timeout=0.2)
        if process.is_alive():
            process.kill()
            process.join(timeout=1)
        process.close()
