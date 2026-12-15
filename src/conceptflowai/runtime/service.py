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
from conceptflowai.workflows.control import (
    BRANCH_TYPES,
    CONTROL_TYPES,
    JOIN_NODE,
    MERGE_NODE,
)
from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    admit_draft,
    canonical_hash,
    publication_snapshot,
)
from conceptflowai.workflows.models import WorkflowDraft
from conceptflowai.workflows.repository import RevisionRecord
from conceptflowai.workflows.service import command_hash
from conceptflowai.workflows.validation import (
    JSON_NODE_TYPES,
    node_manifests,
    retired_report_issues,
)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    revision: int = Field(ge=1, le=2_147_483_647)
    inputs: dict[str, Any] = Field(default_factory=dict)


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    inputs: dict[str, Any] = Field(default_factory=dict)
    through_node_id: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,99}$")


class UnsavedPreviewRequest(PreviewRequest):
    definition: dict[str, Any]


def preview_through_node(definition: dict[str, Any], node_id: str) -> dict[str, Any]:
    """Keep the target and its control ancestors for normal preview validation."""
    nodes = {node["id"]: node for node in definition["nodes"]}
    target = nodes.get(node_id)
    if target is None or target["type"] not in JSON_NODE_TYPES | {MERGE_NODE, JOIN_NODE}:
        raise WorkflowDocumentError(
            "PREVIEW_STEP_INVALID",
            "Choose an Action, AI, Connection, Map Fields, Merge, or Join step.",
        )

    parents: dict[str, list[str]] = {}
    for edge in definition["edges"]:
        parents.setdefault(edge["to"], []).append(edge["from"])
    included = {node_id}
    pending = [node_id]
    while pending:
        for parent in parents.get(pending.pop(), []):
            if parent not in included:
                included.add(parent)
                pending.append(parent)

    scoped_nodes = [node for node in definition["nodes"] if node["id"] in included]
    scoped_edges = [
        edge for edge in definition["edges"] if edge["from"] in included and edge["to"] in included
    ]
    for node in scoped_nodes:
        if node["type"] in BRANCH_TYPES and node["config"].get("merge_node_id") not in included:
            raise WorkflowDocumentError(
                "PREVIEW_STEP_INSIDE_BRANCH",
                "Choose a step before the branch, its Merge, or a step after that Merge.",
            )

    aliases = {
        node["config"].get("connection_alias")
        for node in scoped_nodes
        if node["type"] == "connector.operation"
    }
    return {
        **definition,
        "nodes": scoped_nodes,
        "edges": scoped_edges,
        "connection_bindings": {
            alias: grant
            for alias, grant in definition["connection_bindings"].items()
            if alias in aliases
        },
        "outputs": {"result": {"source": "node", "node_id": node_id, "pointer": "/value"}},
        "ui": {},
    }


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
    *,
    preview: bool = False,
) -> PreparedRun:
    if retired_report_issues(revision.definition):
        raise KernelError("WORKFLOW_NODE_RETIRED")
    if revision.workspace_id in limits.external_model_workspace_denylist and any(
        node["type"] == "ai.analyze" for node in revision.definition["nodes"]
    ):
        raise KernelError("AI_NODE_EXTERNAL_PROCESSING_DISABLED")
    order = kernel.verify_snapshot(
        revision.definition,
        revision.definition_hash,
        revision.execution_hash,
        revision.pinned_dependencies,
        preview=preview,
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
    timeout = min(
        revision.definition["policy"]["run_timeout_seconds"],
        limits.run_timeout_seconds,
    )
    return PreparedRun(
        inputs=inputs,
        ordered_node_ids=list(order),
        timeout_seconds=timeout,
        max_attempts=1,
        artifact_ids=[],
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
            if source.workflow_id is None or not types <= JSON_NODE_TYPES | CONTROL_TYPES:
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
            return revision, self._prepare(revision, source.inputs, preview=source.revision == 0)

        return self.repository.resume(
            user_id,
            run_id,
            version,
            key,
            command_hash({"resume": str(run_id), "version": version}),
            prepare,
        )

    def _prepare(
        self, revision: RevisionRecord, inputs: dict[str, Any], *, preview: bool = False
    ) -> PreparedRun:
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
                self.settings.planning_external_workspace_denylist
                if self.settings.ai_node_external_processing
                else (),
            ),
            preview=preview,
        )

    def preview(
        self, user_id: UUID, workflow_id: UUID, token: str, request: PreviewRequest, key: str
    ) -> RunRecord:
        def prepare(draft: WorkflowDraft) -> tuple[RevisionRecord, PreparedRun]:
            return self._prepare_preview(
                user_id, workflow_id, draft.workspace_id, token, draft.definition, request
            )

        command = {"preview_draft": token, "inputs": request.inputs}
        if request.through_node_id is not None:
            command["through_node_id"] = request.through_node_id
        return self.repository.preview(
            user_id, workflow_id, token, key, command_hash(command), prepare
        )

    def preview_unsaved(
        self, user_id: UUID, workspace_id: UUID, request: UnsavedPreviewRequest, key: str
    ) -> RunRecord:
        def prepare() -> tuple[RevisionRecord, PreparedRun]:
            workflow_id = uuid4()
            return self._prepare_preview(
                user_id,
                workflow_id,
                workspace_id,
                "",
                admit_draft(request.definition, workflow_id),
                request,
            )

        return self.repository.preview_unsaved(
            user_id, workspace_id, key, command_hash(request.model_dump(mode="json")), prepare
        )

    def _prepare_preview(
        self,
        user_id: UUID,
        workflow_id: UUID,
        workspace_id: UUID,
        token: str,
        definition: dict[str, Any],
        request: PreviewRequest,
    ) -> tuple[RevisionRecord, PreparedRun]:
        from conceptflowai.connectors.catalog import get_operation

        if request.through_node_id is not None:
            definition = preview_through_node(definition, request.through_node_id)
        if any(node["type"] not in CONTROL_TYPES | JSON_NODE_TYPES for node in definition["nodes"]):
            raise KernelError("WORKFLOW_PREVIEW_READ_ONLY")
        snapshot = publication_snapshot(
            definition, 1, self.kernel.installed_implementations(), preview=True
        )
        if any(
            get_operation(node["config"]["operation_id"], require_implemented=True).effect != "read"
            for node in snapshot.definition["nodes"]
            if node["type"] == "connector.operation"
        ):
            raise KernelError("WORKFLOW_PREVIEW_READ_ONLY")
        revision = RevisionRecord(
            id=uuid4(),
            workflow_id=workflow_id,
            workspace_id=workspace_id,
            revision=1,
            definition=snapshot.definition,
            definition_hash=snapshot.definition_hash,
            execution_hash=snapshot.execution_hash,
            pinned_dependencies=snapshot.pinned_dependencies,
            publisher_user_id=user_id,
            source_draft_edit_token=token,
            created_at=datetime.now(UTC),
        )
        return revision, self._prepare(revision, request.inputs, preview=True)
