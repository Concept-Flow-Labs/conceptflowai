"""Trusted synthetic handlers for runtime protocol/recovery tests, never shipped."""

import hashlib
import os
import time
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.db import create_database_engine
from conceptflowai.runtime.kernel import ExecutableNode, ExecutionKernel, KernelError, NodeContext
from conceptflowai.workflows.documents import InstalledImplementation
from conceptflowai.workflows.validation import node_manifests


def _checkpoint(name: str, context: NodeContext) -> None:
    if os.environ.get("CFA_RUNTIME_FIXTURE_BLOCK_NODE") == name:
        if marker := os.environ.get("CFA_RUNTIME_FIXTURE_CHILD_PID_FILE"):
            Path(marker).write_text(str(os.getpid()))
        while True:
            context.checkpoint()
            time.sleep(0.05)
    context.checkpoint()
    if os.environ.get("CFA_RUNTIME_FIXTURE_RETRY") == name:
        raise KernelError("FIXTURE_TRANSIENT", retryable=True)


def read_csv(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    _checkpoint("read", context)
    return {"table_artifact": inputs["artifact_id"]}


def aggregate(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    _checkpoint("aggregate", context)
    return {
        "table_artifact": inputs["table_artifact"],
        "metrics": [{"region": "fixture", "total": "12.34"}],
    }


def render_pdf(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    _checkpoint("render", context)
    return {"artifact_id": "synthetic-output-no-file"}


def artifact_output(
    inputs: dict[str, Any], config: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    _checkpoint("output", context)
    return {"artifact_id": inputs["artifact_id"]}


def kernel() -> ExecutionKernel:
    digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    handlers = {
        "file.read_csv": read_csv,
        "table.aggregate": aggregate,
        "report.render_pdf": render_pdf,
        "artifact.output": artifact_output,
    }
    return ExecutionKernel(
        {
            key: ExecutableNode(
                InstalledImplementation(
                    digest,
                    {"template:sales_digest_v1": hashlib.sha256(b"synthetic-template").hexdigest()}
                    if key[0] == "report.render_pdf"
                    else {},
                ),
                handlers[key[0]],
            )
            for key in node_manifests()
            if key[0] in handlers
        }
    )


def main() -> None:
    # This helper is not a production installer or a registry environment option.
    # Require a disposable integration DB before constructing test-only handlers.
    database_url = os.environ["CFA_TEST_RUNTIME_DATABASE_URL"]
    if not (make_url(database_url).database or "").startswith("conceptflowai_test_"):
        raise SystemExit("Runtime fixture requires a disposable test database")
    from conceptflowai.runtime.repository import RuntimeJobs
    from conceptflowai.runtime.worker import RuntimeWorker

    settings = RuntimeWorkerSettings(
        _env_file=None,
        runtime_database_url=database_url,
        redis_url=os.environ.get("CFA_TEST_REDIS_URL", "redis://localhost:56379/0"),
        runtime_lease_seconds=5,
        runtime_heartbeat_seconds=0.2,
        runtime_poll_seconds=0.1,
        runtime_shutdown_grace_seconds=0.2,
    )
    engine = create_database_engine(database_url)
    try:
        jobs = RuntimeJobs(engine)
        worker = RuntimeWorker(settings, jobs, kernel())
        while True:
            jobs.reconcile()
            if not worker.run_once():
                break
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
