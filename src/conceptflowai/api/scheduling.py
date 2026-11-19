"""Private collection enrollment and explicitly activated recurring authority."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.planning import job_version
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.scheduling.recurrence import Recurrence
from conceptflowai.scheduling.service import (
    ActivationRequest,
    BindingRequest,
    CollectionRequest,
    EnrollRequest,
    PreviewRequest,
    PreviewView,
    SchedulingService,
)


class _View(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class InputCollectionView(_View):
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str
    source_format: Literal["csv", "xlsx"]
    required_columns: list[str]
    sheet_name: str | None
    header_row: int
    max_size_bytes: int
    policy_version: int
    policy_hash: str
    state: str
    state_version: int
    created_at: datetime
    updated_at: datetime


class InputItemView(_View):
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    collection_id: UUID
    artifact_id: UUID
    artifact_sha256: str
    artifact_size_bytes: int
    row_count: int
    media_type: str
    columns: list[str]
    state: str
    state_version: int
    reserved_run_id: UUID | None
    error_code: str | None
    consumed_at: datetime | None
    finalized_at: datetime
    created_at: datetime
    updated_at: datetime


class ScheduleView(_View):
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    collection_id: UUID
    collection_policy_version: int
    collection_policy_hash: str
    source_node_id: str
    input_pointer: str
    recurrence: Recurrence
    run_timeout_seconds: int
    max_active_runs: int
    max_artifact_bytes: int
    misfire_grace_seconds: int
    scope_hash: str
    state: str
    state_version: int
    next_due_at: datetime | None
    authorized_at: datetime | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class ScheduleOccurrenceView(_View):
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    binding_id: UUID
    binding_version: int
    scheduled_for: datetime
    state: str
    skipped_count: int
    error_code: str | None
    run_id: UUID | None
    item_id: UUID | None
    created_at: datetime


def _schema(model: type[BaseModel], *headers: str) -> dict[str, Any]:
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def inline(value: Any) -> Any:
        if isinstance(value, dict):
            if "$ref" in value:
                return inline(definitions[value["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(item) for key, item in value.items() if key != "discriminator"}
        if isinstance(value, list):
            return [inline(item) for item in value]
        return value

    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": inline(schema)}},
        },
        "parameters": [
            {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
            for name in ("Origin", "X-CSRF-Token", *headers)
        ],
    }


def scheduling_router(service: SchedulingService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["schedules and inputs"])
    principal = security.current_principal
    repository = service.repository

    def version(request: Request) -> int:
        try:
            return job_version(request, code_prefix="SCHEDULE")
        except APIError as error:
            raise APIError(
                error.status, error.code, "Send one exact current resource ETag in If-Match."
            ) from None

    def etag(response: Response, state_version: int) -> None:
        response.headers["ETag"] = f'"{state_version}"'

    @router.get(
        "/workspaces/{workspace_id}/input-collections", response_model=list[InputCollectionView]
    )
    async def collections(
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
    ) -> list[InputCollectionView]:
        rows = await run_in_threadpool(
            repository.list_collections, actor.user_id, workspace_id, limit
        )
        return [InputCollectionView.model_validate(row) for row in rows]

    @router.post(
        "/workspaces/{workspace_id}/input-collections",
        response_model=InputCollectionView,
        status_code=201,
        openapi_extra=_schema(CollectionRequest, "Idempotency-Key"),
    )
    async def create_collection(
        request: Request,
        response: Response,
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> InputCollectionView:
        security.check_csrf(request, actor)
        payload = await command_body(request, CollectionRequest, max_bytes=32_768)
        row = await run_in_threadpool(
            service.create_collection,
            actor.user_id,
            workspace_id,
            payload,
            idempotency_key(request),
        )
        etag(response, row.state_version)
        response.headers["Location"] = f"/api/v1/input-collections/{row.id}"
        return InputCollectionView.model_validate(row)

    @router.get("/input-collections/{collection_id}", response_model=InputCollectionView)
    async def collection(
        collection_id: UUID,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> InputCollectionView:
        row = await run_in_threadpool(repository.get_collection, actor.user_id, collection_id)
        etag(response, row.state_version)
        return InputCollectionView.model_validate(row)

    @router.post("/input-collections/{collection_id}/pause", response_model=InputCollectionView)
    async def pause_collection(
        request: Request,
        response: Response,
        collection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> InputCollectionView:
        security.check_csrf(request, actor)
        row = await run_in_threadpool(
            repository.pause_collection, actor.user_id, collection_id, version(request)
        )
        etag(response, row.state_version)
        return InputCollectionView.model_validate(row)

    @router.post("/input-collections/{collection_id}/resume", response_model=InputCollectionView)
    async def resume_collection(
        request: Request,
        response: Response,
        collection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> InputCollectionView:
        security.check_csrf(request, actor)
        row = await run_in_threadpool(
            service.resume_collection, actor.user_id, collection_id, version(request)
        )
        etag(response, row.state_version)
        return InputCollectionView.model_validate(row)

    @router.get("/input-collections/{collection_id}/items", response_model=list[InputItemView])
    async def items(
        collection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
        after: UUID | None = None,
        artifact_sha256: str | None = Query(None, pattern=r"^[0-9a-f]{64}$"),
    ) -> list[InputItemView]:
        rows = await run_in_threadpool(
            repository.list_items,
            actor.user_id,
            collection_id,
            limit,
            after=after,
            artifact_sha256=artifact_sha256,
        )
        return [InputItemView.model_validate(row) for row in rows]

    @router.post(
        "/input-collections/{collection_id}/items",
        response_model=InputItemView,
        status_code=201,
        openapi_extra=_schema(EnrollRequest, "Idempotency-Key"),
    )
    async def enroll(
        request: Request,
        response: Response,
        collection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> InputItemView:
        security.check_csrf(request, actor)
        payload = await command_body(request, EnrollRequest, max_bytes=1024)
        row = await run_in_threadpool(
            service.enroll, actor.user_id, collection_id, payload, idempotency_key(request)
        )
        etag(response, row.state_version)
        return InputItemView.model_validate(row)

    @router.post("/input-items/{item_id}/release", response_model=InputItemView)
    async def release(
        request: Request,
        response: Response,
        item_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> InputItemView:
        security.check_csrf(request, actor)
        row = await run_in_threadpool(
            repository.release_item, actor.user_id, item_id, version(request)
        )
        etag(response, row.state_version)
        return InputItemView.model_validate(row)

    @router.post(
        "/schedules/preview", response_model=PreviewView, openapi_extra=_schema(PreviewRequest)
    )
    async def preview(
        request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> PreviewView:
        security.check_csrf(request, actor)
        payload = await command_body(request, PreviewRequest, max_bytes=8192)
        return await run_in_threadpool(service.preview, payload)

    @router.get("/workspaces/{workspace_id}/schedules", response_model=list[ScheduleView])
    async def schedules(
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
        workflow_id: UUID | None = None,
    ) -> list[ScheduleView]:
        rows = await run_in_threadpool(
            repository.list_bindings, actor.user_id, workspace_id, limit, workflow_id=workflow_id
        )
        return [ScheduleView.model_validate(row) for row in rows]

    @router.post(
        "/workspaces/{workspace_id}/schedules",
        response_model=ScheduleView,
        status_code=201,
        openapi_extra=_schema(BindingRequest, "Idempotency-Key"),
    )
    async def create_schedule(
        request: Request,
        response: Response,
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ScheduleView:
        security.check_csrf(request, actor)
        payload = await command_body(request, BindingRequest, max_bytes=8192)
        row = await run_in_threadpool(
            service.create_binding, actor.user_id, workspace_id, payload, idempotency_key(request)
        )
        etag(response, row.state_version)
        response.headers["Location"] = f"/api/v1/schedules/{row.id}"
        return ScheduleView.model_validate(row)

    @router.get("/schedules/{binding_id}", response_model=ScheduleView)
    async def schedule(
        binding_id: UUID,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ScheduleView:
        row = await run_in_threadpool(repository.get_binding, actor.user_id, binding_id)
        etag(response, row.state_version)
        return ScheduleView.model_validate(row)

    @router.post(
        "/schedules/{binding_id}/activate",
        response_model=ScheduleView,
        openapi_extra=_schema(ActivationRequest, "If-Match"),
    )
    async def activate(
        request: Request,
        response: Response,
        binding_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ScheduleView:
        security.check_csrf(request, actor)
        payload = await command_body(request, ActivationRequest, max_bytes=1024)
        row = await run_in_threadpool(
            service.activate, actor.user_id, binding_id, version(request), payload
        )
        etag(response, row.state_version)
        return ScheduleView.model_validate(row)

    @router.post("/schedules/{binding_id}/pause", response_model=ScheduleView)
    async def pause(
        request: Request,
        response: Response,
        binding_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ScheduleView:
        security.check_csrf(request, actor)
        row = await run_in_threadpool(
            repository.pause_binding, actor.user_id, binding_id, version(request)
        )
        etag(response, row.state_version)
        return ScheduleView.model_validate(row)

    @router.get("/schedules/{binding_id}/occurrences", response_model=list[ScheduleOccurrenceView])
    async def occurrences(
        binding_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
        before: UUID | None = None,
    ) -> list[ScheduleOccurrenceView]:
        rows = await run_in_threadpool(
            repository.list_occurrences, actor.user_id, binding_id, limit, before=before
        )
        return [ScheduleOccurrenceView.model_validate(row) for row in rows]

    return router
