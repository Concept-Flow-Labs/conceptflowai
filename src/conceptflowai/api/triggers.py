"""Owned trigger commands and bearer-only, bounded JSON webhook admission."""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, RootModel
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.planning import job_version
from conceptflowai.api.scheduling import _schema
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.scheduling.recurrence import Recurrence, next_occurrences
from conceptflowai.triggers.repository import JsonTriggerError
from conceptflowai.triggers.service import (
    ActivateTriggerRequest,
    CreateTriggerRequest,
    JsonTriggerService,
)


class JsonTriggerView(BaseModel):
    model_config = ConfigDict(from_attributes=True, hide_input_in_errors=True)
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    workflow_id: UUID
    revision: int
    name: str = Field(repr=False)
    kind: Literal["webhook", "timer"]
    definition_hash: str
    execution_hash: str
    input_schema_hash: str
    scope_hash: str
    inputs: dict[str, Any] = Field(repr=False)
    recurrence: Recurrence | None
    state: str
    state_version: int
    next_due_at: datetime | None
    authorized_at: datetime | None
    error_code: str | None
    run_timeout_seconds: int
    max_active_runs: int
    max_artifact_bytes: int
    misfire_grace_seconds: int
    created_at: datetime
    updated_at: datetime


class CreatedJsonTriggerView(JsonTriggerView):
    webhook_token: str | None = Field(repr=False)


class JsonTriggerAdmissionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    run_id: UUID
    state: str
    revision: int
    execution_hash: str
    replayed: bool


class TriggerPreviewView(BaseModel):
    occurrences: list[datetime]


class HookInputs(RootModel[dict[str, Any]]):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)


async def _call[T](operation: Callable[..., T], *args: Any) -> T:
    try:
        return await run_in_threadpool(operation, *args)
    except JsonTriggerError as error:
        raise APIError(error.status, error.code, error.message) from None


def _headers(*names: str) -> dict[str, Any]:
    return {
        "parameters": [
            {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
            for name in names
        ]
    }


def trigger_router(service: JsonTriggerService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["JSON triggers"])
    principal = security.current_principal

    @router.get("/workflows/{workflow_id}/triggers", response_model=list[JsonTriggerView])
    async def listing(
        workflow_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
    ) -> list[JsonTriggerView]:
        rows = await _call(service.repository.list_triggers, actor.user_id, workflow_id, limit)
        return [JsonTriggerView.model_validate(row) for row in rows]

    @router.post(
        "/workflows/{workflow_id}/triggers",
        response_model=CreatedJsonTriggerView,
        status_code=201,
        openapi_extra=_schema(CreateTriggerRequest, "Idempotency-Key"),
    )
    async def create(
        request: Request,
        response: Response,
        workflow_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> CreatedJsonTriggerView:
        security.check_csrf(request, actor)
        payload = await command_body(request, CreateTriggerRequest, max_bytes=262_144)
        result = await _call(
            service.create, actor.user_id, workflow_id, payload, idempotency_key(request)
        )
        response.headers["ETag"] = f'"{result.trigger.state_version}"'
        response.headers["Location"] = f"/api/v1/triggers/{result.trigger.id}"
        return CreatedJsonTriggerView(
            **JsonTriggerView.model_validate(result.trigger).model_dump(),
            webhook_token=result.webhook_token,
        )

    @router.get("/triggers/{trigger_id}", response_model=JsonTriggerView)
    async def get(
        trigger_id: UUID,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> JsonTriggerView:
        row = await _call(service.repository.get, actor.user_id, trigger_id)
        response.headers["ETag"] = f'"{row.state_version}"'
        return JsonTriggerView.model_validate(row)

    @router.get("/triggers/{trigger_id}/preview", response_model=TriggerPreviewView)
    async def preview(
        trigger_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        count: int = Query(5, ge=1, le=20),
    ) -> TriggerPreviewView:
        row = await _call(service.repository.get, actor.user_id, trigger_id)
        if row.kind != "timer":
            raise APIError(422, "JSON_TRIGGER_NOT_TIMER", "Only timers have recurring occurrences.")
        return TriggerPreviewView(
            occurrences=list(
                next_occurrences(
                    Recurrence.model_validate(row.recurrence),
                    datetime.now(UTC),
                    count,
                )
            )
        )

    @router.post(
        "/triggers/{trigger_id}/activate",
        response_model=JsonTriggerView,
        openapi_extra=_schema(ActivateTriggerRequest, "If-Match", "Idempotency-Key"),
    )
    async def activate(
        request: Request,
        response: Response,
        trigger_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> JsonTriggerView:
        security.check_csrf(request, actor)
        payload = await command_body(request, ActivateTriggerRequest, max_bytes=4096)
        row = await _call(
            service.transition,
            actor.user_id,
            trigger_id,
            "activate",
            job_version(request, code_prefix="JSON_TRIGGER"),
            idempotency_key(request),
            payload.scope_hash,
        )
        response.headers["ETag"] = f'"{row.state_version}"'
        return JsonTriggerView.model_validate(row)

    async def disable(
        request: Request,
        response: Response,
        trigger_id: UUID,
        actor: Principal,
        action: Literal["pause", "revoke"],
    ) -> JsonTriggerView:
        security.check_csrf(request, actor)
        async for chunk in request.stream():
            if chunk:
                raise APIError(422, "JSON_TRIGGER_BODY_UNEXPECTED", "This command has no body.")
        row = await _call(
            service.transition,
            actor.user_id,
            trigger_id,
            action,
            job_version(request, code_prefix="JSON_TRIGGER"),
            idempotency_key(request),
        )
        response.headers["ETag"] = f'"{row.state_version}"'
        return JsonTriggerView.model_validate(row)

    @router.post(
        "/triggers/{trigger_id}/pause",
        response_model=JsonTriggerView,
        openapi_extra=_headers("Origin", "X-CSRF-Token", "If-Match", "Idempotency-Key"),
    )
    async def pause(
        request: Request,
        response: Response,
        trigger_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> JsonTriggerView:
        return await disable(request, response, trigger_id, actor, "pause")

    @router.post(
        "/triggers/{trigger_id}/revoke",
        response_model=JsonTriggerView,
        openapi_extra=_headers("Origin", "X-CSRF-Token", "If-Match", "Idempotency-Key"),
    )
    async def revoke(
        request: Request,
        response: Response,
        trigger_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> JsonTriggerView:
        return await disable(request, response, trigger_id, actor, "revoke")

    @router.post(
        "/hooks/{trigger_id}",
        response_model=JsonTriggerAdmissionView,
        status_code=202,
        openapi_extra={
            **_headers("Authorization", "Idempotency-Key"),
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": HookInputs.model_json_schema()}},
            },
        },
    )
    async def hook(request: Request, trigger_id: UUID) -> JsonTriggerAdmissionView:
        authorization = request.headers.getlist("Authorization")
        if len(authorization) != 1:
            raise APIError(401, "JSON_TRIGGER_UNAUTHORIZED", "Provide the webhook bearer token.")
        scheme, separator, token = authorization[0].partition(" ")
        if (
            not separator
            or scheme.lower() != "bearer"
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
        ):
            raise APIError(401, "JSON_TRIGGER_UNAUTHORIZED", "Provide the webhook bearer token.")
        payload = await command_body(request, HookInputs, max_bytes=262_144)
        result = await _call(
            service.invoke, trigger_id, token, payload.root, idempotency_key(request)
        )
        return JsonTriggerAdmissionView.model_validate(result)

    return router
