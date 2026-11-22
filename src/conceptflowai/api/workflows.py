"""Private workflow draft editing, guarded publication and portable exports."""

import json
import math
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SessionSecurity
from conceptflowai.auth.models import Principal
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.workflows.documents import CreateWorkflowRequest, PatchRequest
from conceptflowai.workflows.lifecycle import MAX_LIFECYCLE_VERSION, LibraryState, lifecycle_etag
from conceptflowai.workflows.portability import (
    MAX_IMPORT_REQUEST_BYTES,
    ImportPreviewRequest,
    ImportWorkflowRequest,
)
from conceptflowai.workflows.repository import (
    DraftRecord,
    RevisionRecord,
    WorkflowLibraryRecord,
    WorkflowLifecycleRecord,
    WorkflowRecord,
)
from conceptflowai.workflows.service import WorkflowService
from conceptflowai.workflows.templates import InstantiateTemplateRequest, TemplateVersionView
from conceptflowai.workflows.validation import validate_workflow, workflow_definition_hash

MAX_COMMAND_BYTES = 1_114_112


class WorkflowView(BaseModel):
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str
    description: str
    published_revision: int | None
    created_at: datetime
    updated_at: datetime
    lifecycle_state: Literal["ACTIVE", "ARCHIVED"]
    lifecycle_version: int
    archived_at: datetime | None
    lifecycle_etag: str
    deletion_etag: str


class LibraryRunView(BaseModel):
    id: UUID
    state: str
    revision: int
    created_at: datetime
    finished_at: datetime | None


class WorkflowLibraryView(WorkflowView):
    your_last_run: LibraryRunView | None
    your_active_schedule_count: int


class LifecycleView(BaseModel):
    workflow_id: UUID
    workspace_id: UUID
    lifecycle_state: Literal["ACTIVE", "ARCHIVED"]
    lifecycle_version: int
    archived_at: datetime | None
    updated_at: datetime
    lifecycle_etag: str


class DraftView(BaseModel):
    workflow_id: UUID
    workspace_id: UUID
    definition: dict[str, Any]
    draft_edit_token: str
    updated_at: datetime
    definition_hash: str | None
    execution_hash: None = None
    valid: bool
    issues: list[dict[str, str]]
    impact_summary: list[str]


class CreatedWorkflow(BaseModel):
    workflow: WorkflowView
    draft: DraftView


class ImportPreviewView(BaseModel):
    document_hash: str
    name: str
    description: str
    node_count: int
    required_inputs: list[str]
    warnings: list[str]
    issues: list[dict[str, str]]
    ready_for_report_editor: bool


class RevisionView(BaseModel):
    id: UUID
    workflow_id: UUID
    workspace_id: UUID
    revision: int
    definition: dict[str, Any]
    definition_hash: str
    execution_hash: str
    pinned_dependencies: list[dict[str, Any]]
    publisher_user_id: UUID
    created_at: datetime
    execution_available: bool = False


def workflow_view(record: WorkflowRecord) -> WorkflowView:
    return WorkflowView(
        **{
            name: getattr(record, name)
            for name in WorkflowView.model_fields
            if name not in {"lifecycle_etag", "deletion_etag"}
        },
        lifecycle_etag=lifecycle_etag(record.lifecycle_version),
        deletion_etag=deletion_etag(record.lifecycle_version, record.updated_at),
    )


def library_view(record: WorkflowLibraryRecord) -> WorkflowLibraryView:
    run = record.your_last_run
    return WorkflowLibraryView(
        **workflow_view(record.workflow).model_dump(),
        your_last_run=LibraryRunView(
            **{name: getattr(run, name) for name in LibraryRunView.model_fields}
        )
        if run is not None
        else None,
        your_active_schedule_count=record.your_active_schedule_count,
    )


def lifecycle_view(record: WorkflowLifecycleRecord) -> LifecycleView:
    return LifecycleView(
        **{
            name: getattr(record, name)
            for name in LifecycleView.model_fields
            if name != "lifecycle_etag"
        },
        lifecycle_etag=lifecycle_etag(record.lifecycle_version),
    )


def lifecycle_version(request: Request) -> int:
    values = request.headers.getlist("If-Match")
    if not values:
        raise APIError(
            428,
            "WORKFLOW_LIFECYCLE_VERSION_REQUIRED",
            "Send the workflow lifecycle ETag in If-Match.",
        )
    if len(values) != 1 or re.fullmatch(r'"[1-9][0-9]{0,9}"', values[0]) is None:
        raise APIError(
            422,
            "WORKFLOW_LIFECYCLE_VERSION_INVALID",
            "Use one exact strong quoted workflow lifecycle ETag.",
        )
    version = int(values[0][1:-1])
    if version > MAX_LIFECYCLE_VERSION:
        raise APIError(
            422,
            "WORKFLOW_LIFECYCLE_VERSION_INVALID",
            "Use one exact strong quoted workflow lifecycle ETag.",
        )
    return version


def deletion_etag(version: int, updated_at: datetime) -> str:
    return f'"{version}:{updated_at.astimezone(UTC).isoformat(timespec="microseconds")}"'


def deletion_precondition(request: Request) -> tuple[int, datetime]:
    values = request.headers.getlist("If-Match")
    if not values:
        raise APIError(428, "WORKFLOW_DELETE_TOKEN_REQUIRED", "Send the deletion ETag in If-Match.")
    try:
        if len(values) != 1 or len(values[0]) > 45:
            raise ValueError
        raw_version, raw_timestamp = values[0][1:-1].split(":", 1)
        version, timestamp = int(raw_version), datetime.fromisoformat(raw_timestamp)
        if (
            not 1 <= version <= MAX_LIFECYCLE_VERSION
            or timestamp.tzinfo is None
            or values[0] != deletion_etag(version, timestamp)
        ):
            raise ValueError
    except (ValueError, OverflowError):
        raise APIError(
            422, "WORKFLOW_DELETE_TOKEN_INVALID", "Use one exact workflow deletion ETag."
        ) from None
    return version, timestamp


async def require_empty_command(request: Request) -> None:
    async for chunk in request.stream():
        if chunk:
            raise APIError(422, "WORKFLOW_COMMAND_INVALID", "Send this command without a body.")


def draft_view(record: DraftRecord, impacts: list[str] | None = None) -> DraftView:
    validation = validate_workflow(record.definition)
    return DraftView(
        workflow_id=record.workflow_id,
        workspace_id=record.workspace_id,
        definition=record.definition,
        draft_edit_token=record.draft_edit_token,
        updated_at=record.updated_at,
        definition_hash=workflow_definition_hash(record.definition) if validation.valid else None,
        valid=validation.valid,
        issues=[
            {"code": issue.code, "path": issue.path, "message": issue.message}
            for issue in validation.issues[:100]
        ],
        impact_summary=impacts or [],
    )


def revision_view(record: RevisionRecord, kernel: ExecutionKernel | None = None) -> RevisionView:
    available = False
    if kernel is not None:
        try:
            kernel.verify_snapshot(
                record.definition,
                record.definition_hash,
                record.execution_hash,
                record.pinned_dependencies,
            )
        except (KernelError, OSError):
            pass
        else:
            available = True
    return RevisionView(
        **{
            name: getattr(record, name)
            for name in RevisionView.model_fields
            if name != "execution_available"
        },
        execution_available=available,
    )


def edit_token(request: Request) -> str:
    value = request.headers.get("If-Match")
    if value is None:
        raise APIError(428, "DRAFT_TOKEN_REQUIRED", "Send the exact draft ETag in If-Match.")
    try:
        if len(request.headers.getlist("If-Match")) != 1:
            raise ValueError
        token = value[1:-1]
        if value != '"' + str(UUID(token)) + '"':
            raise ValueError
    except (ValueError, AttributeError):
        raise APIError(
            422, "DRAFT_TOKEN_INVALID", "Use one exact strong quoted draft ETag."
        ) from None
    return token


def idempotency_key(request: Request) -> str:
    value = request.headers.get("Idempotency-Key", "")
    if len(request.headers.getlist("Idempotency-Key")) != 1 or not re.fullmatch(
        r"[A-Za-z0-9._:-]{1,128}", value
    ):
        raise APIError(422, "IDEMPOTENCY_KEY_REQUIRED", "Provide a valid Idempotency-Key.")
    return value


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


async def command_body[TModel: BaseModel](
    request: Request, model: type[TModel], *, max_bytes: int = MAX_COMMAND_BYTES
) -> TModel:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise APIError(415, "JSON_REQUIRED", "Send a JSON workflow command.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise APIError(413, "REQUEST_TOO_LARGE", "The workflow command is too large.")
        body.extend(chunk)
    try:
        data = json.loads(
            body,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
            parse_float=_finite_float,
        )
        return model.model_validate(data)
    except (ValueError, TypeError, RecursionError):
        raise APIError(
            422, "WORKFLOW_COMMAND_INVALID", "Provide a valid workflow command."
        ) from None


def workflow_router(
    service: WorkflowService, security: SessionSecurity, *, kernel: ExecutionKernel | None = None
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["workflows"])
    principal = security.current_principal
    mutation_headers = [
        {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
        for name in ("Origin", "X-CSRF-Token")
    ]

    def command_schema(model: type[BaseModel], headers: tuple[str, ...] = ()) -> dict[str, Any]:
        schema = model.model_json_schema(ref_template="#/$defs/{model}")
        definitions = schema.pop("$defs", {})

        def inline(value: Any) -> Any:
            if isinstance(value, dict):
                if "$ref" in value:
                    return inline(definitions[value["$ref"].rsplit("/", 1)[-1]])
                return {key: inline(item) for key, item in value.items() if key != "discriminator"}
            if isinstance(value, list):
                return [inline(item) for item in value]
            return value

        schema = inline(schema)
        return {
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": schema}},
            },
            "parameters": mutation_headers
            + [
                {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
                for name in headers
            ],
        }

    @router.get("/templates", response_model=list[TemplateVersionView])
    def templates(user: Annotated[Principal, Depends(principal)]) -> list[TemplateVersionView]:
        return service.template_versions()

    @router.post(
        "/templates/{template_version_id}/instantiate",
        response_model=CreatedWorkflow,
        status_code=201,
        openapi_extra=command_schema(InstantiateTemplateRequest, ("Idempotency-Key",)),
    )
    async def instantiate_template(
        request: Request,
        response: Response,
        template_version_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> CreatedWorkflow:
        security.check_csrf(request, user)
        key = idempotency_key(request)
        payload = await command_body(request, InstantiateTemplateRequest)
        workflow, draft = await run_in_threadpool(
            service.instantiate_template, user.user_id, template_version_id, payload, key
        )
        response.headers["Location"] = f"/api/v1/workflows/{workflow.id}"
        response.headers["ETag"] = '"' + draft.draft_edit_token + '"'
        return CreatedWorkflow(workflow=workflow_view(workflow), draft=draft_view(draft))

    @router.post(
        "/workspaces/{workspace_id}/workflows",
        response_model=CreatedWorkflow,
        status_code=201,
        openapi_extra=command_schema(CreateWorkflowRequest, ("Idempotency-Key",)),
    )
    async def create(
        request: Request,
        response: Response,
        workspace_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> CreatedWorkflow:
        security.check_csrf(request, user)
        key = idempotency_key(request)
        payload = await command_body(request, CreateWorkflowRequest)
        workflow, draft = await run_in_threadpool(
            service.create, user.user_id, workspace_id, payload, key
        )
        response.headers["Location"] = f"/api/v1/workflows/{workflow.id}"
        response.headers["ETag"] = '"' + draft.draft_edit_token + '"'
        return CreatedWorkflow(workflow=workflow_view(workflow), draft=draft_view(draft))

    @router.post(
        "/workspaces/{workspace_id}/workflow-import-preview",
        response_model=ImportPreviewView,
        openapi_extra=command_schema(ImportPreviewRequest),
    )
    async def preview_import(
        request: Request,
        workspace_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> ImportPreviewView:
        security.check_csrf(request, user)
        payload = await command_body(
            request, ImportPreviewRequest, max_bytes=MAX_IMPORT_REQUEST_BYTES
        )
        result = await run_in_threadpool(
            service.preview_import, user.user_id, workspace_id, payload.package_json
        )
        return ImportPreviewView(**result)

    @router.post(
        "/workspaces/{workspace_id}/workflow-imports",
        response_model=CreatedWorkflow,
        status_code=201,
        openapi_extra=command_schema(ImportWorkflowRequest, ("Idempotency-Key",)),
    )
    async def import_workflow(
        request: Request,
        response: Response,
        workspace_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> CreatedWorkflow:
        security.check_csrf(request, user)
        key = idempotency_key(request)
        payload = await command_body(
            request, ImportWorkflowRequest, max_bytes=MAX_IMPORT_REQUEST_BYTES
        )
        workflow, draft = await run_in_threadpool(
            service.import_workflow, user.user_id, workspace_id, payload, key
        )
        response.headers["Location"] = f"/api/v1/workflows/{workflow.id}"
        response.headers["ETag"] = '"' + draft.draft_edit_token + '"'
        return CreatedWorkflow(workflow=workflow_view(workflow), draft=draft_view(draft))

    @router.get("/workspaces/{workspace_id}/workflows", response_model=list[WorkflowLibraryView])
    def library(
        workspace_id: UUID,
        user: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
        before: UUID | None = None,
        state: LibraryState = "active",
    ) -> list[WorkflowLibraryView]:
        return [
            library_view(record)
            for record in service.repository.list_library(
                user.user_id, workspace_id, limit, before, state
            )
        ]

    if_match_header = {
        "name": "If-Match",
        "in": "header",
        "required": True,
        "schema": {"type": "string"},
    }
    lifecycle_headers = mutation_headers + [
        if_match_header,
        {"name": "Idempotency-Key", "in": "header", "required": True, "schema": {"type": "string"}},
    ]

    async def change_lifecycle(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Principal,
        *,
        archived: bool,
    ) -> LifecycleView:
        security.check_csrf(request, user)
        key, version = idempotency_key(request), lifecycle_version(request)
        await require_empty_command(request)
        record = await run_in_threadpool(
            service.transition_lifecycle, user.user_id, workflow_id, version, archived, key
        )
        response.headers["ETag"] = lifecycle_etag(record.lifecycle_version)
        return lifecycle_view(record)

    @router.post(
        "/workflows/{workflow_id}/archive",
        response_model=LifecycleView,
        openapi_extra={"parameters": lifecycle_headers},
    )
    async def archive(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> LifecycleView:
        return await change_lifecycle(request, response, workflow_id, user, archived=True)

    @router.post(
        "/workflows/{workflow_id}/unarchive",
        response_model=LifecycleView,
        openapi_extra={"parameters": lifecycle_headers},
    )
    async def unarchive(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> LifecycleView:
        return await change_lifecycle(request, response, workflow_id, user, archived=False)

    @router.get("/workflows/{workflow_id}", response_model=WorkflowView)
    def metadata(workflow_id: UUID, user: Annotated[Principal, Depends(principal)]) -> WorkflowView:
        workflow, _ = service.repository.get(user.user_id, workflow_id)
        return workflow_view(workflow)

    @router.delete(
        "/workflows/{workflow_id}",
        status_code=204,
        response_class=Response,
        openapi_extra={"parameters": mutation_headers + [if_match_header]},
    )
    async def delete(
        request: Request, workflow_id: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> Response:
        security.check_csrf(request, user)
        version, updated_at = deletion_precondition(request)
        await require_empty_command(request)
        await run_in_threadpool(
            service.repository.delete, user.user_id, workflow_id, version, updated_at
        )
        return Response(status_code=204)

    @router.get("/workflows/{workflow_id}/draft", response_model=DraftView)
    def draft(
        response: Response, workflow_id: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> DraftView:
        _, record = service.repository.get(user.user_id, workflow_id)
        response.headers["ETag"] = '"' + record.draft_edit_token + '"'
        return draft_view(record)

    @router.patch(
        "/workflows/{workflow_id}/draft",
        response_model=DraftView,
        openapi_extra=command_schema(PatchRequest, ("If-Match",)),
    )
    async def edit(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> DraftView:
        security.check_csrf(request, user)
        token = edit_token(request)
        payload = await command_body(request, PatchRequest)
        record, impacts = await run_in_threadpool(
            service.edit, user.user_id, workflow_id, token, payload
        )
        response.headers["ETag"] = '"' + record.draft_edit_token + '"'
        return draft_view(record, impacts)

    @router.post(
        "/workflows/{workflow_id}/validate", openapi_extra={"parameters": mutation_headers}
    )
    def validate(
        request: Request, workflow_id: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> dict[str, Any]:
        security.check_csrf(request, user)
        return service.validation(user.user_id, workflow_id)

    @router.post(
        "/workflows/{workflow_id}/publish",
        response_model=RevisionView,
        status_code=201,
        openapi_extra={
            "parameters": mutation_headers
            + [
                {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
                for name in ("If-Match", "Idempotency-Key")
            ]
        },
    )
    def publish(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> RevisionView:
        security.check_csrf(request, user)
        record = service.publish(
            user.user_id, workflow_id, edit_token(request), idempotency_key(request)
        )
        response.headers["Location"] = (
            f"/api/v1/workflows/{workflow_id}/revisions/{record.revision}"
        )
        return revision_view(record, kernel)

    @router.get("/workflows/{workflow_id}/revisions", response_model=list[RevisionView])
    def history(
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
        before: int | None = Query(None, ge=1),
    ) -> list[RevisionView]:
        return [
            revision_view(record, kernel)
            for record in service.repository.list_revisions(
                user.user_id, workflow_id, limit, before
            )
        ]

    @router.get("/workflows/{workflow_id}/revisions/{revision}", response_model=RevisionView)
    def revision(
        workflow_id: UUID,
        revision: Annotated[int, Path(ge=1)],
        user: Annotated[Principal, Depends(principal)],
    ) -> RevisionView:
        return revision_view(
            service.repository.get_revision(user.user_id, workflow_id, revision), kernel
        )

    @router.get("/workflows/{workflow_id}/export")
    def export(
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
        revision: int | None = Query(None, ge=1),
    ) -> dict[str, Any]:
        response.headers["Content-Disposition"] = 'attachment; filename="workflow.json"'
        response.headers["X-Content-Type-Options"] = "nosniff"
        return service.export(user.user_id, workflow_id, revision)

    return router
