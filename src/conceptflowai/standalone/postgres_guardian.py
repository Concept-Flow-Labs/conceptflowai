"""A private pipe guardian for its own native database child; no application imports."""

from __future__ import annotations

import contextlib
import os
import select
import signal
import stat
import subprocess
import sys
from pathlib import Path

import psutil


def matches_child(
    process: subprocess.Popen[bytes], created_at: float, binary: str, data: str
) -> bool:
    if process.poll() is not None:
        return False
    try:
        child = psutil.Process(process.pid)
        command = child.cmdline()
        return (
            child.create_time() == created_at
            and child.ppid() == os.getpid()
            and child.uids().real == os.getuid()
            and Path(child.exe()).resolve() == Path(binary).resolve()
            and command[:3] == [binary, "-D", data]
            and os.getpgid(process.pid) == process.pid
        )
    except (OSError, psutil.Error):
        return False


def stop_child(process: subprocess.Popen[bytes], created_at: float, binary: str, data: str) -> bool:
    for action, timeout in ((signal.SIGINT, 10), (signal.SIGQUIT, 5), (signal.SIGKILL, 5)):
        if process.poll() is not None:
            process.wait()
            return True
        if not matches_child(process, created_at, binary, data):
            return False
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, action)
        try:
            process.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            pass
    return False


def main(arguments: list[str] | None = None) -> int:
    args = sys.argv[1:] if arguments is None else arguments
    if len(args) < 6 or os.name != "posix":
        return 70
    process: subprocess.Popen[bytes] | None = None
    created_at = 0.0
    status = 70
    try:
        parent, descriptor, log_descriptor = map(int, args[:3])
        command = args[3:]
        if (
            os.getppid() != parent
            or descriptor < 3
            or log_descriptor < 3
            or not stat.S_ISFIFO(os.fstat(descriptor).st_mode)
            or not stat.S_ISREG(os.fstat(log_descriptor).st_mode)
            or len(command) < 3
            or command[1] != "-D"
            or Path(command[0]).name != "postgres"
        ):
            return 70
        stopping = False

        def stop(signum: int, frame: object) -> None:
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_descriptor,
            stderr=log_descriptor,
            env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
            start_new_session=True,
        )
        created_at = psutil.Process(process.pid).create_time()
        while not stopping and process.poll() is None:
            ready, _, _ = select.select([descriptor], [], [], 0.1)
            if ready and os.read(descriptor, 1) == b"":
                break
        status = 0
    except (OSError, ValueError, psutil.Error):
        status = 70
    finally:
        if process is not None and not stop_child(process, created_at, command[0], command[2]):
            status = 71
    return status


if __name__ == "__main__":
    raise SystemExit(main())
