"""Authenticated acceptance of pinned manual runs; no execution in HTTP handlers."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.repository import PreparedRun, RunRecord, RunRepository
from conceptflowai.workflows.repository import RevisionRecord
from conceptflowai.workflows.service import command_hash
from conceptflowai.workflows.validation import node_manifests


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    revision: int = Field(ge=1, le=2_147_483_647)
    inputs: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class RunAdmissionLimits:
    run_timeout_seconds: int = 1800
    max_active_runs: int = 10
    max_artifact_bytes: int = 104_857_600


def prepare_run(
    revision: RevisionRecord,
    requested_inputs: dict[str, Any],
    kernel: ExecutionKernel,
    limits: RunAdmissionLimits,
) -> PreparedRun:
    order = kernel.verify_snapshot(
        revision.definition,
        revision.definition_hash,
        revision.execution_hash,
        revision.pinned_dependencies,
    )
    inputs = kernel.validate_inputs(revision.definition, requested_inputs)
    if any(
        node["type"] in {"python.function", "connector.operation"}
        for node in revision.definition["nodes"]
    ):
        from conceptflowai.sandbox import SandboxError
        from conceptflowai.sandbox.contract import MAX_INPUT_BYTES, encode_json

        try:
            encode_json(inputs, MAX_INPUT_BYTES, "PYTHON_INPUT_INVALID")
        except SandboxError:
            raise KernelError("PYTHON_INPUT_INVALID") from None
    artifact_ids: set[UUID] = set()
    # Only statically resolvable external artifact inputs are admitted.
    # Producer references refer to results within this same run.
    for node in revision.definition["nodes"]:
        for name, binding in node["inputs"].items():
            if name not in {"artifact_id", "table_artifact"}:
                continue
            if binding["source"] == "node":
                continue
            if binding["source"] == "literal":
                value = binding["value"]
            elif binding["source"] == "input":
                value = inputs
                for part in binding["pointer"].split("/")[1:]:
                    field = part.replace("~1", "/").replace("~0", "~")
                    if not isinstance(value, dict) or field not in value:
                        raise KernelError("ARTIFACT_UNAVAILABLE")
                    value = value[field]
            else:
                raise KernelError("ARTIFACT_UNAVAILABLE")
            try:
                identifier = UUID(value)
            except (ValueError, TypeError, AttributeError):
                raise KernelError("ARTIFACT_UNAVAILABLE") from None
            if name == "table_artifact":
                # WP-04 currently accepts only raw CSV, not typed tables.
                raise KernelError("ARTIFACT_PROFILE_UNAVAILABLE")
            artifact_ids.add(identifier)
    timeout = min(
        revision.definition["policy"]["run_timeout_seconds"],
        limits.run_timeout_seconds,
    )
    return PreparedRun(
        inputs=inputs,
        ordered_node_ids=list(order),
        timeout_seconds=timeout,
        max_attempts=1
        if any(
            node["type"] in {"python.function", "connector.operation"}
            for node in revision.definition["nodes"]
        )
        else revision.definition["policy"]["max_attempts"],
        artifact_ids=sorted(artifact_ids, key=str),
        step_timeout_seconds={
            node["id"]: min(
                node_manifests()[node["type"], node["type_version"]]["default_timeout_seconds"],
                timeout,
            )
            for node in revision.definition["nodes"]
        },
        max_active_runs=limits.max_active_runs,
        max_artifact_bytes=limits.max_artifact_bytes,
    )


class RunService:
    def __init__(
        self, settings: Settings, repository: RunRepository, kernel: ExecutionKernel
    ) -> None:
        self.settings, self.repository, self.kernel = settings, repository, kernel

    def accept(self, user_id: UUID, workflow_id: UUID, request: RunRequest, key: str) -> RunRecord:
        def prepare(session: Session, revision: RevisionRecord) -> PreparedRun:
            if any(node["type"] == "python.function" for node in revision.definition["nodes"]):
                from conceptflowai.runtime.python_policy import require_python_runner

                require_python_runner(self.settings)
            if any(node["type"] == "connector.operation" for node in revision.definition["nodes"]):
                from conceptflowai.runtime.connector_policy import require_connector_broker

                require_connector_broker(self.settings)
            return prepare_run(
                revision,
                request.inputs,
                self.kernel,
                RunAdmissionLimits(
                    self.settings.run_active_timeout_seconds,
                    self.settings.runtime_max_active_runs,
                    self.settings.run_artifact_max_bytes,
                ),
            )

        return self.repository.accept(
            user_id,
            workflow_id,
            request.revision,
            key,
            command_hash(request.model_dump(mode="json")),
            prepare,
        )
