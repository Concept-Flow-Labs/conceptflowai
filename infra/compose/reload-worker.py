"""Run a contributor Python module and restart it on source changes."""

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path
from threading import Event

SOURCE = Path("src")


def source_state() -> dict[Path, tuple[int, int]]:
    state = {}
    for path in SOURCE.rglob("*"):
        if path.suffix in {".py", ".json"}:
            try:
                stat = path.stat()
            except FileNotFoundError:
                # An editor may replace the file while we scan.
                continue
            state[path] = (stat.st_mtime_ns, stat.st_size)
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-on-success", action="store_true")
    parser.add_argument("module")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    command = [sys.executable, "-m", options.module, *options.args]
    if os.environ.get("CFA_DEV_RELOAD") == "false":
        os.execv(sys.executable, command)

    stopping = Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    while not stopping.is_set():
        previous = source_state()
        # Forward one shutdown signal to the supervisor and wait for its workers to stop.
        with subprocess.Popen(command, start_new_session=True) as worker:
            try:
                while not stopping.wait(1):
                    if worker.poll() == 0 and options.exit_on_success:
                        return 0
                    if source_state() != previous:
                        print(f"Reloading {options.module} after a source change.", flush=True)
                        break
            finally:
                worker.send_signal(signal.SIGINT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
