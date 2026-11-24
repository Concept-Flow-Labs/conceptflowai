"""Exercise contributor worker reloads without Docker or application services."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RELOADER = Path(__file__).resolve().parents[1] / "compose/reload-worker.py"
WORKER = """
import signal
from pathlib import Path
from threading import Event

stopping = Event()
signal.signal(signal.SIGINT, lambda *_: stopping.set())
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


def main() -> None:
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        source = directory / "src"
        source.mkdir()
        (source / "worker.py").write_text(WORKER)
        log = directory / "worker.log"
        with subprocess.Popen(
            [sys.executable, RELOADER, "worker"],
            cwd=directory,
            env={**os.environ, "PYTHONPATH": str(source)},
        ) as reloader:
            try:
                wait_for_events(log, ["started"])
                (source / "catalog.json").write_text("{}")
                wait_for_events(log, ["started", "stopped", "started"])
            finally:
                reloader.terminate()
                try:
                    assert reloader.wait(timeout=10) == 0
                except subprocess.TimeoutExpired:
                    reloader.kill()
                    raise
        assert log.read_text().splitlines() == ["started", "stopped", "started", "stopped"]
    print("Contributor worker reload checks passed.")


if __name__ == "__main__":
    main()
