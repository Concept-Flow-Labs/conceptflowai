"""Run a contributor worker with optional reloads on bind-mounted source changes."""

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


def main() -> None:
    module = sys.argv[1]
    if os.environ.get("CFA_DEV_RELOAD") == "false":
        os.execl(sys.executable, sys.executable, "-m", module)

    stopping = Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    previous = source_state()
    while not stopping.is_set():
        worker = subprocess.Popen([sys.executable, "-m", module])
        try:
            while not stopping.wait(1):
                worker.poll()
                current = source_state()
                if current != previous:
                    previous = current
                    print(f"Reloading {module} after a source change.", flush=True)
                    break
        finally:
            worker.send_signal(signal.SIGINT)
            worker.wait()


if __name__ == "__main__":
    main()
