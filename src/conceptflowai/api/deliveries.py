"""Reviewed post-run notices, separate from successful report execution."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.planning import _schema, job_version
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.delivery.domain import (
    DeliveryDecisionRequest,
    PrepareDeliveryRequest,
    StandingAuthorizationRequest,
)
from conceptflowai.delivery.repository import DeliveryEffectRecord, StandingAuthorizationRecord
from conceptflowai.delivery.service import DeliveryService
from conceptflowai.workflows.documents import canonical_hash


class DeliveryProviderView(BaseModel):
    id: str
    label: str
    profile: str
    sender: str
    sender_identity_hash: str
    policy_version: str
    template_version: str
    available: bool
    reason_code: str | None


class DeliveryTemplateView(BaseModel):
    version: str
    subject: str
    text_body: str
    app_link_pattern: str


class DeliverySetupView(BaseModel):
    enabled: bool
    reason_code: str | None
    verified_recipient: str | None
    providers: list[DeliveryProviderView]
    template: DeliveryTemplateView


class DeliveryPayloadView(BaseModel):
    template_version: str
    sender: str
    recipient: str
    subject: str
    text_body: str
    app_link: str
    message_id: str
    created_at: str
    html_body: None = None
    attachments: list[Any] = Field(default_factory=list, max_length=0)


class DeliveryEffectView(BaseModel):
    id: UUID
    workspace_id: UUID
    run_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    artifact_id: UUID
    artifact_sha256: str
    artifact_expires_at: datetime
    recipient_binding_id: UUID
    provider: str
    sender_identity_hash: str
    template_version: str
    standing_authorization_id: UUID | None
    payload_hash: str
    payload: DeliveryPayloadView
    state: str
    state_version: int
    attempts: int
    max_attempts: int
    cancel_requested: bool
    reconcile_requested: bool
    reconciliation_attempts: int
    error_code: str | None
    approval_expires_at: datetime
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None


class StandingAuthorizationView(BaseModel):
    id: UUID
    workspace_id: UUID
    workflow_id: UUID
    revision: int
    execution_hash: str
    recipient_binding_id: UUID
    recipient: str
    sender: str
    provider: str
    sender_identity_hash: str
    template_version: str
    scope_hash: str
    daily_limit: int
    max_uses: int
    used_count: int
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    state_version: int


class DeliveryEventView(BaseModel):
    sequence: int
    event_type: str
    state: str
    error_code: str | None
    created_at: datetime


class DeliveryAttemptView(BaseModel):
    id: UUID
    effect_id: UUID
    number: int
    kind: str
    state: str
    provider_message_id: str | None
    provider_request_id: str | None
    receipt: dict[str, Any] | None
    started_at: datetime
    dispatch_started_at: datetime | None
    finished_at: datetime | None


def effect_view(record: DeliveryEffectRecord) -> DeliveryEffectView:
    return DeliveryEffectView(
        **{name: getattr(record, name) for name in DeliveryEffectView.model_fields}
    )


def standing_view(record: StandingAuthorizationRecord) -> StandingAuthorizationView:
    return StandingAuthorizationView(
        **{name: getattr(record, name) for name in StandingAuthorizationView.model_fields}
    )


def delivery_router(service: DeliveryService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["delivery"])
    principal = security.current_principal

    def view(record: DeliveryEffectRecord, response: Response) -> DeliveryEffectView:
        response.headers["ETag"] = f'"{record.state_version}"'
        return effect_view(record)

    @router.get("/workspaces/{workspace_id}/delivery/policies", response_model=DeliverySetupView)
    async def setup(
        workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> DeliverySetupView:
        return DeliverySetupView(
            **await run_in_threadpool(service.setup, actor.user_id, workspace_id)
        )

    @router.post(
        "/runs/{run_id}/deliveries",
        response_model=DeliveryEffectView,
        status_code=201,
        openapi_extra=_schema(PrepareDeliveryRequest, "Idempotency-Key"),
    )
    async def prepare(
        run_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> DeliveryEffectView:
        security.check_csrf(request, actor)
        body = await command_body(request, PrepareDeliveryRequest, max_bytes=2048)
        return view(
            await run_in_threadpool(
                service.prepare, actor.user_id, run_id, body, idempotency_key(request)
            ),
            response,
        )

    @router.get("/runs/{run_id}/deliveries", response_model=list[DeliveryEffectView])
    async def deliveries(
        run_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> list[DeliveryEffectView]:
        return [
            effect_view(record)
            for record in await run_in_threadpool(service.list_for_run, actor.user_id, run_id)
        ]

    @router.get("/deliveries/{effect_id}", response_model=DeliveryEffectView)
    async def detail(
        effect_id: UUID, response: Response, actor: Annotated[Principal, Depends(principal)]
    ) -> DeliveryEffectView:
        return view(
            await run_in_threadpool(service.repository.get, actor.user_id, effect_id), response
        )

    @router.get("/deliveries/{effect_id}/events", response_model=list[DeliveryEventView])
    async def events(
        effect_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> list[DeliveryEventView]:
        records = await run_in_threadpool(service.repository.events, actor.user_id, effect_id)
        return [
            DeliveryEventView(
                **{name: getattr(record, name) for name in DeliveryEventView.model_fields}
            )
            for record in records
        ]

    @router.get("/deliveries/{effect_id}/attempts", response_model=list[DeliveryAttemptView])
    async def attempts(
        effect_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> list[DeliveryAttemptView]:
        records = await run_in_threadpool(service.repository.attempts, actor.user_id, effect_id)
        return [
            DeliveryAttemptView(
                **{name: getattr(record, name) for name in DeliveryAttemptView.model_fields}
            )
            for record in records
        ]

    @router.post(
        "/deliveries/{effect_id}/decision",
        response_model=DeliveryEffectView,
        openapi_extra=_schema(DeliveryDecisionRequest, "If-Match", "Idempotency-Key"),
    )
    async def decide(
        effect_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> DeliveryEffectView:
        security.check_csrf(request, actor)
        body = await command_body(request, DeliveryDecisionRequest, max_bytes=1024)
        return view(
            await run_in_threadpool(
                service.repository.decide,
                actor.user_id,
                effect_id,
                job_version(request, code_prefix="DELIVERY"),
                body.payload_hash,
                body.decision,
                idempotency_key(request),
                canonical_hash(body.model_dump()),
            ),
            response,
        )

    @router.post("/deliveries/{effect_id}/cancel", response_model=DeliveryEffectView)
    async def cancel(
        effect_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> DeliveryEffectView:
        security.check_csrf(request, actor)
        return view(
            await run_in_threadpool(
                service.repository.cancel,
                actor.user_id,
                effect_id,
                job_version(request, code_prefix="DELIVERY"),
            ),
            response,
        )

    @router.post("/deliveries/{effect_id}/reconcile", response_model=DeliveryEffectView)
    async def reconcile(
        effect_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> DeliveryEffectView:
        security.check_csrf(request, actor)
        return view(
            await run_in_threadpool(
                service.repository.request_reconciliation,
                actor.user_id,
                effect_id,
                job_version(request, code_prefix="DELIVERY"),
            ),
            response,
        )

    @router.post("/deliveries/{effect_id}/retry", response_model=DeliveryEffectView)
    async def retry(
        effect_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> DeliveryEffectView:
        security.check_csrf(request, actor)
        return view(
            await run_in_threadpool(
                service.repository.retry,
                actor.user_id,
                effect_id,
                job_version(request, code_prefix="DELIVERY"),
                idempotency_key(request),
                canonical_hash({"effect_id": str(effect_id)}),
            ),
            response,
        )

    @router.get(
        "/workflows/{workflow_id}/delivery/standing-authorizations",
        response_model=list[StandingAuthorizationView],
    )
    async def standing(
        workflow_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> list[StandingAuthorizationView]:
        return [
            standing_view(record)
            for record in await run_in_threadpool(
                service.list_standing_for_workflow, actor.user_id, workflow_id
            )
        ]

    @router.post(
        "/workflows/{workflow_id}/delivery/standing-authorizations",
        response_model=StandingAuthorizationView,
        status_code=201,
        openapi_extra=_schema(StandingAuthorizationRequest, "Idempotency-Key"),
    )
    async def create_standing(
        workflow_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> StandingAuthorizationView:
        security.check_csrf(request, actor)
        body = await command_body(request, StandingAuthorizationRequest, max_bytes=2048)
        record = await run_in_threadpool(
            service.create_standing, actor.user_id, workflow_id, body, idempotency_key(request)
        )
        response.headers["ETag"] = f'"{record.state_version}"'
        return standing_view(record)

    @router.post(
        "/delivery/standing-authorizations/{authorization_id}/revoke",
        response_model=StandingAuthorizationView,
    )
    async def revoke(
        authorization_id: UUID,
        request: Request,
        response: Response,
        actor: Annotated[Principal, Depends(principal)],
    ) -> StandingAuthorizationView:
        security.check_csrf(request, actor)
        record = await run_in_threadpool(
            service.repository.revoke_standing,
            actor.user_id,
            authorization_id,
            job_version(request, code_prefix="DELIVERY"),
        )
        response.headers["ETag"] = f'"{record.state_version}"'
        return standing_view(record)

    return router
