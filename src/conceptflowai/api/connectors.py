"""Private adapter catalog, account grants, OAuth, and exact effect approvals."""

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.scheduling import _schema
from conceptflowai.api.security import SESSION_COOKIE, SessionSecurity
from conceptflowai.api.workflows import command_body, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.auth.store import token_digest
from conceptflowai.config import Settings
from conceptflowai.connectors.catalog import CatalogDefinition, catalog_document, catalog_hash
from conceptflowai.connectors.client import ConnectorClient
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.repository import ConnectionSpec, ConnectorRepository
from conceptflowai.tenancy.repository import TenancyRepository


class ConnectorConnectionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str
    provider: str
    policy_id: str
    policy_hash: str
    permissions: dict[str, Any]
    scope_hash: str
    credential_source: str
    credential_version: int
    subject_hash: str | None
    state: str
    state_version: int
    revocation_generation: int
    daily_request_limit: int
    max_requests: int
    grant_max_days: int
    expires_at: datetime
    authorized_at: datetime | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class ConnectorEffectView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    connection_id: UUID
    run_id: UUID
    step_id: UUID
    node_id: str
    operation_id: str
    operation_version: int
    effect_kind: str
    arguments: dict[str, Any]
    output_schema: dict[str, Any]
    result_pointer: str
    connection_version: int
    grant_generation: int
    scope_hash: str
    policy_hash: str
    catalog_hash: str
    broker_digest: str
    request_hash: str
    state: str
    state_version: int
    approved_at: datetime | None
    expires_at: datetime
    dispatched_at: datetime | None
    result: Any
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class ConnectorConnectionsView(BaseModel):
    connections: list[ConnectorConnectionView]


class ConnectorEffectsView(BaseModel):
    effects: list[ConnectorEffectView]


class ConnectorPoliciesView(BaseModel):
    policies: list[dict[str, Any]]


class CreateConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    name: str = Field(min_length=1, max_length=100)
    policy_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    credential_source: Literal["operator", "oauth"] = "operator"
    expires_at: datetime | None = None


class GrantCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    expected_version: int = Field(ge=1, le=2_147_483_647)
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class EffectCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    expected_version: int = Field(ge=1, le=2_147_483_647)
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class OAuthStartView(BaseModel):
    authorization_url: str
    expires_at: datetime


def connector_router(settings: Settings, engine: Engine, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["connectors"])
    principal = security.current_principal
    repository = ConnectorRepository(engine)

    def access(user: Principal, workspace: UUID) -> None:
        member = TenancyRepository(engine).get_workspace(user.user_id, workspace)
        if member is None:
            raise APIError(404, "WORKSPACE_NOT_FOUND", "Workspace not found.")

    def client() -> ConnectorClient:
        if (
            not settings.connectors_enabled
            or not settings.connector_socket_path
            or not settings.connector_broker_digest
        ):
            raise APIError(
                503, "CONNECTOR_UNAVAILABLE", "An operator must configure the connector broker."
            )
        return ConnectorClient(
            settings.connector_socket_path, expected_broker_digest=settings.connector_broker_digest
        )

    def session_hash(request: Request) -> str:
        token = request.cookies.get(SESSION_COOKIE)
        if token is None:
            raise APIError(401, "AUTHENTICATION_REQUIRED", "Sign in to continue.")
        return token_digest(token)

    def version_header(request: Request, version: int) -> None:
        if (
            request.headers.get("If-Match") != f'"{version}"'
            or len(request.headers.getlist("If-Match")) != 1
        ):
            raise APIError(
                428, "CONNECTOR_VERSION_REQUIRED", "Send the exact version ETag in If-Match."
            )

    @router.get("/connector-catalog", response_model=CatalogDefinition)
    async def catalog(user: Annotated[Principal, Depends(principal)]) -> Any:
        return catalog_document()

    @router.get("/workspaces/{workspace}/connector-policies", response_model=ConnectorPoliciesView)
    async def policies(
        workspace: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> ConnectorPoliciesView:
        await run_in_threadpool(access, user, workspace)
        return ConnectorPoliciesView(
            policies=await run_in_threadpool(client().policies, user.user_id, workspace)
        )

    @router.get(
        "/workspaces/{workspace}/connector-connections", response_model=ConnectorConnectionsView
    )
    async def connections(
        workspace: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> ConnectorConnectionsView:
        rows = await run_in_threadpool(repository.list_connections, user.user_id, workspace)
        return ConnectorConnectionsView(
            connections=[ConnectorConnectionView.model_validate(row) for row in rows]
        )

    @router.post(
        "/workspaces/{workspace}/connector-connections",
        response_model=ConnectorConnectionView,
        status_code=201,
        openapi_extra=_schema(CreateConnection, "Idempotency-Key"),
    )
    async def create(
        workspace: UUID,
        request: Request,
        response: Response,
        user: Annotated[Principal, Depends(principal)],
    ) -> ConnectorConnectionView:
        security.check_csrf(request, user)
        body = await command_body(request, CreateConnection)
        key = idempotency_key(request)
        await run_in_threadpool(access, user, workspace)
        public = await run_in_threadpool(client().policies, user.user_id, workspace)
        policy_hashes = {item["id"]: item["policy_hash"] for item in public}
        configured = tuple(
            ConnectorPolicy.model_validate({k: v for k, v in item.items() if k != "policy_hash"})
            for item in public
        )
        row = await run_in_threadpool(
            ConnectorRepository(engine, configured, policy_hashes=policy_hashes).create_connection,
            user.user_id,
            workspace,
            ConnectionSpec(**body.model_dump()),
            key,
        )
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectorConnectionView.model_validate(row)

    @router.get(
        "/workspaces/{workspace}/connector-connections/{connection_id}",
        response_model=ConnectorConnectionView,
    )
    async def connection(
        workspace: UUID,
        connection_id: UUID,
        response: Response,
        user: Annotated[Principal, Depends(principal)],
    ) -> ConnectorConnectionView:
        row = await run_in_threadpool(
            repository.get_connection, user.user_id, workspace, connection_id
        )
        if row is None:
            raise APIError(404, "CONNECTOR_NOT_FOUND", "Account not found.")
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectorConnectionView.model_validate(row)

    @router.post(
        "/workspaces/{workspace}/connector-connections/{connection_id}/oauth/start",
        response_model=OAuthStartView,
    )
    async def start(
        workspace: UUID,
        connection_id: UUID,
        request: Request,
        user: Annotated[Principal, Depends(principal)],
    ) -> Any:
        security.check_csrf(request, user)
        # Broker rechecks current owner, membership and DRAFT connection.
        return await run_in_threadpool(
            client().oauth_start, connection_id, user.user_id, workspace, session_hash(request)
        )

    @router.get("/connectors/oauth/callback", status_code=303, response_class=RedirectResponse)
    async def callback(
        request: Request,
        response: Response,
        user: Annotated[Principal, Depends(principal)],
    ) -> Response:
        # Parse sensitive query values ourselves: framework validation errors must
        # never echo an authorization code or state back into an error document.
        state, code = request.query_params.get("state", ""), request.query_params.get("code", "")
        if (
            re.fullmatch(r"[A-Za-z0-9_-]{43}", state) is None
            or not 1 <= len(code) <= 4096
            or any(ord(c) < 32 or ord(c) == 127 for c in code)
            or len(request.query_params.getlist("state")) != 1
            or len(request.query_params.getlist("code")) != 1
            or "error" in request.query_params
        ):
            raise APIError(
                422,
                "CONNECTOR_OAUTH_CALLBACK_INVALID",
                "Authorization did not complete. Return to Connectors and try again.",
            )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        await run_in_threadpool(
            client().oauth_finish_callback, state, code, user.user_id, session_hash(request)
        )
        return RedirectResponse(
            "/app/connectors?oauth=connected",
            status_code=303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.post(
        "/workspaces/{workspace}/connector-connections/{connection_id}/{action}",
        response_model=ConnectorConnectionView,
        openapi_extra=_schema(GrantCommand, "Idempotency-Key", "If-Match"),
    )
    async def transition(
        workspace: UUID,
        connection_id: UUID,
        action: Literal["activate", "pause", "revoke"],
        request: Request,
        response: Response,
        user: Annotated[Principal, Depends(principal)],
    ) -> ConnectorConnectionView:
        security.check_csrf(request, user)
        body = await command_body(request, GrantCommand)
        version_header(request, body.expected_version)
        key = idempotency_key(request)
        if action == "activate":
            status = await run_in_threadpool(
                client().connection_status,
                connection_id,
                user.user_id,
                workspace,
                session_hash(request),
            )
            if status.get("authenticated") is not True:
                raise APIError(
                    409,
                    "CONNECTOR_AUTHORIZATION_REQUIRED",
                    "Authorize this account before activating the grant.",
                )
        row = await run_in_threadpool(
            repository.transition_connection,
            user.user_id,
            workspace,
            connection_id,
            action,
            body.expected_version,
            key,
            body.scope_hash,
        )
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectorConnectionView.model_validate(row)

    @router.get("/workspaces/{workspace}/connector-effects", response_model=ConnectorEffectsView)
    async def effects(
        workspace: UUID, user: Annotated[Principal, Depends(principal)], run_id: UUID | None = None
    ) -> ConnectorEffectsView:
        rows = await run_in_threadpool(repository.list_effects, user.user_id, workspace, run_id)
        return ConnectorEffectsView(
            effects=[ConnectorEffectView.model_validate(row) for row in rows]
        )

    @router.post(
        "/workspaces/{workspace}/connector-effects/{effect_id}/{action}",
        response_model=ConnectorEffectView,
        openapi_extra=_schema(EffectCommand, "Idempotency-Key", "If-Match"),
    )
    async def decide(
        workspace: UUID,
        effect_id: UUID,
        action: Literal["approve", "deny"],
        request: Request,
        response: Response,
        user: Annotated[Principal, Depends(principal)],
    ) -> ConnectorEffectView:
        security.check_csrf(request, user)
        body = await command_body(request, EffectCommand)
        version_header(request, body.expected_version)
        key = idempotency_key(request)
        if action == "approve":
            status = await run_in_threadpool(client().readiness)
            if status["catalog_hash"] != catalog_hash():
                raise APIError(
                    503,
                    "CONNECTOR_POLICY_INVALID",
                    "Review the installed connector profile before approving.",
                )
        row = await run_in_threadpool(
            repository.decide_effect,
            user.user_id,
            workspace,
            effect_id,
            approve=action == "approve",
            expected_version=body.expected_version,
            request_hash=body.request_hash,
            idempotency_key=key,
        )
        response.headers["ETag"] = f'"{row.state_version}"'
        return ConnectorEffectView.model_validate(row)

    return router
