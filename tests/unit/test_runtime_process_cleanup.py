"""Forced reaping never closes a live handle or permits a late result commit."""

import multiprocessing
import signal
import threading
import time
from typing import Any, cast
from unittest.mock import Mock

import pytest

from conceptflowai.runtime.kernel import KernelError
from conceptflowai.runtime.repository import RuntimeJobs
from conceptflowai.runtime.worker import ProcessExecutor, RuntimeWorker
from tests.unit.test_runtime_worker import (
    claim,
    context,
    definition,
    jobs_for,
    kernel_for,
    settings,
)


def ignore_termination(ready: Any) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ready.set()
    while True:
        time.sleep(0.05)


def test_forced_kill_reaps_even_when_cooperative_grace_is_exhausted() -> None:
    spawn = multiprocessing.get_context("spawn")
    ready, cancelled = spawn.Event(), spawn.Event()
    process = spawn.Process(target=ignore_termination, args=(ready,))
    before = {child.pid for child in multiprocessing.active_children()}
    process.start()
    try:
        assert ready.wait(10)
        started = time.monotonic()
        assert ProcessExecutor._stop(process, cancelled, 0) is True
        assert time.monotonic() - started < 2
        assert not process.is_alive() and process.exitcode is not None
        assert process.exitcode != 0 and cancelled.is_set()
        process.close()  # Previously raced the live post-SIGKILL process.
    finally:
        if not process._closed:  # type: ignore[attr-defined]
            if process.is_alive():
                process.kill()
            process.join(timeout=5)
            assert not process.is_alive()
            process.close()
    assert {child.pid for child in multiprocessing.active_children()} == before


class PendingProcess:
    """Represent delayed OS reap notification after terminate/kill requests."""

    pid = 999_999

    def __init__(self) -> None:
        self.release = threading.Event()
        self.reaper_started = threading.Event()
        self.exited = False
        self.closed = False
        self.terminated = self.killed = 0
        self.join_timeouts: list[float | None] = []

    def start(self) -> None:
        pass

    def join(self, timeout: float | None = None) -> None:
        self.join_timeouts.append(timeout)
        if timeout is None:
            self.reaper_started.set()
            self.exited = self.release.wait(timeout=5)

    def is_alive(self) -> bool:
        return not self.exited

    def terminate(self) -> None:
        self.terminated += 1

    def kill(self) -> None:
        self.killed += 1

    def close(self) -> None:
        assert self.exited, "Never close an unreaped process"
        self.closed = True


class Endpoint:
    def __init__(self, *, ready: bool = True) -> None:
        self.available = ready
        self.messages = iter((b'{"ready":true}', b'{"ok":true,"output":{"artifact_id":"late"}}'))
        self.closed = False

    def poll(self, timeout: float) -> bool:
        return self.available

    def recv_bytes(self, maximum: int) -> bytes:
        return next(self.messages)

    def send_bytes(self, data: bytes) -> None:
        pass

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def pending(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    process, parent, child = PendingProcess(), Endpoint(), Endpoint()
    spawn = Mock()
    spawn.Pipe.return_value = (parent, child)
    spawn.Event.return_value = threading.Event()
    spawn.Process.return_value = process
    monkeypatch.setattr(multiprocessing, "get_context", lambda _: spawn)
    try:
        yield process, parent, child
    finally:
        process.release.set()
        until = time.monotonic() + 2
        while process.reaper_started.is_set() and not process.closed and time.monotonic() < until:
            time.sleep(0.01)
        assert not process.reaper_started.is_set() or process.closed


def test_unreaped_success_is_classified_and_never_committed(pending: Any) -> None:
    process, parent, child = pending
    item = claim()
    jobs = jobs_for(item)
    started = time.monotonic()
    assert RuntimeWorker(settings(), cast(RuntimeJobs, jobs), kernel_for()).run_once()
    assert time.monotonic() - started < 2
    assert process.reaper_started.wait(timeout=1)
    assert not process.closed and process.killed == 1 and process.terminated == 1
    assert process.join_timeouts[:3] == [2, 2, 2]
    assert parent.closed and child.closed
    jobs.finish.assert_not_called()
    jobs.fail.assert_called_once_with(
        item.step.id, item.lease_token, "NODE_PROCESS_REAP_FAILED", retryable=False
    )
    reapers = [
        thread for thread in threading.enumerate() if thread.name == "conceptflowai-node-reaper"
    ]
    assert reapers and all(thread.daemon for thread in reapers)


@pytest.mark.parametrize("failure", ["LEASE_LOST", "STEP_TIMEOUT"])
def test_unreaped_child_preserves_original_lease_loss_or_timeout(
    pending: Any, failure: str
) -> None:
    process, parent, child = pending
    parent.available = False
    with pytest.raises(KernelError) as caught:
        ProcessExecutor().run(
            kernel_for(),
            definition(),
            "output",
            {},
            context(),
            timeout_seconds=0.01 if failure == "STEP_TIMEOUT" else 5,
            heartbeat=lambda: failure != "LEASE_LOST",
            heartbeat_seconds=0.1,
            shutdown_grace_seconds=0.1,
        )
    assert caught.value.code == failure
    assert caught.value.retryable is (failure == "STEP_TIMEOUT")
    assert process.reaper_started.wait(timeout=1)
    assert process.join_timeouts[:3] == [0.1, 0.1, 1.0]
    assert not process.closed and parent.closed and child.closed


def test_ambient_handled_exception_cannot_allow_an_unreaped_result(pending: Any) -> None:
    process, _, _ = pending
    # sys.exc_info() can describe a caller's handled error even while run() is
    # successfully returning; result discard must not depend on that state.
    try:
        raise ValueError("synthetic caller context")
    except ValueError:
        with pytest.raises(KernelError) as caught:
            ProcessExecutor().run(
                kernel_for(),
                definition(),
                "output",
                {},
                context(),
                timeout_seconds=5,
                heartbeat=lambda: True,
                heartbeat_seconds=0.1,
                shutdown_grace_seconds=0.1,
            )
        assert caught.value.code == "NODE_PROCESS_REAP_FAILED"
    assert process.reaper_started.wait(timeout=1) and not process.closed
