"""Owner-reviewed workspace deletion requests and safe retained status."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.planning import job_version
from conceptflowai.api.scheduling import _schema
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.config import Settings
from conceptflowai.operations.repository import OperationsRepository
from conceptflowai.workflows.service import command_hash


class WorkspaceDeletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: Literal["DELETE"]


class WorkspaceDeletionPlanView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    workspace_id: UUID
    workspace_name: str = ""
    lifecycle_state: str
    lifecycle_version: int
    policy_version: str
    record_counts: dict[str, int]
    active_work: dict[str, int]
    artifact_pin_count: int
    uncertain_effects: int
    max_upload_capability_expires_at: datetime | None
    max_worker_deadline_at: datetime | None
    download_capability_max_seconds: int
    observed_at: datetime
    outstanding_max_capability_expiry: datetime
    plan_hash: str
    request_enabled: bool = False
    backup_retention_notice: str = ""


class WorkspaceDeletionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    generation: UUID
    policy_version: str
    state: str
    phase: str
    state_version: int
    plan_hash: str
    requested_at: datetime
    not_before: datetime
    backup_retention_notice: str = ""


def operations_router(
    settings: Settings, repository: OperationsRepository, security: SessionSecurity
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["workspace operations"])
    principal = security.current_principal

    @router.get(
        "/workspaces/{workspace_id}/deletion-plan", response_model=WorkspaceDeletionPlanView
    )
    async def plan(
        workspace_id: UUID,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> WorkspaceDeletionPlanView:
        record = await run_in_threadpool(repository.plan, actor.user_id, workspace_id)
        result = WorkspaceDeletionPlanView.model_validate(record)
        result.request_enabled = settings.workspace_deletion_requests_enabled
        result.backup_retention_notice = settings.backup_retention_notice
        response.headers["ETag"] = f'"{result.lifecycle_version}"'
        return result

    @router.get("/workspaces/{workspace_id}/deletion", response_model=WorkspaceDeletionView | None)
    async def status(
        workspace_id: UUID,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> WorkspaceDeletionView | None:
        record = await run_in_threadpool(repository.status, actor.user_id, workspace_id)
        if record is None:
            return None
        result = WorkspaceDeletionView.model_validate(record)
        result.backup_retention_notice = settings.backup_retention_notice
        response.headers["ETag"] = f'"{result.state_version}"'
        return result

    @router.post(
        "/workspaces/{workspace_id}/deletion",
        response_model=WorkspaceDeletionView,
        status_code=202,
        openapi_extra=_schema(WorkspaceDeletionRequest, "If-Match", "Idempotency-Key"),
    )
    async def request_deletion(
        request: Request,
        response: Response,
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> WorkspaceDeletionView:
        security.check_csrf(request, actor)
        payload = await command_body(request, WorkspaceDeletionRequest, max_bytes=1024)
        if not settings.workspace_deletion_requests_enabled:
            raise APIError(
                503,
                "WORKSPACE_DELETION_DISABLED",
                "Workspace deletion requests need operator setup.",
            )
        try:
            expected = job_version(request, code_prefix="WORKSPACE")
        except APIError as error:
            raise APIError(
                error.status, error.code, "Send the exact reviewed workspace ETag in If-Match."
            ) from None
        record = await run_in_threadpool(
            repository.request,
            actor.user_id,
            workspace_id,
            expected,
            payload.plan_hash,
            idempotency_key(request),
            command_hash(payload.model_dump(mode="json")),
        )
        result = WorkspaceDeletionView.model_validate(record)
        result.backup_retention_notice = settings.backup_retention_notice
        response.headers["ETag"] = f'"{result.state_version}"'
        response.headers["Location"] = f"/api/v1/workspaces/{workspace_id}/deletion"
        return result

    return router
