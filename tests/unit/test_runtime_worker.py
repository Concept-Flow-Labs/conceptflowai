import hashlib
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import SecretStr

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.runtime.kernel import ExecutableNode, ExecutionKernel, KernelError, NodeContext
from conceptflowai.runtime.repository import Claim, OutboxClaim, RunRecord, RuntimeJobs, StepRecord
from conceptflowai.runtime.transport import TransportError, Wakeup
from conceptflowai.runtime.worker import (
    OutboxDispatcher,
    ProcessExecutor,
    RuntimeWorker,
    runtime_pool,
)
from conceptflowai.sandbox import source_hash
from conceptflowai.workflows.documents import InstalledImplementation, publication_snapshot


def echo(inputs: dict[str, Any], config: dict[str, Any], context: NodeContext) -> dict[str, Any]:
    context.checkpoint()
    print("private handler payload must not reach parent logs")
    os.write(1, b"private native handler payload must not reach parent logs\n")
    return dict(inputs)


def hang(inputs: dict[str, Any], config: dict[str, Any], context: NodeContext) -> dict[str, Any]:
    while True:
        time.sleep(0.1)


def transient(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    raise KernelError("TEMPORARY_FIXTURE_ERROR", retryable=True)


def broken(inputs: dict[str, Any], config: dict[str, Any], context: NodeContext) -> dict[str, Any]:
    raise ValueError("private handler secret")


def kernel_for(handler: Any = echo) -> ExecutionKernel:
    return ExecutionKernel(
        {
            ("python.function", "1.0.0"): ExecutableNode(
                InstalledImplementation(hashlib.sha256(b"synthetic-test-only-handler").hexdigest()),
                handler,
            ),
        }
    )


def definition() -> dict[str, Any]:
    return {
        "graph_schema_version": "1.0",
        "workflow_id": "wf_fixture",
        "revision": 1,
        "name": "Fixture",
        "description": "",
        "entry_node_id": "output",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        "nodes": [
            {
                "id": "output",
                "type": "python.function",
                "type_version": "1.0.0",
                "label": "Fixture",
                "inputs": {"value": {"source": "input", "pointer": ""}},
                "config": {
                    "source": "def main(inputs): return inputs",
                    "approved_source_hash": source_hash("def main(inputs): return inputs"),
                    "input_schema": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                        "additionalProperties": False,
                    },
                    "output_schema": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                        "additionalProperties": False,
                    },
                },
            }
        ],
        "edges": [],
        "connection_bindings": {},
        "policy": {
            "run_timeout_seconds": 60,
            "max_parallel_steps": 1,
            "max_attempts": 1,
            "max_ai_tokens": 0,
            "max_external_actions": 0,
        },
        "outputs": {"result": {"source": "node", "node_id": "output", "pointer": "/value"}},
    }


def context() -> NodeContext:
    return NodeContext(uuid4(), uuid4(), uuid4(), uuid4())


def execute(handler: Any, *, timeout: float = 5, heartbeat: Any = lambda: True) -> dict[str, Any]:
    fixture = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/conditional.valid.json"
    document = json.loads(fixture.read_text())
    kernel = ExecutionKernel(
        {("logic.if", "1.0.0"): ExecutableNode(InstalledImplementation("1" * 64), handler)}
    )
    return ProcessExecutor().run(
        kernel,
        document,
        "condition",
        {"selected_port": "true"},
        context(),
        timeout_seconds=timeout,
        heartbeat=heartbeat,
        heartbeat_seconds=0.1,
        shutdown_grace_seconds=0.1,
    )


def test_child_executes_trusted_registry_using_json_and_hides_payload_logs(
    capfd: pytest.CaptureFixture[str],
) -> None:
    assert execute(echo) == {"selected_port": "true"}
    assert "private handler" not in capfd.readouterr().out


@pytest.mark.parametrize(
    "handler,code,retryable",
    [(transient, "TEMPORARY_FIXTURE_ERROR", True), (broken, "NODE_EXECUTION_FAILED", False)],
)
def test_child_preserves_only_classified_safe_errors(
    handler: Any, code: str, retryable: bool
) -> None:
    with pytest.raises(KernelError) as caught:
        execute(handler)
    assert caught.value.code == code and caught.value.retryable is retryable
    assert "private" not in str(caught.value)


def test_runaway_handler_is_killed_at_deadline_without_orphan_processes() -> None:
    children_before = {child.pid for child in multiprocessing.active_children()}
    started = time.monotonic()
    with pytest.raises(KernelError) as caught:
        execute(hang, timeout=1.5)
    assert caught.value.code == "STEP_TIMEOUT" and caught.value.retryable
    assert time.monotonic() - started < 5
    assert {child.pid for child in multiprocessing.active_children()} == children_before


def test_failed_heartbeat_discards_result_and_stops_child() -> None:
    checks = 0

    def heartbeat() -> bool:
        nonlocal checks
        checks += 1
        return checks < 3

    with pytest.raises(KernelError) as caught:
        execute(hang, heartbeat=heartbeat)
    assert caught.value.code == "LEASE_LOST"
    assert checks == 3


def settings() -> RuntimeWorkerSettings:
    return RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=SecretStr("postgresql://runtime:private@localhost/db"),
        redis_url=SecretStr("redis://localhost/0"),
    )


def claim() -> Claim:
    now = datetime.now(UTC)
    ids = context()
    snapshot = publication_snapshot(definition(), 1, kernel_for().installed_implementations())
    run = RunRecord(
        id=ids.run_id,
        workspace_id=ids.workspace_id,
        workflow_id=uuid4(),
        revision=1,
        initiator_user_id=uuid4(),
        definition=snapshot.definition,
        definition_hash=snapshot.definition_hash,
        execution_hash=snapshot.execution_hash,
        pinned_dependencies=snapshot.pinned_dependencies,
        inputs={},
        artifact_snapshots=[],
        state="RUNNING",
        state_version=1,
        max_attempts=3,
        outputs=None,
        error_code=None,
        created_at=now,
        expires_at=now + timedelta(seconds=60),
        started_at=now,
        finished_at=None,
    )
    step = StepRecord(
        id=ids.step_id,
        workspace_id=ids.workspace_id,
        run_id=ids.run_id,
        node_id="output",
        ordinal=0,
        state="LEASED",
        attempts=1,
        timeout_seconds=30,
        wake_version=0,
        available_at=now,
        lease_token=uuid4(),
        lease_expires_at=now + timedelta(seconds=30),
        hard_deadline_at=now + timedelta(seconds=30),
        output=None,
        error_code=None,
        started_at=now,
        finished_at=None,
    )
    return Claim(run, step, ids.attempt_id, cast(Any, step.lease_token), {})


def jobs_for(item: Claim | None) -> Mock:
    jobs = Mock(spec=RuntimeJobs)
    jobs.claim.return_value = item
    jobs.mark_started.return_value = True
    jobs.heartbeat.return_value = True
    jobs.finish.return_value = True
    return jobs


def test_worker_commits_last_step_and_final_outputs_with_fencing() -> None:
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    executor.run.return_value = {"value": {}}
    worker = RuntimeWorker(settings(), cast(RuntimeJobs, jobs), kernel_for(), executor=executor)
    assert worker.run_once() is True
    jobs.finish.assert_called_once_with(
        item.step.id,
        item.lease_token,
        {"value": {}},
        run_outputs={"result": {}},
    )
    assert jobs.mark_started.call_args.args[0:2] == (item.step.id, item.lease_token)
    assert len(jobs.mark_started.call_args.args[2]) == 64
    jobs.fail.assert_not_called()


def test_idle_worker_does_not_execute() -> None:
    jobs = jobs_for(None)
    executor = Mock(spec=ProcessExecutor)
    assert RuntimeWorker(settings(), cast(RuntimeJobs, jobs), executor=executor).run_once() is False
    executor.run.assert_not_called()


def test_runtime_pool_runs_multiple_steps_within_the_worker_limit() -> None:
    barrier = Barrier(3, timeout=5)

    def run_step(stopping: Event) -> bool:
        assert not stopping.is_set()
        barrier.wait()
        return True

    worker = Mock(spec=RuntimeWorker)
    worker.settings = settings().model_copy(update={"runtime_worker_slots": 2})
    worker.run_once.side_effect = run_step
    with runtime_pool(worker) as tick:
        assert not tick()
        barrier.wait()
    assert worker.run_once.call_count == 2


def test_uninstalled_snapshot_never_invokes_handler() -> None:
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    assert RuntimeWorker(settings(), cast(RuntimeJobs, jobs), executor=executor).run_once()
    executor.run.assert_not_called()
    jobs.fail.assert_called_once()
    assert jobs.fail.call_args.args[2] == "NODE_IMPLEMENTATION_UNAVAILABLE"


def test_failed_mark_started_never_executes_stale_attempt() -> None:
    jobs = jobs_for(claim())
    jobs.mark_started.return_value = False
    executor = Mock(spec=ProcessExecutor)
    assert RuntimeWorker(
        settings(), cast(RuntimeJobs, jobs), kernel_for(), executor=executor
    ).run_once()
    executor.run.assert_not_called()
    jobs.finish.assert_not_called()
    jobs.fail.assert_not_called()


@pytest.mark.parametrize(
    "failure,code,retryable",
    [
        (KernelError("TRANSIENT", True), "TRANSIENT", True),
        (ValueError("private exception"), "INTERNAL_ERROR", False),
    ],
)
def test_worker_only_retries_classified_failures(
    failure: Exception, code: str, retryable: bool, caplog: pytest.LogCaptureFixture
) -> None:
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    executor.run.side_effect = failure
    assert RuntimeWorker(
        settings(), cast(RuntimeJobs, jobs), kernel_for(), executor=executor
    ).run_once()
    if code == "INTERNAL_ERROR":
        jobs.fail.assert_called_once_with(item.step.id, item.lease_token, code)
        assert "phase=execute kind=ValueError" in caplog.text
        assert "private exception" not in caplog.text
    else:
        jobs.fail.assert_called_once_with(item.step.id, item.lease_token, code, retryable=retryable)
    jobs.finish.assert_not_called()


@pytest.mark.parametrize("code", ["LEASE_LOST", "EXECUTION_CANCELLED"])
def test_lease_loss_never_commits_an_attempt(code: str) -> None:
    jobs = jobs_for(claim())
    executor = Mock(spec=ProcessExecutor)
    executor.run.side_effect = KernelError(code)
    assert RuntimeWorker(
        settings(), cast(RuntimeJobs, jobs), kernel_for(), executor=executor
    ).run_once()
    jobs.finish.assert_not_called()
    jobs.fail.assert_not_called()


def test_dispatcher_publishes_identifiers_before_fenced_completion() -> None:
    item = OutboxClaim(uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), 1)
    jobs = jobs_for(None)
    jobs.claim_outbox.return_value = item
    transport = Mock()
    dispatcher = OutboxDispatcher(cast(RuntimeJobs, jobs), transport)
    assert dispatcher.run_once()
    transport.publish.assert_called_once_with(Wakeup(item.workspace_id, item.run_id, item.step_id))
    jobs.complete_outbox.assert_called_once_with(item.id, item.lease_token)


def test_dispatch_failure_releases_for_retry_without_claiming_delivery() -> None:
    item = OutboxClaim(uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), 1)
    jobs = jobs_for(None)
    jobs.claim_outbox.return_value = item
    transport = Mock()
    transport.publish.side_effect = TransportError()
    with pytest.raises(TransportError):
        OutboxDispatcher(cast(RuntimeJobs, jobs), transport).run_once()
    jobs.retry_outbox.assert_called_once_with(item.id, item.lease_token)
    jobs.complete_outbox.assert_not_called()


def orphan_probe(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    Path(os.environ["CFA_RUNTIME_UNIT_CHILD_PID"]).write_text(str(os.getpid()))
    while True:
        time.sleep(0.1)


def _running_process(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path(f"/proc/{pid}/stat")
    if status.exists():
        try:
            return status.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except FileNotFoundError:
            return False
    return True


def test_parent_sigkill_stops_uncooperative_child(tmp_path: Path) -> None:
    marker = tmp_path / "child.pid"
    environment = dict(os.environ, CFA_RUNTIME_UNIT_CHILD_PID=str(marker))
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from tests.unit.test_runtime_worker import execute, orphan_probe; "
            "execute(orphan_probe, timeout=30)",
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child_pid = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not marker.exists() and process.poll() is None:
            time.sleep(0.05)
        assert marker.exists(), "Trusted child did not start"
        child_pid = int(marker.read_text())
        assert _running_process(child_pid)
        process.kill()
        process.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _running_process(child_pid):
            time.sleep(0.05)
        assert not _running_process(child_pid), "Child outlived its killed worker parent"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if child_pid is not None and _running_process(child_pid):
            os.kill(child_pid, signal.SIGKILL)


def diagnostic_failure(*args: Any, **kwargs: Any) -> dict[str, Any]:
    private_payload = "synthetic-private-payload"
    private_dsn = "postgresql://fixture:synthetic-password@private.invalid/database"
    raise ValueError(private_payload + private_dsn)


def test_runtime_origin_diagnostic_contains_code_metadata_only(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import linecache

    monkeypatch.setattr(
        linecache, "getline", Mock(side_effect=AssertionError("Do not read source"))
    )
    item = claim()
    jobs = jobs_for(item)
    executor = Mock(spec=ProcessExecutor)
    executor.run.side_effect = diagnostic_failure
    assert RuntimeWorker(
        settings(), cast(RuntimeJobs, jobs), kernel_for(), executor=executor
    ).run_once()
    assert "origin=test_runtime_worker.py:diagnostic_failure:" in caplog.text
    for private in (
        "synthetic-private-payload",
        "synthetic-password",
        "private.invalid",
        "postgresql://",
        str(Path(__file__).parent),
    ):
        assert private not in caplog.text
    assert all(record.exc_info is None and record.stack_info is None for record in caplog.records)
    jobs.finish.assert_not_called()
    jobs.fail.assert_called_once_with(item.step.id, item.lease_token, "INTERNAL_ERROR")


def test_origin_labels_cannot_inject_paths_credentials_or_control_characters() -> None:
    from conceptflowai.runtime.worker import _failure_origin

    original = diagnostic_failure.__code__
    diagnostic_failure.__code__ = original.replace(
        co_filename="postgresql://fixture:synthetic-password@private.invalid/unsafe.py?secret=value",
        co_name="synthetic-private-label\ncontrol",
    )
    try:
        try:
            diagnostic_failure()
        except ValueError as error:
            filename, function, line = _failure_origin(error)
            assert (filename, function) == ("unknown", "unknown") and line > 0
    finally:
        diagnostic_failure.__code__ = original
