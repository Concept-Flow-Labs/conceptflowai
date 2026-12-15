"""Private planning jobs and explicitly reviewed draft application."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import (
    DraftView,
    WorkflowView,
    command_body,
    draft_view,
    idempotency_key,
    workflow_view,
)
from conceptflowai.auth.models import Principal
from conceptflowai.planning.branching import (
    AUTHORING_VERSIONS,
    WORKFLOW_QUESTION_SUMMARY,
    has_internal_planning_feedback,
    valid_workflow_questions,
)
from conceptflowai.planning.domain import PlanningResultView, internal_planning_questions
from conceptflowai.planning.repository import PlanningJobRecord
from conceptflowai.planning.service import (
    ApplyRequest,
    ClarificationRequest,
    PlanningRequest,
    PlanningService,
)
from conceptflowai.tenancy.repository import TenancyRepository


class PlanningModelView(BaseModel):
    id: str
    label: str


class PlanningProviderView(BaseModel):
    id: str
    label: str
    models: list[PlanningModelView]
    external_processing: bool
    structured_output: bool
    streaming: bool


class PlanningJobView(BaseModel):
    id: UUID
    workspace_id: UUID
    workflow_id: UUID
    target_workflow_id: UUID | None
    parent_job_id: UUID | None
    provider: str
    model: str
    policy_version: str
    state: str
    state_version: int
    attempts: int
    max_attempts: int
    result_kind: str | None
    result_hash: str | None
    preview_source: str | None = None
    result: PlanningResultView | None
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    retain_until: datetime
    applied_workflow_id: UUID | None
    applied_draft_edit_token: str | None
    charged_tokens: int
    reserved_tokens: int
    charged_cost_microusd: int | None
    reserved_cost_microusd: int | None
    cost_mode: str
    usage_anomaly: bool


class AppliedPlanView(BaseModel):
    job: PlanningJobView
    workflow: WorkflowView
    draft: DraftView


def job_view(record: PlanningJobRecord) -> PlanningJobView:
    view = PlanningJobView(
        **{field: getattr(record, field) for field in PlanningJobView.model_fields}
    )
    result = view.result
    if result is None:
        return view
    authoring = record.prompt_version in AUTHORING_VERSIONS
    if internal_planning_questions(result.questions) or (
        authoring
        and (
            has_internal_planning_feedback(result)
            or (result.kind == "clarification" and not valid_workflow_questions(result.questions))
        )
    ):
        return view.model_copy(
            update={
                "result": None,
                "result_kind": None,
                "result_hash": None,
                "error_code": "PLANNING_CLARIFICATION_INVALID",
            }
        )
    if authoring and result.kind == "clarification":
        view.result = result.model_copy(
            update={"summary": WORKFLOW_QUESTION_SUMMARY, "assumptions": [], "blockers": []}
        )
    return view


def job_version(request: Request, *, code_prefix: str = "PLANNING") -> int:
    values = request.headers.getlist("If-Match")
    if not values:
        raise APIError(428, code_prefix + "_VERSION_REQUIRED", "Send the exact planning job ETag.")
    if len(values) != 1 or not values[0].startswith('"') or not values[0].endswith('"'):
        raise APIError(422, code_prefix + "_VERSION_INVALID", "Use one exact planning job ETag.")
    value = values[0][1:-1]
    if not value.isascii() or not value.isdigit() or not 1 <= len(value) <= 10:
        raise APIError(422, code_prefix + "_VERSION_INVALID", "Use one exact planning job ETag.")
    version = int(value)
    if value != str(version) or version < 1 or version > 2_147_483_647:
        raise APIError(422, code_prefix + "_VERSION_INVALID", "Use one exact planning job ETag.")
    return version


def _schema(model: type[BaseModel], *headers: str) -> dict[str, Any]:
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def inline(value: Any) -> Any:
        if isinstance(value, dict):
            if "$ref" in value:
                return inline(definitions[value["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(child) for key, child in value.items()}
        if isinstance(value, list):
            return [inline(child) for child in value]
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


def planning_router(service: PlanningService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["planning"])
    principal = security.current_principal

    @router.get("/planning/providers", response_model=list[PlanningProviderView])
    async def providers(
        actor: Annotated[Principal, Depends(principal)],
        workspace_id: UUID | None = None,
    ) -> list[PlanningProviderView]:
        if workspace_id is not None:
            access = await run_in_threadpool(
                TenancyRepository(service.repository.engine).get_workspace,
                actor.user_id,
                workspace_id,
            )
            if access is None:
                raise APIError(404, "PLANNING_NOT_FOUND", "Workspace not found.")
        return [
            PlanningProviderView(
                id=provider.id,
                label=provider.label,
                models=[
                    PlanningModelView(id=model.id, label=model.label) for model in provider.models
                ],
                external_processing=provider.external_processing,
                structured_output=True,
                streaming=True,
            )
            for provider in service.settings.provider_policies()
            if not (
                provider.external_processing
                and workspace_id in service.settings.planning_external_workspace_denylist
            )
        ]

    @router.post(
        "/workspaces/{workspace_id}/planning/jobs",
        response_model=PlanningJobView,
        status_code=202,
        openapi_extra=_schema(PlanningRequest, "Idempotency-Key"),
    )
    async def create(
        workspace_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> PlanningJobView:
        security.check_csrf(request, actor)
        body = await command_body(request, PlanningRequest)
        record = await run_in_threadpool(
            service.accept, actor.user_id, workspace_id, body, idempotency_key(request)
        )
        response.headers["ETag"] = f'"{record.state_version}"'
        return job_view(record)

    @router.get("/workspaces/{workspace_id}/planning/jobs", response_model=list[PlanningJobView])
    async def jobs(
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: Annotated[int, Query(ge=1, le=50)] = 50,
    ) -> list[PlanningJobView]:
        records = await run_in_threadpool(
            service.repository.list_jobs, actor.user_id, workspace_id, limit=limit
        )
        return [job_view(record) for record in records]

    @router.get("/planning/jobs/{job_id}", response_model=PlanningJobView)
    async def job(
        job_id: UUID, response: Response, actor: Annotated[Principal, Depends(principal)]
    ) -> PlanningJobView:
        record = await run_in_threadpool(service.repository.get, actor.user_id, job_id)
        response.headers["ETag"] = f'"{record.state_version}"'
        return job_view(record)

    @router.post("/planning/jobs/{job_id}/cancel", response_model=PlanningJobView)
    async def cancel(
        job_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> PlanningJobView:
        security.check_csrf(request, actor)
        record = await run_in_threadpool(
            service.repository.cancel, actor.user_id, job_id, job_version(request)
        )
        response.headers["ETag"] = f'"{record.state_version}"'
        return job_view(record)

    @router.post(
        "/planning/jobs/{job_id}/clarify",
        response_model=PlanningJobView,
        status_code=202,
        openapi_extra=_schema(ClarificationRequest, "Idempotency-Key"),
    )
    async def clarify(
        job_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> PlanningJobView:
        security.check_csrf(request, actor)
        body = await command_body(request, ClarificationRequest, max_bytes=16_384)
        record = await run_in_threadpool(
            service.clarify, actor.user_id, job_id, body, idempotency_key(request)
        )
        response.headers["ETag"] = f'"{record.state_version}"'
        return job_view(record)

    @router.post(
        "/planning/jobs/{job_id}/apply",
        response_model=AppliedPlanView,
        openapi_extra=_schema(ApplyRequest, "If-Match"),
    )
    async def apply(
        job_id: UUID, request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> AppliedPlanView:
        security.check_csrf(request, actor)
        body = await command_body(request, ApplyRequest, max_bytes=1024)
        record = await run_in_threadpool(
            service.apply, actor.user_id, job_id, job_version(request), body.result_hash
        )
        assert record.applied_workflow_id is not None
        workflow, draft = await run_in_threadpool(
            service.workflows.get, actor.user_id, record.applied_workflow_id
        )
        return AppliedPlanView(
            job=job_view(record), workflow=workflow_view(workflow), draft=draft_view(draft)
        )

    return router
