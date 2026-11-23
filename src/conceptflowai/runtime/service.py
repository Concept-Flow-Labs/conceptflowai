"""Authenticated acceptance of pinned manual runs; no execution in HTTP handlers."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.repository import PreparedRun, RunRecord, RunRepository
from conceptflowai.workflows.control import CONTROL_TYPES
from conceptflowai.workflows.documents import canonical_hash, publication_snapshot
from conceptflowai.workflows.models import WorkflowDraft
from conceptflowai.workflows.repository import RevisionRecord
from conceptflowai.workflows.service import command_hash
from conceptflowai.workflows.validation import JSON_NODE_TYPES, node_manifests


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    revision: int = Field(ge=1, le=2_147_483_647)
    inputs: dict[str, Any] = Field(default_factory=dict)


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    inputs: dict[str, Any] = Field(default_factory=dict)


class ActionInputView(BaseModel):
    workflow_id: UUID
    node_id: str
    input_json: str


@dataclass(frozen=True)
class RunAdmissionLimits:
    run_timeout_seconds: int = 1800
    max_active_runs: int = 10
    max_artifact_bytes: int = 104_857_600
    external_model_workspace_denylist: tuple[UUID, ...] = ()


def prepare_run(
    revision: RevisionRecord,
    requested_inputs: dict[str, Any],
    kernel: ExecutionKernel,
    limits: RunAdmissionLimits,
) -> PreparedRun:
    if revision.workspace_id in limits.external_model_workspace_denylist and any(
        node["type"] == "ai.analyze" for node in revision.definition["nodes"]
    ):
        raise KernelError("AI_NODE_EXTERNAL_PROCESSING_DISABLED")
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
        if any(node["type"] in JSON_NODE_TYPES for node in revision.definition["nodes"])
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

    def action_input(self, user_id: UUID, run_id: UUID, step_id: UUID) -> ActionInputView | None:
        context = self.repository.action_input_context(user_id, run_id, step_id)
        if context is None:
            return None
        try:
            resolved = self.kernel.resolve_node_inputs(
                context.definition,
                context.node_id,
                context.inputs,
                context.prior_outputs,
                context.binding_run_id,
            )
        except KernelError:
            return None
        # Return data only when it matches what the worker recorded before dispatch.
        if canonical_hash(resolved) != context.input_digest:
            return None
        return ActionInputView(
            workflow_id=context.workflow_id,
            node_id=context.node_id,
            input_json=json.dumps(resolved["value"], ensure_ascii=False, separators=(",", ":")),
        )

    def accept(self, user_id: UUID, workflow_id: UUID, request: RunRequest, key: str) -> RunRecord:
        def prepare(_session: Session, revision: RevisionRecord) -> PreparedRun:
            return self._prepare(revision, request.inputs)

        return self.repository.accept(
            user_id,
            workflow_id,
            request.revision,
            key,
            command_hash(request.model_dump(mode="json")),
            prepare,
        )

    def resume(self, user_id: UUID, run_id: UUID, version: int, key: str) -> RunRecord:
        def prepare(source: RunRecord) -> tuple[RevisionRecord, PreparedRun]:
            types = {node["type"] for node in source.definition["nodes"]}
            if not types <= JSON_NODE_TYPES | CONTROL_TYPES:
                raise KernelError("RUN_RESUME_PROFILE_UNSUPPORTED")
            revision = RevisionRecord(
                id=source.id,
                workflow_id=source.workflow_id,
                workspace_id=source.workspace_id,
                revision=source.definition["revision"],
                definition=source.definition,
                definition_hash=source.definition_hash,
                execution_hash=source.execution_hash,
                pinned_dependencies=source.pinned_dependencies,
                publisher_user_id=source.initiator_user_id,
                source_draft_edit_token="",
                created_at=source.created_at,
            )
            return revision, self._prepare(revision, source.inputs)

        return self.repository.resume(
            user_id,
            run_id,
            version,
            key,
            command_hash({"resume": str(run_id), "version": version}),
            prepare,
        )

    def _prepare(self, revision: RevisionRecord, inputs: dict[str, Any]) -> PreparedRun:
        types = {node["type"] for node in revision.definition["nodes"]}
        if "python.function" in types:
            from conceptflowai.runtime.python_policy import require_python_runner

            require_python_runner(self.settings)
        if "connector.operation" in types:
            from conceptflowai.runtime.connector_policy import require_connector_broker

            require_connector_broker(self.settings)
        return prepare_run(
            revision,
            inputs,
            self.kernel,
            RunAdmissionLimits(
                self.settings.run_active_timeout_seconds,
                self.settings.runtime_max_active_runs,
                self.settings.run_artifact_max_bytes,
                self.settings.planning_external_workspace_denylist,
            ),
        )

    def preview(
        self, user_id: UUID, workflow_id: UUID, token: str, request: PreviewRequest, key: str
    ) -> RunRecord:
        from conceptflowai.connectors.catalog import get_operation

        def prepare(draft: WorkflowDraft) -> tuple[RevisionRecord, PreparedRun]:
            for node in draft.definition["nodes"]:
                if node["type"] in CONTROL_TYPES | {"python.function", "ai.analyze"}:
                    continue
                if (
                    node["type"] != "connector.operation"
                    or get_operation(
                        node["config"]["operation_id"], require_implemented=True
                    ).effect
                    != "read"
                ):
                    raise KernelError("WORKFLOW_PREVIEW_READ_ONLY")
            snapshot = publication_snapshot(
                draft.definition, 1, self.kernel.installed_implementations()
            )
            revision = RevisionRecord(
                id=uuid4(),
                workflow_id=workflow_id,
                workspace_id=draft.workspace_id,
                revision=1,
                definition=snapshot.definition,
                definition_hash=snapshot.definition_hash,
                execution_hash=snapshot.execution_hash,
                pinned_dependencies=snapshot.pinned_dependencies,
                publisher_user_id=user_id,
                source_draft_edit_token=token,
                created_at=datetime.now(UTC),
            )
            return revision, self._prepare(revision, request.inputs)

        return self.repository.preview(
            user_id,
            workflow_id,
            token,
            key,
            command_hash({"preview_draft": token, "inputs": request.inputs}),
            prepare,
        )
