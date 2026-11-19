"""Private source grants and durable imports; no browser-held provider credentials."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.planning import job_version
from conceptflowai.api.scheduling import _schema
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.connections.repository import minimum_poll_minutes
from conceptflowai.connections.service import (
    ConnectionActivation,
    ConnectionRequest,
    ConnectionsService,
    ImportRequest,
    policy_pin,
)


class ConnectionProviderView(BaseModel):
    id: str
    label: str
    provider: Literal["imap"] = "imap"
    server: str
    folder: str
    account_identity: str
    policy_hash: str
    source_identity: str
    credential_version: int
    daily_request_limit: int
    max_messages_per_import: int
    max_import_bytes: int
    grant_max_days: int
    request_allowance: int
    minimum_poll_minutes: int | None
    minimum_poll_worst_case_requests_per_day: int | None
    poll_quota_shared_with_manual: bool = True


class ConnectionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str
    provider: str
    policy_id: str
    policy_hash: str
    source_identity: str
    credential_version: int
    collection_id: UUID
    collection_policy_version: int
    collection_policy_hash: str
    authorized_role: str
    daily_request_limit: int
    max_messages_per_import: int
    max_import_bytes: int
    requests_per_operation: int
    grant_max_days: int
    start_mode: str
    poll_every_minutes: int | None = None
    next_poll_at: datetime | None = None
    scope_hash: str
    state: str
    state_version: int
    revocation_generation: int
    expires_at: datetime
    authorized_at: datetime | None
    replaces_connection_id: UUID | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class ConnectionImportView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    connection_id: UUID
    connection_version: int
    revocation_generation: int
    scope_hash: str
    state: str
    state_version: int
    retry_of_job_id: UUID | None
    attempts: int
    request_allowance: int
    request_day: date | None
    reservation_state: str
    dispatched_at: datetime | None
    file_count: int
    total_bytes: int
    error_code: str | None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    poll_occurrence_id: UUID | None = None


class ConnectionPollView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    connection_id: UUID
    connection_version: int
    revocation_generation: int
    scope_hash: str
    due_from: datetime
    scheduled_for: datetime
    state: str
    skipped_count: int
    error_code: str | None
    job_id: UUID | None
    created_at: datetime


class ConnectionFileView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    collection_id: UUID
    artifact_id: UUID
    file_name: str
    media_type: str
    sha256: str
    size_bytes: int
    state: str
    input_item_id: UUID | None
    error_code: str | None
    created_at: datetime


def connections_router(service: ConnectionsService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["connections"])
    principal, repository = security.current_principal, service.repository

    def version(request: Request) -> int:
        return job_version(request, code_prefix="CONNECTION")

    def view(response: Response, row: object) -> ConnectionView:
        result = ConnectionView.model_validate(row)
        response.headers["ETag"] = f'"{result.state_version}"'
        return result

    @router.get(
        "/workspaces/{workspace_id}/connections/providers",
        response_model=list[ConnectionProviderView],
    )
    async def providers(
        workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> list[ConnectionProviderView]:
        policies = await run_in_threadpool(service.policies, actor.user_id, workspace_id)
        return [
            ConnectionProviderView(
                id=policy.id,
                label=policy.label,
                server=policy.source.host,
                folder=policy.source.folder,
                account_identity=policy.source.account_identity,
                request_allowance=policy_pin(policy).request_allowance,
                minimum_poll_minutes=minimum_poll_minutes(policy_pin(policy)),
                minimum_poll_worst_case_requests_per_day=(
                    ((1440 + minimum - 1) // minimum) * policy_pin(policy).request_allowance
                    if (minimum := minimum_poll_minutes(policy_pin(policy))) is not None
                    else None
                ),
                **{
                    name: getattr(policy_pin(policy), name)
                    for name in (
                        "policy_hash",
                        "source_identity",
                        "credential_version",
                        "daily_request_limit",
                        "max_messages_per_import",
                        "max_import_bytes",
                        "grant_max_days",
                    )
                },
            )
            for policy in policies
        ]

    @router.get("/workspaces/{workspace_id}/connections", response_model=list[ConnectionView])
    async def connections(
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
    ) -> list[ConnectionView]:
        rows = await run_in_threadpool(repository.list, actor.user_id, workspace_id, limit)
        return [ConnectionView.model_validate(row) for row in rows]

    @router.post(
        "/workspaces/{workspace_id}/connections",
        response_model=ConnectionView,
        status_code=201,
        openapi_extra=_schema(ConnectionRequest, "Idempotency-Key"),
    )
    async def create(
        request: Request,
        response: Response,
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ConnectionView:
        security.check_csrf(request, actor)
        payload = await command_body(request, ConnectionRequest)
        row = await run_in_threadpool(
            service.create, actor.user_id, workspace_id, payload, idempotency_key(request)
        )
        response.headers["Location"] = f"/api/v1/connections/{row.id}"
        return view(response, row)

    @router.get("/connections/{connection_id}", response_model=ConnectionView)
    async def connection(
        connection_id: UUID, response: Response, actor: Annotated[Principal, Depends(principal)]
    ) -> ConnectionView:
        return view(response, await run_in_threadpool(repository.get, actor.user_id, connection_id))

    @router.post(
        "/connections/{connection_id}/activate",
        response_model=ConnectionView,
        openapi_extra=_schema(ConnectionActivation, "If-Match"),
    )
    async def activate(
        request: Request,
        response: Response,
        connection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ConnectionView:
        security.check_csrf(request, actor)
        payload = await command_body(request, ConnectionActivation)
        return view(
            response,
            await run_in_threadpool(
                service.activate, actor.user_id, connection_id, version(request), payload
            ),
        )

    @router.post("/connections/{connection_id}/pause", response_model=ConnectionView)
    async def pause(
        request: Request,
        response: Response,
        connection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ConnectionView:
        security.check_csrf(request, actor)
        return view(
            response,
            await run_in_threadpool(
                repository.pause, actor.user_id, connection_id, version(request)
            ),
        )

    @router.post("/connections/{connection_id}/revoke", response_model=ConnectionView)
    async def revoke(
        request: Request,
        response: Response,
        connection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ConnectionView:
        security.check_csrf(request, actor)
        return view(
            response,
            await run_in_threadpool(
                repository.revoke, actor.user_id, connection_id, version(request)
            ),
        )

    @router.post(
        "/connections/{connection_id}/imports",
        response_model=ConnectionImportView,
        status_code=202,
        openapi_extra=_schema(ImportRequest, "If-Match", "Idempotency-Key"),
    )
    async def import_files(
        request: Request,
        response: Response,
        connection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ConnectionImportView:
        security.check_csrf(request, actor)
        payload = await command_body(request, ImportRequest)
        row = await run_in_threadpool(
            service.import_files,
            actor.user_id,
            connection_id,
            version(request),
            payload,
            idempotency_key(request),
        )
        response.headers["Location"] = f"/api/v1/connection-imports/{row.id}"
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectionImportView.model_validate(row)

    @router.get("/connections/{connection_id}/imports", response_model=list[ConnectionImportView])
    async def imports(
        connection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
    ) -> list[ConnectionImportView]:
        rows = await run_in_threadpool(repository.list_jobs, actor.user_id, connection_id, limit)
        return [ConnectionImportView.model_validate(row) for row in rows]

    @router.get("/connection-imports/{job_id}", response_model=ConnectionImportView)
    async def job(
        job_id: UUID, response: Response, actor: Annotated[Principal, Depends(principal)]
    ) -> ConnectionImportView:
        row = await run_in_threadpool(repository.get_job, actor.user_id, job_id)
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectionImportView.model_validate(row)

    @router.get("/connections/{connection_id}/polls", response_model=list[ConnectionPollView])
    async def polls(
        connection_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
    ) -> list[ConnectionPollView]:
        rows = await run_in_threadpool(
            repository.list_poll_occurrences, actor.user_id, connection_id, limit
        )
        return [ConnectionPollView.model_validate(row) for row in rows]

    @router.get("/connection-imports/{job_id}/files", response_model=list[ConnectionFileView])
    async def files(
        job_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
        limit: int = Query(100, ge=1, le=100),
    ) -> list[ConnectionFileView]:
        rows = await run_in_threadpool(repository.list_files, actor.user_id, job_id, limit)
        return [ConnectionFileView.model_validate(row) for row in rows]

    @router.post("/connection-imports/{job_id}/cancel", response_model=ConnectionImportView)
    async def cancel(
        request: Request,
        response: Response,
        job_id: UUID,
        actor: Annotated[Principal, Depends(principal)],
    ) -> ConnectionImportView:
        security.check_csrf(request, actor)
        row = await run_in_threadpool(
            repository.cancel_import, actor.user_id, job_id, version(request)
        )
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectionImportView.model_validate(row)

    return router
