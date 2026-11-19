"""Actual worker -> non-daemon node -> bounded parser death propagation."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import psutil
import pytest

from conceptflowai.artifacts import xlsx_isolation
from conceptflowai.artifacts.xlsx import XlsxLimits
from conceptflowai.process_safety import scrub_environment, silence_output
from conceptflowai.runtime.kernel import KernelError, NodeContext
from tests.unit.test_runtime_worker import execute


def _slow_parse(
    operation: str, data: bytes, raw_limits: dict[str, Any], options: dict[str, Any]
) -> dict[str, Any]:
    del operation, data, raw_limits, options
    Path(os.environ["CFA_XLSX_TEST_PARSER_PID"]).write_text(str(os.getpid()))
    while True:
        time.sleep(0.05)


def _parser_with_test_callback(connection: Connection, parent_pid: int) -> None:
    # Only this trusted test target changes the callback. Production has no
    # operation, option or environment switch that can select arbitrary code.
    scrub_environment()
    silence_output()
    from conceptflowai.artifacts import xlsx_parser

    xlsx_parser.parse = _slow_parse
    xlsx_isolation._child(connection, parent_pid)


def _nested_probe(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    del inputs, config, context
    Path(os.environ["CFA_XLSX_TEST_NODE_PID"]).write_text(str(os.getpid()))
    xlsx_isolation._child = _parser_with_test_callback
    return xlsx_isolation.run_parser("inspect", b"synthetic", asdict(XlsxLimits()), {})


def _execute_probe() -> None:
    execute(_nested_probe, timeout=30)


def _running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait_for_markers(markers: list[Path], process: subprocess.Popen[bytes]) -> list[int]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and process.poll() is None:
        if all(marker.exists() for marker in markers):
            return [int(marker.read_text()) for marker in markers]
        time.sleep(0.025)
    raise AssertionError("Nested trusted parser did not start")


def _assert_stopped(pids: list[int]) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_running(pid) for pid in pids):
        time.sleep(0.025)
    assert not any(_running(pid) for pid in pids), "Nested parser survived its node/worker parent"


def _cleanup(pids: list[int]) -> None:
    for pid in pids:
        if _running(pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_worker_sigkill_stops_both_trusted_node_and_parser(tmp_path: Path) -> None:
    markers = [tmp_path / "node.pid", tmp_path / "parser.pid"]
    environment = dict(
        os.environ,
        CFA_XLSX_TEST_NODE_PID=str(markers[0]),
        CFA_XLSX_TEST_PARSER_PID=str(markers[1]),
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from tests.unit.test_xlsx_runtime_isolation import _execute_probe; _execute_probe()",
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    pids: list[int] = []
    try:
        pids = _wait_for_markers(markers, process)
        assert all(_running(pid) for pid in pids)
        process.kill()
        process.wait(timeout=5)  # The directly owned worker is always reaped.
        _assert_stopped(pids)  # Orphans are reaped by the host's process supervisor.
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        pids.extend(int(marker.read_text()) for marker in markers if marker.exists())
        _cleanup(pids)


def test_lease_cancellation_reaps_node_and_stops_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_marker = tmp_path / "node.pid"
    parser_marker = tmp_path / "parser.pid"
    monkeypatch.setenv("CFA_XLSX_TEST_NODE_PID", str(node_marker))
    monkeypatch.setenv("CFA_XLSX_TEST_PARSER_PID", str(parser_marker))
    pids: list[int] = []
    try:
        with pytest.raises(KernelError) as caught:
            execute(_nested_probe, timeout=10, heartbeat=lambda: not parser_marker.exists())
        assert caught.value.code == "LEASE_LOST"
        assert node_marker.exists() and parser_marker.exists()
        pids = [int(node_marker.read_text()), int(parser_marker.read_text())]
        _assert_stopped(pids)
    finally:
        pids.extend(
            int(marker.read_text()) for marker in (node_marker, parser_marker) if marker.exists()
        )
        _cleanup(pids)
