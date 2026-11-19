"""Bounded opaque TCP/stdio forwarding for an owned no-port browser fixture.

No payload, endpoint credentials or exception messages are logged. The container
entrypoint accepts only the three fixed namespace-loopback dependency ports.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import selectors
import socket
import time
from collections.abc import Callable

PORTS = {5432, 56379, 9000}
BUFFER_BYTES = 65_536
MAX_BYTES = 64 * 1024 * 1024
IDLE_SECONDS = 30
LIFETIME_SECONDS = 120


def pump(
    stream: socket.socket,
    reader: int,
    writer: int,
    *,
    idle_seconds: float = IDLE_SECONDS,
    lifetime_seconds: float = LIFETIME_SECONDS,
    max_bytes: int = MAX_BYTES,
    should_stop: Callable[[], bool] | None = None,
    close_writer: Callable[[], None] | None = None,
) -> bool:
    """Forward both directions with backpressure, byte and wall-clock bounds."""
    stream.setblocking(False)
    os.set_blocking(reader, False)
    os.set_blocking(writer, False)
    to_stream = bytearray()
    to_writer = bytearray()
    reader_open = stream_open = True
    write_shutdown = False
    writer_open = True
    total = 0
    started = last_data = time.monotonic()
    with selectors.DefaultSelector() as selector:

        def watch(value: object, events: int, label: str) -> None:
            try:
                current = selector.get_key(value)
            except KeyError:
                current = None
            if events and current is None:
                selector.register(value, events, label)
            elif events and current is not None:
                selector.modify(value, events, label)
            elif current is not None:
                selector.unregister(value)

        while True:
            now = time.monotonic()
            if should_stop is not None and should_stop():
                return False
            if now - started >= lifetime_seconds or now - last_data >= idle_seconds:
                return False
            if not stream_open and not to_writer and writer_open:
                watch(writer, 0, "writer")
                if close_writer is not None:
                    close_writer()
                writer_open = False
            if not reader_open and not to_stream and not write_shutdown:
                with contextlib.suppress(OSError):
                    stream.shutdown(socket.SHUT_WR)
                write_shutdown = True
            if not stream_open and not reader_open and not to_writer and not to_stream:
                return True
            watch(
                stream,
                (selectors.EVENT_READ if stream_open and len(to_writer) < BUFFER_BYTES else 0)
                | (selectors.EVENT_WRITE if to_stream else 0),
                "stream",
            )
            watch(
                reader,
                selectors.EVENT_READ if reader_open and len(to_stream) < BUFFER_BYTES else 0,
                "reader",
            )
            watch(writer, selectors.EVENT_WRITE if writer_open and to_writer else 0, "writer")
            for key, mask in selector.select(min(1, idle_seconds, lifetime_seconds)):
                try:
                    if key.data == "reader":
                        value = os.read(reader, BUFFER_BYTES - len(to_stream))
                        reader_open = bool(value)
                        to_stream.extend(value)
                        total += len(value)
                    elif key.data == "writer":
                        sent = os.write(writer, to_writer)
                        del to_writer[:sent]
                    else:
                        if mask & selectors.EVENT_READ:
                            value = stream.recv(BUFFER_BYTES - len(to_writer))
                            stream_open = bool(value)
                            to_writer.extend(value)
                            total += len(value)
                        if mask & selectors.EVENT_WRITE and to_stream:
                            sent = stream.send(to_stream)
                            del to_stream[:sent]
                    last_data = time.monotonic()
                except BlockingIOError:
                    continue
                except OSError:
                    return False
                if total > max_bytes:
                    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, choices=sorted(PORTS), required=True)
    parser.add_argument("--run-id", required=True)
    arguments = parser.parse_args()
    if (
        not re.fullmatch(r"[0-9a-f]{32}", arguments.run_id)
        or os.environ.get("CFA_BROWSER_FIXTURE_ID") != arguments.run_id
    ):
        return 2
    try:
        with (
            socket.create_connection(("127.0.0.1", arguments.port), timeout=3) as stream,
            os.fdopen(1, "wb", buffering=0, closefd=True) as output,
        ):
            # Standard stdout does not own FD1; closing it alone never signals
            # backend EOF to Docker. This owning wrapper closes once, including
            # when pump half-closes before draining the opposite direction.
            return 0 if pump(stream, 0, output.fileno(), close_writer=output.close) else 1
    except (Exception, KeyboardInterrupt):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
