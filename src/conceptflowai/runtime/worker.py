"""Separate fenced runtime process with bounded trusted-node child processes."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import multiprocessing
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from multiprocessing.synchronize import Event
from typing import TYPE_CHECKING, Any, TypeVar, cast
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.process_safety import (
    scrub_environment as _remove_child_credentials,
)
from conceptflowai.process_safety import (
    watch_parent as _watch_parent,
)
from conceptflowai.runtime.artifact_io import (
    MAX_ARTIFACT_IPC_BYTES,
    ChildArtifactIO,
    handle_artifact_request,
)
from conceptflowai.runtime.context import ArtifactIO
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError, NodeContext, next_node
from conceptflowai.runtime.repository import Claim, RuntimeJobs
from conceptflowai.runtime.transport import RedisWakeups, TransportError, Wakeup, WakeupTransport
from conceptflowai.workflows.documents import canonical_hash, canonical_json

MAX_CHILD_REQUEST_BYTES = 2_097_152
MAX_CHILD_REPLY_BYTES = 1_048_576
_IOResult = TypeVar("_IOResult")

if TYPE_CHECKING:
    pass


def _failure_origin(error: BaseException) -> tuple[str, str, int]:
    """Read code metadata only; never format a traceback or fetch source text."""
    traceback = error.__traceback__
    if traceback is None:
        return "unknown", "unknown", 0
    while traceback.tb_next is not None:
        traceback = traceback.tb_next
    code = traceback.tb_frame.f_code
    filename = code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}\.py", filename) is None:
        filename = "unknown"
    function = code.co_name
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", function) is None:
        function = "unknown"
    return filename, function, traceback.tb_lineno


def _node_child(
    connection: Connection,
    cancelled: Event,
    kernel: ExecutionKernel,
    identity: tuple[UUID, UUID, UUID, UUID],
    parent_pid: int,
) -> None:
    """Only the registry is trusted Python state; all invocation data is JSON."""
    _remove_child_credentials()
    threading.Thread(target=_watch_parent, args=(parent_pid,), daemon=True).start()
    try:
        with (
            open(os.devnull, "w") as sink,
            contextlib.redirect_stdout(sink),
            contextlib.redirect_stderr(sink),
        ):
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            connection.send_bytes(b'{"ready":true}')
            payload = json.loads(connection.recv_bytes(MAX_CHILD_REQUEST_BYTES))
            context = NodeContext(
                run_id=identity[0],
                workspace_id=identity[1],
                step_id=identity[2],
                attempt_id=identity[3],
                cancelled=cancelled.is_set,
                heartbeat=lambda: not cancelled.is_set(),
                artifacts=ChildArtifactIO(connection)
                if payload.get("artifact_io") is True
                else None,
            )
            output = kernel.execute_node(
                payload["definition"], payload["node_id"], payload["inputs"], context
            )
            reply = {"ok": True, "output": output}
    except KernelError as error:
        reply = {
            "ok": False,
            "code": error.code,
            "retryable": error.retryable,
            "details": error.details,
        }
    except BaseException:
        reply = {"ok": False, "code": "NODE_EXECUTION_FAILED", "retryable": False}
    try:
        encoded = canonical_json(reply)
        if len(encoded) > MAX_CHILD_REPLY_BYTES:
            encoded = b'{"ok":false,"code":"OUTPUT_LIMIT_EXCEEDED","retryable":false}'
        connection.send_bytes(encoded)
    except (OSError, ValueError):
        pass
    finally:
        connection.close()


class ProcessExecutor:
    """Bound one trusted attempt; this is not a sandbox for arbitrary user code."""

    @staticmethod
    def _stop(process: BaseProcess, cancelled: Event, grace: float) -> bool:
        cancelled.set()
        if process.pid is None:
            return True
        process.join(timeout=grace)
        if process.is_alive():
            process.terminate()
            process.join(timeout=grace)
        if process.is_alive():
            process.kill()
            # SIGKILL delivery/reaping is asynchronous. A short cooperative grace
            # must not make close() race a still-running process.
            process.join(timeout=max(1.0, grace))
        return not process.is_alive()

    @staticmethod
    def _reap_after_kill(process: BaseProcess) -> None:
        # Only the started process handle is retained; no invocation payload,
        # broker, heartbeat closure, settings or credentials enter this thread.
        # SIGKILL has already been requested. Reap when the OS reports exit,
        # without keeping the worker's commit/cancellation path waiting.
        process.join()
        process.close()

    @staticmethod
    def _pipe_io(
        operation: Callable[[], _IOResult],
        *,
        heartbeat: Callable[[], bool],
        heartbeat_seconds: float,
        deadline: float,
    ) -> _IOResult:
        """Bound full pipe frames, including peers stopped midway through IO."""
        if time.monotonic() >= deadline:
            raise KernelError("STEP_TIMEOUT", retryable=True)
        if not heartbeat():
            raise KernelError("LEASE_LOST")
        completed = threading.Event()
        results: list[_IOResult] = []
        errors: list[BaseException] = []

        def transfer() -> None:
            try:
                results.append(operation())
            except BaseException as error:
                errors.append(error)
            finally:
                completed.set()

        # poll() only guarantees that some bytes exist, not that a complete
        # frame can be read. A child can also stop consuming a large reply.
        # Killing the peer in run()'s finally releases either blocked syscall.
        threading.Thread(target=transfer, daemon=True, name="conceptflowai-node-pipe").start()
        next_heartbeat = time.monotonic() + heartbeat_seconds
        while not completed.wait(timeout=min(0.05, max(0, deadline - time.monotonic()))):
            now = time.monotonic()
            if now >= deadline:
                raise KernelError("STEP_TIMEOUT", retryable=True)
            if now >= next_heartbeat:
                if not heartbeat():
                    raise KernelError("LEASE_LOST")
                next_heartbeat = now + heartbeat_seconds
        if time.monotonic() >= deadline:
            raise KernelError("STEP_TIMEOUT", retryable=True)
        if not heartbeat():
            raise KernelError("LEASE_LOST")
        if errors:
            raise errors[0]
        return results[0]

    @staticmethod
    def _artifact_rpc(
        io: ArtifactIO | None,
        request: dict[str, Any],
        *,
        heartbeat: Callable[[], bool],
        heartbeat_seconds: float,
        deadline: float,
    ) -> dict[str, Any]:
        if time.monotonic() >= deadline:
            raise KernelError("STEP_TIMEOUT", retryable=True)
        if not heartbeat():
            raise KernelError("LEASE_LOST")
        if io is None:
            return {"rpc_result": False, "code": "ARTIFACT_IO_UNAVAILABLE", "retryable": False}
        completed = threading.Event()
        result: list[dict[str, Any]] = []

        def operation() -> None:
            try:
                result.append(handle_artifact_request(io, request))
            except BaseException:
                result.append(
                    {"rpc_result": False, "code": "ARTIFACT_IO_INVALID", "retryable": False}
                )
            finally:
                completed.set()

        # One child RPC is in flight at a time. The broker also fences every
        # operation; an interrupted S3 upload may leave an orphan, never a
        # published late result. All broker network operations are bounded.
        threading.Thread(target=operation, daemon=True).start()
        next_heartbeat = time.monotonic() + heartbeat_seconds
        while not completed.wait(timeout=min(0.05, max(0, deadline - time.monotonic()))):
            now = time.monotonic()
            if now >= deadline:
                raise KernelError("STEP_TIMEOUT", retryable=True)
            if now >= next_heartbeat:
                if not heartbeat():
                    raise KernelError("LEASE_LOST")
                next_heartbeat = now + heartbeat_seconds
        if time.monotonic() >= deadline:
            raise KernelError("STEP_TIMEOUT", retryable=True)
        if not heartbeat():
            raise KernelError("LEASE_LOST")
        response = result[0]
        if len(canonical_json(response)) > MAX_ARTIFACT_IPC_BYTES:
            raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
        return response

    def run(
        self,
        kernel: ExecutionKernel,
        definition: dict[str, Any],
        node_id: str,
        resolved_inputs: dict[str, Any],
        context: NodeContext,
        *,
        timeout_seconds: float,
        heartbeat: Callable[[], bool],
        heartbeat_seconds: float,
        shutdown_grace_seconds: float,
        artifact_io: ArtifactIO | None = None,
    ) -> dict[str, Any]:
        if timeout_seconds <= 0:
            raise KernelError("STEP_TIMEOUT", retryable=True)
        payload = canonical_json(
            {
                "definition": definition,
                "node_id": node_id,
                "inputs": resolved_inputs,
                "artifact_io": artifact_io is not None,
            }
        )
        if len(payload) > MAX_CHILD_REQUEST_BYTES:
            raise KernelError("INPUT_LIMIT_EXCEEDED")
        spawn = multiprocessing.get_context("spawn")
        parent, child = spawn.Pipe(duplex=True)
        cancelled = spawn.Event()
        process = spawn.Process(
            target=_node_child,
            args=(
                child,
                cancelled,
                kernel,
                (context.run_id, context.workspace_id, context.step_id, context.attempt_id),
                os.getpid(),
            ),
            # XLSX handlers spawn their separately bounded parser. Parent-death
            # watchers and the executor finally block still kill/reap this child.
            daemon=False,
        )
        deadline = time.monotonic() + timeout_seconds
        next_heartbeat = time.monotonic()
        output_ready = False
        try:
            try:
                process.start()
            except (OSError, ValueError, TypeError, AttributeError):
                raise KernelError("NODE_PROCESS_UNAVAILABLE", retryable=True) from None
            child.close()
            sent = False
            while True:
                now = time.monotonic()
                if now >= deadline:
                    raise KernelError("STEP_TIMEOUT", retryable=True)
                if now >= next_heartbeat:
                    if not heartbeat():
                        raise KernelError("LEASE_LOST")
                    next_heartbeat = now + heartbeat_seconds
                if parent.poll(min(0.05, max(0, deadline - now))):
                    try:
                        raw_reply = self._pipe_io(
                            lambda: parent.recv_bytes(MAX_ARTIFACT_IPC_BYTES),
                            heartbeat=heartbeat,
                            heartbeat_seconds=heartbeat_seconds,
                            deadline=deadline,
                        )
                        reply = json.loads(raw_reply)
                    except (OSError, ValueError, EOFError, RecursionError):
                        raise KernelError("NODE_PROCESS_FAILED", retryable=True) from None
                    if time.monotonic() >= deadline:
                        raise KernelError("STEP_TIMEOUT", retryable=True)
                    if not sent:
                        if reply != {"ready": True}:
                            raise KernelError("NODE_PROCESS_FAILED")
                        self._pipe_io(
                            lambda: parent.send_bytes(payload),
                            heartbeat=heartbeat,
                            heartbeat_seconds=heartbeat_seconds,
                            deadline=deadline,
                        )
                        sent = True
                        continue
                    if isinstance(reply, dict) and "rpc" in reply:
                        response = self._artifact_rpc(
                            artifact_io,
                            reply,
                            heartbeat=heartbeat,
                            heartbeat_seconds=heartbeat_seconds,
                            deadline=deadline,
                        )
                        encoded_response = canonical_json(response)
                        self._pipe_io(
                            partial(parent.send_bytes, encoded_response),
                            heartbeat=heartbeat,
                            heartbeat_seconds=heartbeat_seconds,
                            deadline=deadline,
                        )
                        next_heartbeat = time.monotonic() + heartbeat_seconds
                        continue
                    if len(raw_reply) > MAX_CHILD_REPLY_BYTES:
                        raise KernelError("OUTPUT_LIMIT_EXCEEDED")
                    if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                        raise KernelError("NODE_PROCESS_FAILED")
                    if reply["ok"]:
                        if not isinstance(reply.get("output"), dict):
                            raise KernelError("NODE_OUTPUT_INVALID")
                        if not heartbeat():
                            raise KernelError("LEASE_LOST")
                        output_ready = True
                        return cast(dict[str, Any], reply["output"])
                    code, retryable = reply.get("code"), reply.get("retryable")
                    if not isinstance(code, str) or type(retryable) is not bool:
                        raise KernelError("NODE_PROCESS_FAILED")
                    details = reply.get("details")
                    raise KernelError(
                        code,
                        retryable=retryable,
                        details=details if isinstance(details, dict) else None,
                    )
                if not process.is_alive():
                    raise KernelError("NODE_PROCESS_FAILED", retryable=True)
        except (OSError, EOFError):
            raise KernelError("NODE_PROCESS_FAILED", retryable=True) from None
        finally:
            stopped = self._stop(process, cancelled, shutdown_grace_seconds)
            parent.close()
            child.close()
            if process.pid is not None:
                if stopped:
                    process.close()
                else:
                    threading.Thread(
                        target=self._reap_after_kill,
                        args=(process,),
                        daemon=True,
                        name="conceptflowai-node-reaper",
                    ).start()
            if not stopped and output_ready:
                # Discard even a successful reply when local execution has not
                # stopped. An existing lease-loss/timeout failure stays intact.
                raise KernelError("NODE_PROCESS_REAP_FAILED")


class RuntimeWorker:
    def __init__(
        self,
        settings: RuntimeWorkerSettings,
        jobs: RuntimeJobs,
        kernel: ExecutionKernel | None = None,
        *,
        worker_id: str | None = None,
        executor: ProcessExecutor | None = None,
        artifact_io_factory: Callable[[Claim], ArtifactIO | None] | None = None,
    ) -> None:
        self.settings, self.jobs = settings, jobs
        self.kernel = kernel or ExecutionKernel(
            max_inline_bytes=settings.step_inline_json_max_bytes
        )
        self.worker_id = worker_id or "runtime-" + uuid4().hex
        self.executor: Any = executor or ProcessExecutor()
        if executor is None and settings.python_nodes_enabled:
            from conceptflowai.runtime.functions import FunctionExecutor

            self.executor = FunctionExecutor(settings, self.executor)
        if isinstance(jobs, RuntimeJobs):
            jobs.kernel = self.kernel
        if executor is None and settings.connectors_enabled:
            from conceptflowai.runtime.connectors import ConnectorExecutor

            self.executor = ConnectorExecutor(settings, self.executor, jobs)
        if (
            executor is None
            and settings.ai_node_model
            and settings.planning_external_processing_allowed
            and settings.ai_node_api_key is not None
        ):
            from conceptflowai.runtime.ai import AiNodeExecutor, inference_model

            self.executor = AiNodeExecutor(
                settings,
                self.executor,
                inference_model(settings.ai_node_api_key.get_secret_value()),
            )
        self.artifact_io_factory = artifact_io_factory

    def run_once(self) -> bool:
        claim = self.jobs.claim(self.worker_id, self.settings.runtime_lease_seconds)
        if claim is None:
            return False
        step, run = claim.step, claim.run
        phase = "snapshot"
        try:
            self.kernel.verify_snapshot(
                run.definition, run.definition_hash, run.execution_hash, run.pinned_dependencies
            )
            inputs = self.kernel.validate_inputs(run.definition, run.inputs)
            binding_run_id = run.binding_run_id or run.id
            resolved = self.kernel.resolve_node_inputs(
                run.definition, step.node_id, inputs, claim.prior_outputs, binding_run_id
            )
            if not self.jobs.mark_started(step.id, claim.lease_token, canonical_hash(resolved)):
                return True
            deadline = min(run.expires_at, step.hard_deadline_at or run.expires_at)
            timeout = (deadline - datetime.now(UTC)).total_seconds()
            broker = self.artifact_io_factory(claim) if self.artifact_io_factory else None
            execution_options: dict[str, Any] = {}
            if broker is not None:
                execution_options["artifact_io"] = broker
            if any(
                n["id"] == step.node_id and n["type"] == "connector.operation"
                for n in run.definition["nodes"]
            ):
                execution_options["connector_lease_token"] = claim.lease_token
            phase = "execute"
            output = self.executor.run(
                self.kernel,
                run.definition,
                step.node_id,
                resolved,
                NodeContext(run.id, run.workspace_id, step.id, claim.attempt_id),
                timeout_seconds=timeout,
                heartbeat=lambda: self.jobs.heartbeat(
                    step.id, claim.lease_token, self.settings.runtime_lease_seconds
                ),
                heartbeat_seconds=self.settings.runtime_heartbeat_seconds,
                shutdown_grace_seconds=self.settings.runtime_shutdown_grace_seconds,
                **execution_options,
            )
            run_outputs = None
            if next_node(run.definition, step.node_id, output) is None:
                outputs = dict(claim.prior_outputs)
                outputs[step.node_id] = output
                run_outputs = self.kernel.resolve_outputs(
                    run.definition, inputs, outputs, binding_run_id
                )
            completion_options: dict[str, Any] = {}
            if broker is not None:
                generated = getattr(broker, "generated_artifact_ids", [])
                if not isinstance(generated, list) or any(
                    not isinstance(item, UUID) for item in generated
                ):
                    raise KernelError("ARTIFACT_IO_INVALID")
                completion_options["generated_artifact_ids"] = list(generated)
            phase = "commit"
            self.jobs.finish(
                step.id, claim.lease_token, output, run_outputs=run_outputs, **completion_options
            )
        except KernelError as error:
            if error.code not in {"LEASE_LOST", "EXECUTION_CANCELLED"}:
                failure_options: dict[str, Any] = {}
                if error.details:
                    failure_options["error_details"] = error.details
                self.jobs.fail(
                    step.id,
                    claim.lease_token,
                    error.code,
                    retryable=error.retryable,
                    **failure_options,
                )
        except (SQLAlchemyError, RuntimeRoleError):
            raise
        except Exception as error:
            # Code location metadata only: no messages, source lines, locals or
            # credential-bearing paths/URLs are formatted into this diagnostic.
            logging.getLogger(__name__).error(
                "Runtime failure phase=%s kind=%s origin=%s:%s:%d",
                phase,
                type(error).__name__,
                *_failure_origin(error),
            )
            self.jobs.fail(step.id, claim.lease_token, "INTERNAL_ERROR")
        return True


class OutboxDispatcher:
    def __init__(
        self, jobs: RuntimeJobs, transport: WakeupTransport, lease_seconds: int = 30
    ) -> None:
        self.jobs, self.transport, self.lease_seconds = jobs, transport, lease_seconds

    def run_once(self) -> bool:
        claimed = self.jobs.claim_outbox(self.lease_seconds)
        if claimed is None:
            return False
        try:
            self.transport.publish(Wakeup(claimed.workspace_id, claimed.run_id, claimed.step_id))
        except TransportError:
            self.jobs.retry_outbox(claimed.id, claimed.lease_token)
            raise
        self.jobs.complete_outbox(claimed.id, claimed.lease_token)
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute bounded trusted workflow steps")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--reconcile-once", action="store_true")
    mode.add_argument("--dispatch-once", action="store_true")
    args = parser.parse_args()
    settings = RuntimeWorkerSettings()
    engine = create_database_engine(settings.runtime_database_url.get_secret_value())
    jobs = RuntimeJobs(engine)
    transport = RedisWakeups(settings.redis_url.get_secret_value())
    from conceptflowai.runtime.reporting import configured_runtime

    components = configured_runtime(settings, engine)
    worker = RuntimeWorker(
        settings, jobs, components.kernel, artifact_io_factory=components.artifact_io_factory
    )
    dispatcher = OutboxDispatcher(jobs, transport, settings.runtime_outbox_lease_seconds)
    try:
        if args.reconcile_once:
            print(json.dumps({"reconciled": jobs.reconcile()}))
        elif args.dispatch_once:
            print(json.dumps({"dispatched": dispatcher.run_once()}))
        elif args.once:
            jobs.reconcile()
            print(json.dumps({"processed": worker.run_once()}))
        else:
            last_reconcile = 0.0
            while True:
                try:
                    if (
                        time.monotonic() - last_reconcile
                        >= settings.runtime_reconcile_interval_seconds
                    ):
                        jobs.reconcile()
                        last_reconcile = time.monotonic()
                    with contextlib.suppress(TransportError):
                        dispatcher.run_once()
                    if not worker.run_once():
                        try:
                            transport.poll(wait_seconds=settings.runtime_poll_seconds)
                        except TransportError:
                            time.sleep(settings.runtime_poll_seconds)
                except (SQLAlchemyError, RuntimeRoleError):
                    print("Runtime dependency unavailable; retrying.", file=sys.stderr)
                    time.sleep(settings.runtime_poll_seconds)
    except KeyboardInterrupt:
        return 0
    except (SQLAlchemyError, RuntimeRoleError, TransportError):
        print("Runtime dependency unavailable.", file=sys.stderr)
        return 1
    finally:
        components.close()
        transport.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
