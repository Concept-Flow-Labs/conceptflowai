"""Draft commands and publication checks; storage remains a separate boundary."""

import copy
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from conceptflowai.artifacts.models import Artifact
from conceptflowai.workflows.documents import (
    CreateWorkflowRequest,
    InstalledImplementation,
    PatchRequest,
    WorkflowDocumentError,
    admit_draft,
    apply_operations,
    empty_definition,
    export_package,
    publication_issues,
    publication_snapshot,
)
from conceptflowai.workflows.portability import (
    ImportWorkflowRequest,
    prepare_import,
)
from conceptflowai.workflows.repository import (
    DraftRecord,
    PreparedRevision,
    RevisionRecord,
    WorkflowLifecycleRecord,
    WorkflowRecord,
    WorkflowRepository,
)
from conceptflowai.workflows.templates import (
    InstantiateTemplateRequest,
    TemplateCatalog,
    TemplateVersionView,
)
from conceptflowai.workflows.validation import (
    ValidationIssue,
    retired_report_issues,
    validate_workflow,
    workflow_definition_hash,
)


def command_hash(payload: Any) -> str:
    try:
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    except (TypeError, ValueError, RecursionError):
        raise WorkflowDocumentError(
            "WORKFLOW_COMMAND_INVALID", "Use finite JSON with valid Unicode text."
        ) from None
    return hashlib.sha256(encoded).hexdigest()


def _admit_active_draft(definition: dict[str, Any], workflow_id: UUID) -> dict[str, Any]:
    admitted = admit_draft(definition, workflow_id)
    _require_active_steps(admitted)
    return admitted


def _require_active_steps(definition: dict[str, Any]) -> None:
    retired = retired_report_issues(definition)
    if retired:
        raise WorkflowDocumentError(retired[0].code, retired[0].message, issues=retired)


class WorkflowService:
    def __init__(
        self,
        repository: WorkflowRepository,
        implementations: Mapping[tuple[str, str], InstalledImplementation] | None = None,
    ) -> None:
        self.repository = repository
        # This registry is dependency injection from trusted application code. It
        # is never populated from a request, graph, environment variable or import.
        self.implementations = copy.deepcopy(dict(implementations or {}))

    def create(
        self, user_id: UUID, workspace_id: UUID, request: CreateWorkflowRequest, key: str
    ) -> tuple[WorkflowRecord, DraftRecord]:
        return self._create(
            user_id, workspace_id, request, key, command_hash(request.model_dump(mode="json"))
        )

    def _create(
        self,
        user_id: UUID,
        workspace_id: UUID,
        request: CreateWorkflowRequest,
        key: str,
        request_hash: str,
    ) -> tuple[WorkflowRecord, DraftRecord]:
        def definition(workflow_id: UUID) -> dict[str, Any]:
            name = request.name or "No Name - 1"
            if request.definition is None:
                return admit_draft(
                    empty_definition(workflow_id, name, request.description), workflow_id
                )
            template = copy.deepcopy(request.definition)
            template.update(
                workflow_id="wf_" + workflow_id.hex,
                revision=0,
                name=name,
                description=request.description,
            )
            return _admit_active_draft(template, workflow_id)

        return self.repository.create(
            user_id,
            workspace_id,
            request.name,
            request.description,
            definition,
            key,
            request_hash,
        )

    def preview_import(
        self, user_id: UUID, workspace_id: UUID, package_json: str
    ) -> dict[str, Any]:
        self.repository.require_editable_workspace(user_id, workspace_id)
        prepared = prepare_import(package_json)
        checks = publication_issues(prepared.definition, self.implementations)
        issues = retired_report_issues(prepared.definition) or checks.issues
        warnings = list(prepared.warnings)
        if not issues:
            warnings.append("Review the draft in the graph editor before publishing.")
        return {
            "document_hash": prepared.package_hash,
            "name": prepared.name,
            "description": prepared.description,
            "node_count": len(prepared.definition["nodes"]),
            "required_inputs": list(prepared.required_inputs),
            "warnings": warnings,
            "issues": [
                {"code": issue.code, "path": issue.path, "message": issue.message}
                for issue in issues[:100]
            ],
            "ready_for_report_editor": False,
        }

    def import_workflow(
        self, user_id: UUID, workspace_id: UUID, request: ImportWorkflowRequest, key: str
    ) -> tuple[WorkflowRecord, DraftRecord]:
        self.repository.require_editable_workspace(user_id, workspace_id)
        prepared = prepare_import(request.package_json)
        if prepared.package_hash != request.reviewed_hash:
            raise WorkflowDocumentError(
                "IMPORT_REVIEW_CHANGED",
                "Preview and review this package again before importing.",
                409,
            )
        creation = CreateWorkflowRequest(
            name=request.name,
            description=prepared.description,
            definition=prepared.definition,
        )
        return self._create(
            user_id,
            workspace_id,
            creation,
            key,
            command_hash(
                {
                    "operation": "import_workflow",
                    "package_hash": prepared.package_hash,
                    "creation": creation.model_dump(mode="json"),
                }
            ),
        )

    def template_versions(self) -> list[TemplateVersionView]:
        return TemplateCatalog(self.implementations).list_versions()

    def transition_lifecycle(
        self,
        user_id: UUID,
        workflow_id: UUID,
        expected_version: int,
        archived: bool,
        key: str,
    ) -> WorkflowLifecycleRecord:
        return self.repository.transition_lifecycle(
            user_id,
            workflow_id,
            expected_version,
            archived,
            key,
            command_hash(
                {
                    "operation": "archive_workflow" if archived else "unarchive_workflow",
                    "workflow_id": str(workflow_id),
                    "expected_version": expected_version,
                }
            ),
        )

    def instantiate_template(
        self,
        user_id: UUID,
        template_version_id: UUID,
        request: InstantiateTemplateRequest,
        key: str,
    ) -> tuple[WorkflowRecord, DraftRecord]:
        self.repository.require_editable_workspace(user_id, request.workspace_id)
        prepared = TemplateCatalog(self.implementations).prepare(
            template_version_id, request.reviewed_hash
        )
        creation = CreateWorkflowRequest(
            name=request.name,
            description=prepared.description,
            definition=prepared.definition,
        )
        # Keep catalog creation distinct from raw imports and ordinary creation.
        # The repository's shared actor/workspace key namespace rejects reuse
        # for another version, package, name or creation operation.
        return self._create(
            user_id,
            request.workspace_id,
            creation,
            key,
            command_hash(
                {
                    "operation": "instantiate_template",
                    "template_version_id": str(template_version_id),
                    "package_hash": prepared.package_hash,
                    "creation": creation.model_dump(mode="json"),
                }
            ),
        )

    def edit(
        self, user_id: UUID, workflow_id: UUID, token: str, request: PatchRequest
    ) -> tuple[DraftRecord, list[str]]:
        impacts: list[str] = []

        def transform(definition: dict[str, Any]) -> dict[str, Any]:
            result, summary = apply_operations(definition, request.operations)
            impacts.extend(summary)
            return _admit_active_draft(result, workflow_id)

        return self.repository.update_draft(user_id, workflow_id, token, transform), impacts

    @staticmethod
    def _resource_issues(
        session: Session, user_id: UUID, workspace_id: UUID, definition: dict[str, Any]
    ) -> list[ValidationIssue]:
        references: list[tuple[str, str, UUID | None]] = []
        for index, node in enumerate(definition.get("nodes", [])):
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                continue
            for name, binding in node["inputs"].items():
                if name not in {"artifact_id", "table_artifact"} or not isinstance(binding, dict):
                    continue
                if binding.get("source") != "literal":
                    continue
                try:
                    artifact_id = UUID(binding["value"])
                except (ValueError, TypeError, AttributeError, KeyError):
                    artifact_id = None
                references.append((f"/nodes/{index}/inputs/{name}", name, artifact_id))
        ids = {identifier for _, _, identifier in references if identifier is not None}
        resources = (
            {
                artifact.id: artifact
                for artifact in session.scalars(
                    select(Artifact).where(
                        Artifact.id.in_(ids),
                        Artifact.workspace_id == workspace_id,
                        Artifact.owner_user_id == user_id,
                    )
                )
            }
            if ids
            else {}
        )
        issues: list[ValidationIssue] = []
        now = datetime.now(UTC)
        for path, name, identifier in references:
            resource = resources.get(identifier) if identifier is not None else None
            if resource is None:
                issues.append(
                    ValidationIssue(
                        "ARTIFACT_REFERENCE_UNAVAILABLE",
                        path,
                        "Select a file you own in this workspace or use a workflow input.",
                    )
                )
            elif resource.expires_at <= now or resource.state != "READY":
                issues.append(
                    ValidationIssue(
                        "ARTIFACT_REFERENCE_NOT_READY",
                        path,
                        "Select an unexpired validated file.",
                    )
                )
            elif name == "table_artifact":
                issues.append(
                    ValidationIssue(
                        "ARTIFACT_PROFILE_UNAVAILABLE",
                        path,
                        "A typed table artifact is required.",
                    )
                )
        if definition.get("ui", {}).get("guided_builder") is True and any(
            node["type"] == "connector.operation" for node in definition["nodes"]
        ):
            from conceptflowai.connectors.contracts import ConnectorError
            from conceptflowai.connectors.models import ConnectorConnection
            from conceptflowai.connectors.repository import (
                ConnectorRepositoryError,
                capture_bindings,
                validate_arguments,
            )

            try:
                grants = {
                    snapshot["alias"]: snapshot["connection_id"]
                    for snapshot in capture_bindings(session, user_id, workspace_id, definition)
                }
                for node in definition["nodes"]:
                    if node["type"] != "connector.operation":
                        continue
                    binding = node["inputs"].get("value", {})
                    if binding.get("source") == "literal":
                        identifier = grants[node["config"]["connection_alias"]]
                        account = session.get(ConnectorConnection, UUID(identifier))
                        if account is None:
                            raise ConnectorRepositoryError("CONNECTOR_GRANT_UNAVAILABLE")
                        validate_arguments(
                            node["config"]["operation_id"], binding["value"], account
                        )
            except (ConnectorError, ConnectorRepositoryError) as error:
                issues.append(
                    ValidationIssue(
                        error.code,
                        "/connection_bindings",
                        "Choose an active account approved for this exact HTTPS URL.",
                    )
                )
        return issues

    def validation(self, user_id: UUID, workflow_id: UUID) -> dict[str, Any]:
        workflow, draft = self.repository.get(user_id, workflow_id)
        contract = validate_workflow(draft.definition)
        publication = publication_issues(draft.definition, self.implementations)
        resources = self.repository.inspect_draft(
            user_id,
            workflow_id,
            lambda session, document: self._resource_issues(
                session, user_id, workflow.workspace_id, document
            ),
            expected_token=draft.draft_edit_token,
        )
        retired = retired_report_issues(draft.definition)
        blockers = list(retired or publication.issues) + resources
        return {
            "draft_edit_token": draft.draft_edit_token,
            "valid": contract.valid,
            "publishable": not blockers,
            "definition_hash": workflow_definition_hash(draft.definition)
            if contract.valid
            else None,
            "execution_hash": None,
            "issues": [
                {"code": issue.code, "path": issue.path, "message": issue.message}
                for issue in blockers[:100]
            ],
            "issue_count": len(blockers),
            "issues_truncated": len(blockers) > 100,
            "estimated_resource_bounds": draft.definition.get("policy", {}),
            "execution_available": False,
        }

    def publish(self, user_id: UUID, workflow_id: UUID, token: str, key: str) -> RevisionRecord:
        def resource_guard(session: Session, definition: dict[str, Any]) -> None:
            workspace_id = UUID(session.info["workflow_workspace_id"])
            issues = self._resource_issues(session, user_id, workspace_id, definition)
            if issues:
                raise WorkflowDocumentError(
                    "WORKFLOW_NOT_PUBLISHABLE",
                    "Resolve workflow validation blockers before publishing.",
                    issues=tuple(issues),
                )

        def prepare(definition: dict[str, Any], revision: int) -> PreparedRevision:
            _require_active_steps(definition)
            snapshot = publication_snapshot(definition, revision, self.implementations)
            return (
                snapshot.definition,
                snapshot.definition_hash,
                snapshot.execution_hash,
                snapshot.pinned_dependencies,
            )

        return self.repository.publish(
            user_id,
            workflow_id,
            token,
            prepare,
            key,
            command_hash({"draft_edit_token": token}),
            resource_guard=resource_guard,
        )

    def export(
        self, user_id: UUID, workflow_id: UUID, revision: int | None = None
    ) -> dict[str, Any]:
        if revision is None:
            _, draft = self.repository.get(user_id, workflow_id)
            document = draft.definition
        else:
            document = self.repository.get_revision(user_id, workflow_id, revision).definition
        return export_package(document)
