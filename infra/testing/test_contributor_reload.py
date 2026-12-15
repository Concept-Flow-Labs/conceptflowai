"""Exercise contributor process reloads without Docker or application services."""

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RELOADER = Path(__file__).resolve().parents[1] / "compose/reload-worker.py"
WORKER = """
import os
import signal
import sys
from pathlib import Path
from threading import Event

stopping = Event()
signal.signal(signal.SIGINT, lambda *_: stopping.set())
signal.signal(signal.SIGTERM, lambda *_: stopping.set())
assert sys.argv[1:] in ([], ['start', '--home', 'profile with spaces'])
if Path('fail-startup').exists():
    with Path('worker.log').open('a') as log:
        print('failed', file=log)
    raise SystemExit(2)
Path('worker.pid').write_text(str(os.getpid()))
with Path('worker.log').open('a') as log:
    print('started', file=log)
stopping.wait()
with Path('worker.log').open('a') as log:
    print('stopped', file=log)
"""


def wait_for_events(log: Path, expected: list[str]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if log.exists() and log.read_text().splitlines() == expected:
            return
        time.sleep(0.05)
    raise AssertionError(f"Expected worker events: {expected}")


def check_worker(*, reload: bool) -> None:
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        source = directory / "src"
        source.mkdir()
        (source / "worker.py").write_text(WORKER)
        log = directory / "worker.log"
        with subprocess.Popen(
            [sys.executable, RELOADER, "worker"],
            cwd=directory,
            env={**os.environ, "PYTHONPATH": str(source), "CFA_DEV_RELOAD": str(reload).lower()},
        ) as reloader:
            try:
                wait_for_events(log, ["started"])
                worker_pid = int((directory / "worker.pid").read_text())
                assert (worker_pid != reloader.pid) == reload
                if reload:
                    (source / "catalog.json").write_text("{}")
                    wait_for_events(log, ["started", "stopped", "started"])
            finally:
                stop(reloader)
        expected = ["started", "stopped"] * (2 if reload else 1)
        assert log.read_text().splitlines() == expected


def stop(reloader: subprocess.Popen[bytes]) -> None:
    reloader.send_signal(signal.SIGINT)
    try:
        assert reloader.wait(timeout=10) == 0
    except subprocess.TimeoutExpired:
        reloader.kill()
        raise


def check_supervisor() -> None:
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        source = directory / "src"
        source.mkdir()
        module = source / "worker.py"
        module.write_text(WORKER)
        log = directory / "worker.log"
        failure = directory / "fail-startup"
        failure.touch()
        environment = {**os.environ, "PYTHONPATH": str(source)}
        environment.pop("CFA_DEV_RELOAD", None)
        with subprocess.Popen(
            [
                sys.executable,
                RELOADER,
                "--exit-on-success",
                "worker",
                "start",
                "--home",
                "profile with spaces",
            ],
            cwd=directory,
            env=environment,
        ) as reloader:
            try:
                wait_for_events(log, ["failed"])
                failure.unlink()
                module.write_text(WORKER + "\n# A source edit\n")
                wait_for_events(log, ["failed", "started"])
                pid = int((directory / "worker.pid").read_text())
                module.write_text(WORKER + "\n# Another source edit\n")
                wait_for_events(log, ["failed", "started", "stopped", "started"])
                new_pid = int((directory / "worker.pid").read_text())
                assert new_pid != pid
                os.kill(new_pid, signal.SIGTERM)
                assert reloader.wait(timeout=10) == 0
                assert log.read_text().splitlines() == [
                    "failed",
                    "started",
                    "stopped",
                    "started",
                    "stopped",
                ]
            finally:
                if reloader.poll() is None:
                    stop(reloader)


def main() -> None:
    check_worker(reload=True)
    check_worker(reload=False)
    check_supervisor()
    print("Contributor reload checks passed.")


if __name__ == "__main__":
    main()
