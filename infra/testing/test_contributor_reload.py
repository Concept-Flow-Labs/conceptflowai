"""Exercise contributor worker reloads without Docker or application services."""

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
from pathlib import Path
from threading import Event

stopping = Event()
signal.signal(signal.SIGINT, lambda *_: stopping.set())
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
                reloader.send_signal(signal.SIGINT)
                try:
                    assert reloader.wait(timeout=10) == 0
                except subprocess.TimeoutExpired:
                    reloader.kill()
                    raise
        expected = ["started", "stopped"] * (2 if reload else 1)
        assert log.read_text().splitlines() == expected


def main() -> None:
    check_worker(reload=True)
    check_worker(reload=False)
    print("Contributor worker reload checks passed.")


if __name__ == "__main__":
    main()
