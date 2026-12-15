"""Authorized, non-admitting workflow checks and explicit isolated function tests."""

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.auth.models import Principal
from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.service import RunAdmissionLimits, RunRequest, prepare_run
from conceptflowai.sandbox import SandboxClient, SandboxError, source_issues
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded
from conceptflowai.workflows.service import WorkflowService
from conceptflowai.workflows.validation import _input_schema_issues


class FunctionTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    config: dict[str, Any]
    inputs: Any


class CheckIssue(BaseModel):
    code: str
    path: str
    message: str
    node_id: str | None = None
    line: int | None = None
    column: int | None = None


class PreflightView(BaseModel):
    valid: bool
    issues: list[CheckIssue]
    execution_hash: str | None = None
    output: Any = None
    issue_count: int = Field(default=0, ge=0)
    issues_truncated: bool = False

    @model_validator(mode="after")
    def bound_issues(self) -> "PreflightView":
        self.issue_count = max(self.issue_count, len(self.issues))
        self.issues = self.issues[:100]
        self.issues_truncated = self.issue_count > len(self.issues)
        return self


def input_issues(schema: dict[str, Any], value: Any, path: str = "/inputs") -> list[CheckIssue]:
    # Never echo a value or jsonschema's value-bearing exception text.
    try:
        _bounded(value)
    except (WorkflowDocumentError, ValueError, TypeError, RecursionError, UnicodeError):
        return [
            CheckIssue(
                code="INPUT_SCHEMA_MISMATCH",
                path=path,
                message="Use bounded JSON with supported Unicode text and finite numbers.",
            )
        ]
    return [
        CheckIssue(
            code="INPUT_SCHEMA_MISMATCH",
            path=path
            + "".join(
                "/" + str(part).replace("~", "~0").replace("/", "~1")
                for part in error.absolute_path
            ),
            message="This field must satisfy its declared type, required fields and constraints.",
        )
        for error in Draft202012Validator(schema).iter_errors(value)
    ]


def sandbox_readiness(settings: Settings) -> list[CheckIssue]:
    if (
        not settings.python_nodes_enabled
        or not settings.sandbox_socket_path
        or not settings.sandbox_image_digest
    ):
        return [
            CheckIssue(
                code="PYTHON_SANDBOX_UNAVAILABLE",
                path="/runtime",
                message="An operator must configure the isolated Python runner.",
            )
        ]
    try:
        status = SandboxClient(
            settings.sandbox_socket_path,
            expected_image_digest=settings.sandbox_image_digest,
            expected_policy_version=settings.sandbox_policy_version,
        ).readiness()
        if not status.get("ready"):
            raise ValueError
    except (SandboxError, OSError, ValueError):
        return [
            CheckIssue(
                code="PYTHON_SANDBOX_UNAVAILABLE",
                path="/runtime",
                message="The isolated Python runner is unavailable or its policy changed.",
            )
        ]
    return []


def function_router(
    settings: Settings,
    workflows: WorkflowService,
    kernel: ExecutionKernel,
    security: SessionSecurity,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["workflow validation"])
    principal = security.current_principal

    def command_schema(model: type[BaseModel]) -> dict[str, Any]:
        return {
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": model.model_json_schema()}},
            },
            "parameters": [
                {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
                for name in ("Origin", "X-CSRF-Token")
            ],
        }

    @router.post(
        "/workflows/{workflow_id}/preflight",
        response_model=PreflightView,
        openapi_extra=command_schema(RunRequest),
    )
    async def preflight(
        workflow_id: UUID,
        request: Request,
        user: Annotated[Principal, Depends(principal)],
    ) -> PreflightView:
        security.check_csrf(request, user)
        body = await command_body(request, RunRequest)

        def check() -> PreflightView:
            workflow, _ = workflows.repository.get(user.user_id, workflow_id)
            access = TenancyRepository(workflows.repository.engine).get_workspace(
                user.user_id, workflow.workspace_id
            )
            if access is None or access.role not in {"owner", "admin", "builder", "operator"}:
                raise APIError(
                    403, "RUN_PERMISSION_REQUIRED", "Your current role cannot start runs."
                )
            revision = workflows.repository.get_revision(user.user_id, workflow_id, body.revision)
            issues = input_issues(revision.definition["input_schema"], body.inputs)
            if workflow.lifecycle_state != "ACTIVE":
                issues.append(
                    CheckIssue(
                        code="WORKFLOW_ARCHIVED",
                        path="/workflow",
                        message="Restore this workflow before starting new runs.",
                    )
                )
            try:
                prepared = prepare_run(
                    revision,
                    body.inputs,
                    kernel,
                    RunAdmissionLimits(
                        settings.run_active_timeout_seconds,
                        settings.runtime_max_active_runs,
                        settings.run_artifact_max_bytes,
                        settings.planning_external_workspace_denylist,
                    ),
                )
                artifacts = ArtifactRepository(workflows.repository.engine)
                for identifier in prepared.artifact_ids:
                    resource = artifacts.get(user.user_id, identifier)
                    if resource is None or resource.workspace_id != workflow.workspace_id:
                        issues.append(
                            CheckIssue(
                                code="ARTIFACT_UNAVAILABLE",
                                path="/inputs",
                                message="Select an input file you own in this workspace.",
                            )
                        )
                    elif resource.state != "READY" or resource.expires_at <= datetime.now(UTC):
                        issues.append(
                            CheckIssue(
                                code="ARTIFACT_NOT_READY",
                                path="/inputs",
                                message="Select an unexpired, validated input file.",
                            )
                        )
            except KernelError as error:
                issues.append(
                    CheckIssue(
                        code=error.code,
                        path="/workflow",
                        message="Review this revision, its inputs and installed implementations.",
                    )
                )
            if any(node["type"] == "python.function" for node in revision.definition["nodes"]):
                issues.extend(sandbox_readiness(settings))
            if any(node["type"] == "connector.operation" for node in revision.definition["nodes"]):
                from conceptflowai.connectors.contracts import ConnectorError
                from conceptflowai.connectors.repository import capture_bindings
                from conceptflowai.db import transaction
                from conceptflowai.runtime.connector_policy import require_connector_broker

                try:
                    require_connector_broker(settings)
                    with transaction(
                        workflows.repository.engine,
                        user_id=user.user_id,
                        workspace_id=workflow.workspace_id,
                    ) as session:
                        capture_bindings(
                            session, user.user_id, workflow.workspace_id, revision.definition
                        )
                except (ConnectorError, KernelError) as error:
                    issues.append(
                        CheckIssue(
                            code=error.code,
                            path="/connection_bindings",
                            message="Review the account grants, permissions and broker.",
                        )
                    )
            return PreflightView(
                valid=not issues,
                issues=issues[:100],
                issue_count=len(issues),
                execution_hash=revision.execution_hash,
            )

        return await run_in_threadpool(check)

    def run_function_test(body: FunctionTestRequest) -> PreflightView:
        config = body.config
        if set(config) != {
            "source",
            "input_schema",
            "output_schema",
            "approved_source_hash",
        } or not isinstance(config.get("source"), str):
            raise APIError(422, "PYTHON_CONFIG_INVALID", "Use the declared function configuration.")
        issues: list[CheckIssue] = []
        for name in ("input_schema", "output_schema"):
            schema = config[name]
            if not isinstance(schema, dict) or _input_schema_issues(schema):
                issues.append(
                    CheckIssue(
                        code="PYTHON_SCHEMA_INVALID",
                        path="/config/" + name,
                        message="Use a supported explicit, bounded JSON schema.",
                    )
                )
        issues.extend(
            CheckIssue.model_validate(issue)
            for issue in source_issues(
                config["source"],
                config["input_schema"] if isinstance(config["input_schema"], dict) else None,
            )
        )
        if issues:
            return PreflightView(valid=False, issues=issues, issue_count=len(issues))
        issues.extend(input_issues(config["input_schema"], body.inputs))
        issues.extend(sandbox_readiness(settings))
        if issues:
            return PreflightView(valid=False, issues=issues, issue_count=len(issues))
        assert settings.sandbox_socket_path is not None
        try:
            output = SandboxClient(
                settings.sandbox_socket_path,
                expected_image_digest=settings.sandbox_image_digest,
                expected_policy_version=settings.sandbox_policy_version,
            ).execute(
                config["source"],
                body.inputs,
                timeout_seconds=10,
            )
            issues = input_issues(config["output_schema"], output, "/output")
        except SandboxError as error:
            issues = [
                CheckIssue(
                    code=error.code,
                    path="/source",
                    message="The isolated test could not complete within its policy.",
                )
            ]
            output = None
        return PreflightView(
            valid=not issues,
            issues=issues,
            issue_count=len(issues),
            output=output if not issues else None,
        )

    @router.post(
        "/workflows/{workflow_id}/functions/{node_id}/test",
        response_model=PreflightView,
        openapi_extra=command_schema(FunctionTestRequest),
    )
    async def test_function(
        workflow_id: UUID,
        node_id: str,
        request: Request,
        user: Annotated[Principal, Depends(principal)],
    ) -> PreflightView:
        security.check_csrf(request, user)
        body = await command_body(request, FunctionTestRequest)

        def test() -> PreflightView:
            workflow, draft = workflows.repository.get(user.user_id, workflow_id)
            workflows.repository.require_editable_workspace(user.user_id, workflow.workspace_id)
            node = next(
                (
                    item
                    for item in draft.definition["nodes"]
                    if item["id"] == node_id and item["type"] == "python.function"
                ),
                None,
            )
            if node is None:
                raise APIError(404, "NODE_NOT_FOUND", "Save the function node before testing it.")
            if workflow.lifecycle_state != "ACTIVE":
                raise APIError(409, "WORKFLOW_ARCHIVED", "Restore this workflow before testing.")
            return run_function_test(body)

        return await run_in_threadpool(test)

    @router.post(
        "/workspaces/{workspace_id}/functions/test",
        response_model=PreflightView,
        openapi_extra=command_schema(FunctionTestRequest),
    )
    async def test_unsaved_function(
        workspace_id: UUID,
        request: Request,
        user: Annotated[Principal, Depends(principal)],
    ) -> PreflightView:
        security.check_csrf(request, user)
        body = await command_body(request, FunctionTestRequest)

        def test() -> PreflightView:
            workflows.repository.require_editable_workspace(user.user_id, workspace_id)
            return run_function_test(body)

        return await run_in_threadpool(test)

    return router
