"""Scoped artifact RPC, responsive parent fencing and child credential hygiene."""

import hashlib
import os
import signal
import struct
import threading
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from conceptflowai.runtime.artifact_io import ChildArtifactIO
from conceptflowai.runtime.context import ArtifactData
from conceptflowai.runtime.kernel import KernelError, NodeContext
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

_READ_ID = "00000000-0000-0000-0000-000000000001"
_OUTPUT_ID = "00000000-0000-0000-0000-000000000002"


class LocalArtifacts:
    def __init__(self) -> None:
        self.reads: list[str] = []
        self.writes: list[tuple[str, str, str, bytes, dict[str, Any]]] = []
        self.generated_artifact_ids: list[UUID] = []

    def read(self, identifier: str) -> ArtifactData:
        self.reads.append(identifier)
        if identifier != _READ_ID:
            raise KernelError("ARTIFACT_UNAVAILABLE")
        return ArtifactData(
            identifier, "text/csv", "csv-structural-v1", "fixture.csv", b"safe-data"
        )

    def write(
        self,
        output_name: str,
        media_type: str,
        file_name: str,
        data: bytes,
        preview: dict[str, Any],
    ) -> str:
        self.writes.append((output_name, media_type, file_name, data, preview))
        self.generated_artifact_ids.append(UUID(_OUTPUT_ID))
        return _OUTPUT_ID

    def metadata(self) -> dict[str, Any]:
        return {"source_file_name": "fixture.csv", "source_row_count": 2}


class DeniedArtifacts(LocalArtifacts):
    def read(self, identifier: str) -> ArtifactData:
        raise KernelError("ARTIFACT_UNAVAILABLE", details={"row": 2, "column": 1})


class BrokenArtifacts(LocalArtifacts):
    def read(self, identifier: str) -> ArtifactData:
        raise ValueError("private-broker-credential")


class SlowArtifacts(LocalArtifacts):
    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.done = threading.Event()

    def read(self, identifier: str) -> ArtifactData:
        self.started.set()
        try:
            self.release.wait(timeout=5)
            return super().read(identifier)
        finally:
            self.done.set()


def io_roundtrip(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    assert context.artifacts is not None
    payload = context.artifacts.read(_READ_ID)
    metadata = context.artifacts.metadata()
    assert payload.data == b"safe-data" and metadata["source_row_count"] == 2
    output = context.artifacts.write(
        "report",
        "application/pdf",
        "report.pdf",
        payload.data,
        {"rows": 2},
    )
    return {"artifact_id": output}


def read_only(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    assert context.artifacts is not None
    return {"artifact_id": context.artifacts.read(_READ_ID).artifact_id}


def require_capability(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    if context.artifacts is None:
        raise KernelError("ARTIFACT_IO_UNAVAILABLE")
    return {"artifact_id": context.artifacts.read(_READ_ID).artifact_id}


def inspect_environment(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    prohibited = {
        "DATABASE_URL",
        "RUNTIME_DATABASE_URL",
        "REDIS_URL",
        "OBJECT_STORE_ACCESS_KEY",
        "OBJECT_STORE_SECRET_KEY",
        "OIDC_CLIENT_SECRET",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "CUSTOM_MODEL_KEY",
        "PLANNING_PROVIDERS",
        "DELIVERY_PROVIDERS",
        "CONNECTION_PROVIDERS",
        "ERASURE_JOURNAL_KEY_PATH",
        "ERASURE_JOURNAL_DIRECTORY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SHARED_CREDENTIALS_FILE",
        "CFA_TEST_RUNTIME_DATABASE_URL",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "HTTP_PROXY",
        "PIP_INDEX_URL",
        "UV_INDEX_URL",
        "NETRC",
        "SSH_AUTH_SOCK",
    }
    assert not prohibited & os.environ.keys()
    assert os.environ["CFA_RUNTIME_FIXTURE_VISIBLE"] == "keep-fixture-flag"
    return {"artifact_id": "safe"}


def located_error(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    raise KernelError("CSV_VALUE_INVALID", details={"row": 7, "column": 3, "private": 9})


def execute(handler: Any, io: LocalArtifacts | None = None, **kwargs: Any) -> dict[str, Any]:
    return ProcessExecutor().run(
        kernel_for(handler),
        definition(),
        "output",
        {"artifact_id": "fixture-artifact"},
        context(),
        timeout_seconds=kwargs.pop("timeout", 5),
        heartbeat=kwargs.pop("heartbeat", lambda: True),
        heartbeat_seconds=0.1,
        shutdown_grace_seconds=0.1,
        artifact_io=io,
        **kwargs,
    )


def test_child_reads_metadata_and_writes_only_through_parent_capability() -> None:
    files = LocalArtifacts()
    assert execute(io_roundtrip, files) == {"artifact_id": _OUTPUT_ID}
    assert files.reads == [_READ_ID]
    assert files.writes == [("report", "application/pdf", "report.pdf", b"safe-data", {"rows": 2})]
    assert files.generated_artifact_ids == [UUID(_OUTPUT_ID)]


@pytest.mark.parametrize(
    "files,code",
    [(DeniedArtifacts(), "ARTIFACT_UNAVAILABLE"), (BrokenArtifacts(), "ARTIFACT_IO_INVALID")],
)
def test_parent_denials_and_exceptions_are_safe_child_errors(
    files: LocalArtifacts, code: str
) -> None:
    with pytest.raises(KernelError) as caught:
        execute(read_only, files)
    assert caught.value.code == code
    assert "private-broker-credential" not in str(caught.value)


def test_no_capability_is_exposed_when_parent_has_no_artifact_io() -> None:
    with pytest.raises(KernelError) as caught:
        execute(require_capability)
    assert caught.value.code == "ARTIFACT_IO_UNAVAILABLE"


def test_credentials_removed_while_nonsecret_fixture_flags_remain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for field in [
        "DATABASE_URL",
        "RUNTIME_DATABASE_URL",
        "REDIS_URL",
        "OBJECT_STORE_ACCESS_KEY",
        "OBJECT_STORE_SECRET_KEY",
        "OIDC_CLIENT_SECRET",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "CUSTOM_MODEL_KEY",
        "PLANNING_PROVIDERS",
        "DELIVERY_PROVIDERS",
        "CONNECTION_PROVIDERS",
        "ERASURE_JOURNAL_KEY_PATH",
        "ERASURE_JOURNAL_DIRECTORY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SHARED_CREDENTIALS_FILE",
        "CFA_TEST_RUNTIME_DATABASE_URL",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "HTTP_PROXY",
        "PIP_INDEX_URL",
        "UV_INDEX_URL",
        "NETRC",
        "SSH_AUTH_SOCK",
    ]:
        monkeypatch.setenv(field, "private-service-secret")
    monkeypatch.setenv("CFA_RUNTIME_FIXTURE_VISIBLE", "keep-fixture-flag")
    assert execute(inspect_environment) == {"artifact_id": "safe"}
    assert os.environ["DATABASE_URL"] == "private-service-secret"


def test_slow_parent_io_does_not_block_fenced_heartbeat_or_accept_late_reply() -> None:
    files = SlowArtifacts()

    def heartbeat() -> bool:
        return not files.started.is_set()

    started = time.monotonic()
    try:
        with pytest.raises(KernelError) as caught:
            execute(read_only, files, heartbeat=heartbeat)
        assert caught.value.code == "LEASE_LOST"
        assert files.started.is_set()
        assert time.monotonic() - started < 3
        assert not files.done.is_set()
    finally:
        files.release.set()
        assert files.done.wait(timeout=2)


def test_slow_parent_io_obeys_attempt_deadline() -> None:
    files = SlowArtifacts()
    started = time.monotonic()
    try:
        with pytest.raises(KernelError) as caught:
            execute(read_only, files, timeout=1.5)
        assert caught.value.code == "STEP_TIMEOUT"
        assert time.monotonic() - started < 4
    finally:
        files.release.set()
        assert files.done.wait(timeout=2)


def test_child_error_preserves_only_bounded_locations() -> None:
    with pytest.raises(KernelError) as caught:
        execute(located_error)
    assert caught.value.details == {"row": 7, "column": 3}


def test_rpc_denial_preserves_safe_error_location() -> None:
    with pytest.raises(KernelError) as caught:
        execute(read_only, DeniedArtifacts())
    assert caught.value.details == {"row": 2, "column": 1}


def test_worker_commits_broker_generated_ids_in_same_fenced_finish() -> None:
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    executor.run.return_value = {"artifact_id": "fixture-artifact"}
    broker = LocalArtifacts()
    broker.generated_artifact_ids = [uuid4()]
    worker = RuntimeWorker(
        settings(),
        cast(RuntimeJobs, jobs),
        kernel_for(),
        executor=executor,
        artifact_io_factory=lambda accepted: broker,
    )
    assert worker.run_once()
    assert executor.run.call_args.kwargs["artifact_io"] is broker
    jobs.finish.assert_called_once_with(
        item.step.id,
        item.lease_token,
        {"artifact_id": "fixture-artifact"},
        run_outputs={"artifact": "fixture-artifact"},
        generated_artifact_ids=broker.generated_artifact_ids,
    )


def test_worker_records_safe_error_details_without_payload() -> None:
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    executor.run.side_effect = KernelError("CSV_VALUE_INVALID", details={"row": 2, "column": 3})
    assert RuntimeWorker(
        settings(), cast(RuntimeJobs, jobs), kernel_for(), executor=executor
    ).run_once()
    jobs.fail.assert_called_once_with(
        item.step.id,
        item.lease_token,
        "CSV_VALUE_INVALID",
        retryable=False,
        error_details={"row": 2, "column": 3},
    )
    jobs.finish.assert_not_called()


class LargeParentArtifacts(LocalArtifacts):
    def __getstate__(self) -> Any:
        raise AssertionError("Parent artifact clients must never be pickled")

    def read(self, identifier: str) -> ArtifactData:
        return ArtifactData(
            identifier, "text/csv", "csv-structural-v1", "large.csv", b"x" * 2_097_152
        )


def read_digest(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    assert context.artifacts is not None
    payload = context.artifacts.read(_READ_ID)
    return {"artifact_id": hashlib.sha256(payload.data).hexdigest()}


def test_large_artifact_rpc_is_bounded_separately_from_inline_node_outputs() -> None:
    expected = hashlib.sha256(b"x" * 2_097_152).hexdigest()
    assert execute(read_digest, LargeParentArtifacts()) == {"artifact_id": expected}


def test_invalid_generated_identifier_list_cannot_reach_atomic_finish() -> None:
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    executor.run.return_value = {"artifact_id": "fixture-artifact"}
    broker = LocalArtifacts()
    broker.generated_artifact_ids = cast(Any, ["not-a-server-UUID"])
    assert RuntimeWorker(
        settings(),
        cast(RuntimeJobs, jobs),
        kernel_for(),
        executor=executor,
        artifact_io_factory=lambda accepted: broker,
    ).run_once()
    jobs.finish.assert_not_called()
    assert jobs.fail.call_args.args[2] == "ARTIFACT_IO_INVALID"


def test_parent_rpc_rejects_capability_requests_when_unconfigured() -> None:
    response = ProcessExecutor._artifact_rpc(
        None,
        {"rpc": "read", "artifact_id": _READ_ID},
        heartbeat=lambda: True,
        heartbeat_seconds=0.1,
        deadline=time.monotonic() + 1,
    )
    assert response == {"rpc_result": False, "code": "ARTIFACT_IO_UNAVAILABLE", "retryable": False}


def stop_mid_frame(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    assert context.artifacts is not None
    connection = cast(ChildArtifactIO, context.artifacts).connection
    if os.environ["CFA_RUNTIME_STALL_MODE"] == "receive":
        # Advertise a complete frame but send just its first content byte.
        os.write(connection.fileno(), struct.pack("!i", 1000) + b"{")
    else:
        # The large response exceeds the pipe buffer; this peer never reads it.
        connection.send_bytes(b'{"rpc":"read","artifact_id":"' + _READ_ID.encode() + b'"}')
    Path(os.environ["CFA_RUNTIME_STALLED_PID"]).write_text(str(os.getpid()))
    os.kill(os.getpid(), signal.SIGSTOP)
    raise AssertionError("stopped fixture must be killed by its parent")


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="requires POSIX stopped process")
@pytest.mark.parametrize("mode", ["receive", "send"])
@pytest.mark.parametrize("cause", ["deadline", "lease"])
def test_partial_frames_remain_deadline_and_heartbeat_bounded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str, cause: str
) -> None:
    marker = tmp_path / "stopped-child.pid"
    monkeypatch.setenv("CFA_RUNTIME_STALL_MODE", mode)
    monkeypatch.setenv("CFA_RUNTIME_STALLED_PID", str(marker))
    stopped_at: float | None = None
    stopped_heartbeats = 0

    def heartbeat() -> bool:
        nonlocal stopped_at, stopped_heartbeats
        if marker.exists():
            stopped_heartbeats += 1
            if stopped_at is None:
                stopped_at = time.monotonic()
            if cause == "lease" and time.monotonic() - stopped_at >= 0.2:
                return False
        return True

    started = time.monotonic()
    with pytest.raises(KernelError) as caught:
        execute(
            stop_mid_frame,
            LargeParentArtifacts(),
            timeout=15,
            heartbeat=heartbeat,
        )
    assert marker.exists(), f"fixture must reach the stopped partial transfer: {caught.value.code}"
    assert caught.value.code == ("STEP_TIMEOUT" if cause == "deadline" else "LEASE_LOST")
    assert caught.value.retryable is (cause == "deadline")
    assert stopped_heartbeats >= 2
    assert time.monotonic() - started < 18
    if cause == "lease":
        assert stopped_at is not None and time.monotonic() - stopped_at < 2
    with pytest.raises(ProcessLookupError):
        os.kill(int(marker.read_text()), 0)
