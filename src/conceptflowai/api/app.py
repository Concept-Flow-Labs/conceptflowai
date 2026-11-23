"""Application factory. Durable work must be handled by separate worker processes."""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai import __version__
from conceptflowai.api.artifacts import artifact_router
from conceptflowai.api.connections import connections_router
from conceptflowai.api.connectors import connector_router
from conceptflowai.api.deliveries import delivery_router
from conceptflowai.api.errors import APIError
from conceptflowai.api.frontend import mount_frontend
from conceptflowai.api.functions import function_router
from conceptflowai.api.health import (
    DependencyProbe,
    InfrastructureProbe,
    Readiness,
    check_readiness,
)
from conceptflowai.api.identity import IdentityProvider, identity_router
from conceptflowai.api.notifications import notifications_router
from conceptflowai.api.operations import operations_router
from conceptflowai.api.planning import planning_router
from conceptflowai.api.runs import run_router
from conceptflowai.api.scheduling import scheduling_router
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.triggers import trigger_router
from conceptflowai.api.usage import usage_router
from conceptflowai.api.workflows import workflow_router
from conceptflowai.artifacts.configuration import storage_from_settings
from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.repository import (
    ArtifactExpiredError,
    ArtifactIdempotencyConflict,
    ArtifactNotFoundError,
    ArtifactPermissionError,
    ArtifactRepository,
    ArtifactStateError,
)
from conceptflowai.artifacts.service import ArtifactFileError, ArtifactService
from conceptflowai.artifacts.storage import ObjectStorage, StorageError
from conceptflowai.auth.oidc import OIDCProvider
from conceptflowai.auth.rate_limit import LoginLimiter, RedisLoginLimiter
from conceptflowai.auth.store import AuthStore
from conceptflowai.config import Settings
from conceptflowai.connections.repository import (
    ConnectionCapacityError,
    ConnectionConflictError,
    ConnectionIdempotencyConflict,
    ConnectionInputError,
    ConnectionNotFoundError,
    ConnectionPermissionError,
    ConnectionsRepository,
)
from conceptflowai.connections.service import ConnectionServiceError, ConnectionsService
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.repository import ConnectorRepositoryError
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.delivery.domain import DeliveryServiceError
from conceptflowai.delivery.repository import (
    DeliveryConflictError,
    DeliveryIdempotencyConflict,
    DeliveryInputError,
    DeliveryNotFoundError,
    DeliveryPermissionError,
    DeliveryQuotaError,
)
from conceptflowai.delivery.service import DeliveryService
from conceptflowai.observability.access import configure_access_redaction
from conceptflowai.operations.notifications import NotificationError, NotificationsRepository
from conceptflowai.operations.repository import (
    OperationsConflictError,
    OperationsIdempotencyConflict,
    OperationsInputError,
    OperationsNotFoundError,
    OperationsPermissionError,
    OperationsRepository,
)
from conceptflowai.planning.repository import (
    PlanningBudgetError,
    PlanningConflictError,
    PlanningIdempotencyConflict,
    PlanningInputError,
    PlanningNotFoundError,
    PlanningPermissionError,
    PlanningRepository,
)
from conceptflowai.planning.service import PlanningService, PlanningServiceError
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.repository import (
    RunRepository,
    RuntimeArtifactBudgetError,
    RuntimeCapacityError,
    RuntimeConflictError,
    RuntimeIdempotencyConflict,
    RuntimeInputError,
    RuntimeNotFoundError,
    RuntimePermissionError,
)
from conceptflowai.runtime.service import RunService
from conceptflowai.scheduling.recurrence import RecurrenceError
from conceptflowai.scheduling.repository import (
    SchedulingCapacityError,
    SchedulingConflictError,
    SchedulingIdempotencyConflict,
    SchedulingInputError,
    SchedulingNotFoundError,
    SchedulingPermissionError,
    SchedulingRepository,
)
from conceptflowai.scheduling.service import SchedulingService, SchedulingServiceError
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.triggers.service import JsonTriggerService
from conceptflowai.workflows.documents import InstalledImplementation, WorkflowDocumentError
from conceptflowai.workflows.lifecycle import WorkflowArchivedError, WorkflowLifecycleConflictError
from conceptflowai.workflows.repository import (
    WorkflowConflictError,
    WorkflowDeleteConflictError,
    WorkflowDeletePermissionError,
    WorkflowIdempotencyConflict,
    WorkflowNotFoundError,
    WorkflowPermissionError,
    WorkflowRepository,
)
from conceptflowai.workflows.service import WorkflowService


class Liveness(BaseModel):
    status: Literal["ok"] = "ok"


class Limits(BaseModel):
    upload_max_bytes: int
    table_max_rows: int
    graph_max_nodes: int
    graph_max_edges: int
    step_inline_json_max_bytes: int
    run_active_timeout_seconds: int
    runtime_max_active_runs: int
    run_artifact_max_bytes: int


class Features(BaseModel):
    identity: bool = False
    workflow_persistence: bool = False
    execution: bool = False
    artifacts: bool = False
    ai_planning: bool = False
    schedules: bool = False
    connections: bool = False
    workspace_deletion_requests: bool = False
    live_email: bool = False
    webhooks: bool = False
    connectors: bool = False
    connector_catalog: bool = True
    custom_python: bool = False
    json_triggers: bool = False
    private_network: bool = False
    team_sharing: bool = False
    billing: bool = False


class Capabilities(BaseModel):
    deployment_profile: Literal["local_foundation", "native_standalone"] = "local_foundation"
    graph_schema_versions: list[str]
    executable_node_types: list[str]
    expression_operators: list[str]
    model_providers: list[str]
    features: Features
    limits: Limits
    artifact_media_types: list[str]


def create_app(
    settings: Settings | None = None,
    probe: DependencyProbe | None = None,
    database_engine: Engine | None = None,
    identity_provider: IdentityProvider | None = None,
    login_limiter: LoginLimiter | None = None,
    object_storage: ObjectStorage | None = None,
    workflow_implementations: Mapping[tuple[str, str], InstalledImplementation] | None = None,
    runtime_kernel: ExecutionKernel | None = None,
    deployment_profile: Literal["local_foundation", "native_standalone"] = "local_foundation",
) -> FastAPI:
    configuration = settings if settings is not None else Settings()
    infrastructure = probe if probe is not None else InfrastructureProbe(configuration)
    ai_node_model = (
        configuration.ai_node_model if configuration.planning_external_processing_allowed else None
    )
    if runtime_kernel is not None:
        kernel = runtime_kernel
    elif (
        configuration.report_nodes_enabled
        or configuration.python_nodes_enabled
        or configuration.connectors_enabled
        or ai_node_model is not None
    ):
        from conceptflowai.nodes.registry import installed_kernel

        kernel = installed_kernel(
            configuration.step_inline_json_max_bytes,
            python_image_digest=configuration.sandbox_image_digest
            if configuration.python_nodes_enabled
            else None,
            include_reports=configuration.report_nodes_enabled,
            ai_node_model=ai_node_model,
            python_policy_version=configuration.sandbox_policy_version,
            connector_broker_digest=configuration.connector_broker_digest
            if configuration.connectors_enabled
            else None,
        )
    else:
        kernel = ExecutionKernel(max_inline_bytes=configuration.step_inline_json_max_bytes)
    implementations = workflow_implementations
    if implementations is None:
        implementations = kernel.installed_implementations()
    database = (
        database_engine
        if database_engine is not None
        else create_database_engine(configuration.database_url.get_secret_value())
    )
    provider = identity_provider
    if provider is None and configuration.oidc_issuer_url and configuration.oidc_client_id:
        provider = OIDCProvider(
            issuer_url=configuration.oidc_issuer_url,
            client_id=configuration.oidc_client_id,
            redirect_uri=configuration.oidc_redirect_uri,
            client_secret=(
                configuration.oidc_client_secret.get_secret_value()
                if configuration.oidc_client_secret
                else None
            ),
            timeout_seconds=configuration.auth_request_timeout_seconds,
        )
    limiter = (
        login_limiter
        if login_limiter is not None
        else RedisLoginLimiter(
            configuration.redis_url.get_secret_value(),
            configuration.dependency_timeout_seconds,
        )
    )
    storage = object_storage
    if configuration.artifacts_enabled and storage is None:
        storage = storage_from_settings(configuration)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if database_engine is None:
            database.dispose()
        if login_limiter is None and isinstance(limiter, RedisLoginLimiter):
            limiter.client.close()
        if object_storage is None and storage is not None:
            close = getattr(storage, "close", None)
            if close is not None:
                close()

    configure_access_redaction()
    app = FastAPI(title="ConceptFLowAI", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def request_metadata(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        if request.url.path.startswith(
            (
                "/api/v1/auth",
                "/api/v1/workspaces",
                "/api/v1/artifacts",
                "/api/v1/workflows",
                "/api/v1/templates",
                "/api/v1/runs",
                "/api/v1/planning",
                "/api/v1/deliveries",
                "/api/v1/delivery",
                "/api/v1/schedules",
                "/api/v1/triggers",
                "/api/v1/hooks",
                "/api/v1/input-collections",
                "/api/v1/input-items",
                "/api/v1/connections",
                "/api/v1/connectors",
                "/api/v1/local-auth",
                "/api/v1/local-storage",
                "/api/v1/connector-catalog",
                "/api/v1/connection-imports",
            )
        ):
            response.headers["Cache-Control"] = "no-store"
        if request.url.path == "/app" or request.url.path.startswith("/app/"):
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "same-origin"
            storage_origin = configuration.object_store_endpoint or "http://localhost:9000"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                f"connect-src 'self' {storage_origin}; img-src 'self' data:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            )
        if (
            request.url.path == "/api/v1/local-auth/login"
            and request.method == "GET"
            and response.status_code == 200
        ):
            # Preserve the Origin needed by native form posts without referring
            # the state-bearing path or query string to the next request.
            response.headers["Referrer-Policy"] = "strict-origin"
        elif request.url.path.startswith(
            ("/api/v1/connectors", "/api/v1/local-auth", "/api/v1/local-storage")
        ):
            response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/v1/artifacts"):
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; frame-ancestors 'none'; sandbox"
            )
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(APIError)
    async def api_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(
            status_code=error.status,
            content={
                "error": {
                    "code": error.code,
                    "message": error.message,
                    "retryable": error.retryable,
                    "request_id": request.state.request_id,
                }
            },
        )

    async def dependency_error(request: Request, error: Exception) -> JSONResponse:
        return await api_error(
            request,
            APIError(
                503,
                "DEPENDENCY_UNAVAILABLE",
                "The service is temporarily unavailable.",
                retryable=True,
            ),
        )

    app.add_exception_handler(SQLAlchemyError, dependency_error)
    app.add_exception_handler(RedisError, dependency_error)
    app.add_exception_handler(RuntimeRoleError, dependency_error)
    app.add_exception_handler(StorageError, dependency_error)

    async def notification_error(request: Request, error: Exception) -> JSONResponse:
        if not isinstance(error, NotificationError):
            return await dependency_error(request, error)
        return await api_error(request, APIError(error.status, error.code, error.message))

    app.add_exception_handler(NotificationError, notification_error)

    async def artifact_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, ArtifactFileError):
            result = APIError(error.status, error.code, error.message)
        elif isinstance(error, ArtifactNotFoundError):
            result = APIError(404, "ARTIFACT_NOT_FOUND", "Artifact not found.")
        elif isinstance(error, ArtifactExpiredError):
            result = APIError(
                410, "INPUT_EXPIRED", "This artifact or upload reservation has expired."
            )
        elif isinstance(error, ArtifactPermissionError):
            result = APIError(
                403, "ARTIFACT_PERMISSION_REQUIRED", "Your current role cannot upload files."
            )
        elif isinstance(error, ArtifactIdempotencyConflict):
            result = APIError(
                409,
                "IDEMPOTENCY_CONFLICT",
                "Use a new Idempotency-Key for changed upload metadata.",
            )
        else:
            result = APIError(
                409,
                "ARTIFACT_STATE_CONFLICT",
                "This artifact cannot be completed in its current state.",
            )
        return await api_error(request, result)

    for error_type in (
        ArtifactFileError,
        ArtifactNotFoundError,
        ArtifactExpiredError,
        ArtifactPermissionError,
        ArtifactIdempotencyConflict,
        ArtifactStateError,
    ):
        app.add_exception_handler(error_type, artifact_error)
    auth_store = AuthStore(database)
    app.include_router(
        notifications_router(
            NotificationsRepository(database), SessionSecurity(configuration, auth_store)
        )
    )
    app.include_router(
        connections_router(
            ConnectionsService(configuration, ConnectionsRepository(database)),
            SessionSecurity(configuration, auth_store),
        )
    )

    async def connection_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, ConnectionServiceError):
            result = APIError(error.status, error.code, error.message)
        elif isinstance(error, ConnectionNotFoundError):
            result = APIError(404, "CONNECTION_NOT_FOUND", "Connection or import not found.")
        elif isinstance(error, ConnectionPermissionError):
            result = APIError(403, "CONNECTION_FORBIDDEN", "Current builder access is required.")
        elif isinstance(error, ConnectionIdempotencyConflict):
            result = APIError(409, "IDEMPOTENCY_CONFLICT", "Use a new key for a changed request.")
        elif isinstance(error, ConnectionCapacityError):
            result = APIError(429, "CONNECTION_QUOTA", "The configured import limit was reached.")
        elif isinstance(error, ConnectionInputError):
            minimum = getattr(error, "minimum_poll_minutes", None)
            if error.code == "SOURCE_POLL_INTERVAL_UNAFFORDABLE":
                message = (
                    f"This policy supports polling no more often than every {minimum} minutes; "
                    "manual imports share the daily allowance."
                    if type(minimum) is int and minimum > 0
                    else "The daily request allowance cannot cover one bounded import."
                )
            else:
                message = "Review the source grant and collection policy."
            result = APIError(422, error.code, message)
        else:
            result = APIError(
                409, "CONNECTION_STATE_CONFLICT", "Reload and review the current grant."
            )
        return await api_error(request, result)

    for connection_error_type in (
        ConnectionServiceError,
        ConnectionNotFoundError,
        ConnectionPermissionError,
        ConnectionIdempotencyConflict,
        ConnectionCapacityError,
        ConnectionInputError,
        ConnectionConflictError,
    ):
        app.add_exception_handler(connection_error_type, connection_error)
    app.include_router(
        delivery_router(
            DeliveryService(configuration, database), SessionSecurity(configuration, auth_store)
        )
    )

    async def delivery_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, DeliveryServiceError):
            result = APIError(error.status, error.code, error.message)
        elif isinstance(error, DeliveryNotFoundError):
            result = APIError(404, "DELIVERY_NOT_FOUND", "Delivery or authorized report not found.")
        elif isinstance(error, DeliveryPermissionError):
            result = APIError(
                403,
                "DELIVERY_PERMISSION_REQUIRED",
                "Your current role cannot authorize this delivery.",
            )
        elif isinstance(error, DeliveryQuotaError):
            result = APIError(
                429,
                "DELIVERY_QUOTA_EXCEEDED",
                "The approved send allowance or pending limit is reached.",
            )
        elif isinstance(error, DeliveryIdempotencyConflict):
            result = APIError(
                409, "IDEMPOTENCY_CONFLICT", "Use the original request for this delivery action."
            )
        elif isinstance(error, DeliveryInputError):
            result = APIError(
                422,
                "DELIVERY_INPUT_INVALID",
                "Use a successful private PDF and valid delivery scope.",
            )
        else:
            result = APIError(
                409,
                "DELIVERY_STATE_CONFLICT",
                "Reload the exact preview and current delivery status.",
            )
        return await api_error(request, result)

    for delivery_error_type in (
        DeliveryServiceError,
        DeliveryNotFoundError,
        DeliveryPermissionError,
        DeliveryQuotaError,
        DeliveryIdempotencyConflict,
        DeliveryInputError,
        DeliveryConflictError,
    ):
        app.add_exception_handler(delivery_error_type, delivery_error)
    app.include_router(
        planning_router(
            PlanningService(
                configuration,
                PlanningRepository(database),
                WorkflowRepository(database),
                ArtifactRepository(database),
                implementations,
            ),
            SessionSecurity(configuration, auth_store),
        )
    )

    async def planning_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, PlanningServiceError):
            result = APIError(error.status, error.code, error.message)
        elif isinstance(error, PlanningNotFoundError):
            result = APIError(404, "PLANNING_NOT_FOUND", "Planning job or workspace not found.")
        elif isinstance(error, PlanningPermissionError):
            result = APIError(403, "PLANNING_PERMISSION_REQUIRED", "Your role cannot plan changes.")
        elif isinstance(error, PlanningBudgetError):
            result = APIError(
                429, "PLANNING_BUDGET_EXCEEDED", "The workspace planning allowance is unavailable."
            )
        elif isinstance(error, PlanningIdempotencyConflict):
            result = APIError(
                409, "IDEMPOTENCY_CONFLICT", "Use a new key for a changed planning request."
            )
        elif isinstance(error, PlanningInputError):
            result = APIError(422, "PLANNING_INPUT_INVALID", "Use bounded valid planning context.")
        else:
            result = APIError(
                409,
                "PLANNING_STATE_CONFLICT",
                "Reload the job and current draft before trying again.",
            )
        return await api_error(request, result)

    for planning_error_type in (
        PlanningServiceError,
        PlanningNotFoundError,
        PlanningPermissionError,
        PlanningBudgetError,
        PlanningIdempotencyConflict,
        PlanningInputError,
        PlanningConflictError,
    ):
        app.add_exception_handler(planning_error_type, planning_error)
    app.include_router(
        workflow_router(
            WorkflowService(WorkflowRepository(database), implementations),
            SessionSecurity(configuration, auth_store),
            kernel=kernel,
        )
    )

    async def connector_error(request: Request, error: Exception) -> JSONResponse:
        return await api_error(
            request,
            APIError(
                error.status if isinstance(error, ConnectorRepositoryError) else 503,
                error.code if isinstance(error, ConnectorError) else "CONNECTOR_UNAVAILABLE",
                "Review the account grant and connector request; reconnect if required.",
            ),
        )

    app.add_exception_handler(ConnectorError, connector_error)
    app.add_exception_handler(ConnectorRepositoryError, connector_error)
    app.include_router(
        connector_router(configuration, database, SessionSecurity(configuration, auth_store))
    )
    app.include_router(
        function_router(
            configuration,
            WorkflowService(WorkflowRepository(database), implementations),
            kernel,
            SessionSecurity(configuration, auth_store),
        )
    )
    app.include_router(
        trigger_router(
            JsonTriggerService(configuration, database, kernel),
            SessionSecurity(configuration, auth_store),
        )
    )

    app.include_router(
        usage_router(database, configuration, SessionSecurity(configuration, auth_store))
    )
    app.include_router(
        operations_router(
            configuration,
            OperationsRepository(database),
            SessionSecurity(configuration, auth_store),
        )
    )

    async def operations_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, OperationsNotFoundError):
            result = APIError(
                404, "WORKSPACE_NOT_FOUND", "Workspace or deletion request not found."
            )
        elif isinstance(error, OperationsPermissionError):
            result = APIError(
                403, "WORKSPACE_OWNER_REQUIRED", "Only the workspace owner can review deletion."
            )
        elif isinstance(error, OperationsIdempotencyConflict):
            result = APIError(
                409, "IDEMPOTENCY_CONFLICT", "Use a new key for a changed deletion request."
            )
        elif isinstance(error, OperationsInputError):
            result = APIError(422, "DELETION_REQUEST_INVALID", "Review the current deletion plan.")
        else:
            result = APIError(
                409,
                "DELETION_PLAN_CHANGED",
                "The workspace changed. Reload and review the deletion plan.",
            )
        return await api_error(request, result)

    for operations_error_type in (
        OperationsNotFoundError,
        OperationsPermissionError,
        OperationsConflictError,
        OperationsIdempotencyConflict,
        OperationsInputError,
    ):
        app.add_exception_handler(operations_error_type, operations_error)
    app.include_router(
        scheduling_router(
            SchedulingService(configuration, SchedulingRepository(database), kernel),
            SessionSecurity(configuration, auth_store),
        )
    )

    async def scheduling_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, SchedulingServiceError):
            result = APIError(error.status, error.code, error.message)
        elif isinstance(error, SchedulingNotFoundError):
            result = APIError(404, "SCHEDULE_NOT_FOUND", "Input collection or schedule not found.")
        elif isinstance(error, SchedulingPermissionError):
            result = APIError(403, "SCHEDULE_FORBIDDEN", "Current builder access is required.")
        elif isinstance(error, SchedulingIdempotencyConflict):
            result = APIError(409, "IDEMPOTENCY_CONFLICT", "Use a new key for a changed request.")
        elif isinstance(error, SchedulingCapacityError):
            result = APIError(
                429, "SCHEDULE_QUOTA", "The configured collection or schedule limit was reached."
            )
        elif isinstance(error, (SchedulingInputError, RecurrenceError)):
            result = APIError(
                422, error.code, "Review the source policy, recurrence and pinned workflow."
            )
        else:
            result = APIError(
                409,
                "SCHEDULE_STATE_CONFLICT",
                "Reload the current state and review it before acting.",
            )
        return await api_error(request, result)

    for scheduling_error_type in (
        SchedulingServiceError,
        SchedulingNotFoundError,
        SchedulingPermissionError,
        SchedulingIdempotencyConflict,
        SchedulingCapacityError,
        SchedulingInputError,
        SchedulingConflictError,
        RecurrenceError,
    ):
        app.add_exception_handler(scheduling_error_type, scheduling_error)
    app.include_router(
        run_router(
            RunService(configuration, RunRepository(database), kernel),
            SessionSecurity(configuration, auth_store),
        )
    )

    async def runtime_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, RuntimeNotFoundError):
            result = APIError(404, "RUN_NOT_FOUND", "Run or workflow revision not found.")
        elif isinstance(error, RuntimePermissionError):
            result = APIError(
                403, "RUN_PERMISSION_REQUIRED", "Your current role cannot start or cancel runs."
            )
        elif isinstance(error, RuntimeIdempotencyConflict):
            result = APIError(409, "IDEMPOTENCY_CONFLICT", "Use a new key for changed run inputs.")
        elif isinstance(error, RuntimeArtifactBudgetError):
            result = APIError(
                422, "ARTIFACT_BUDGET_EXCEEDED", "The run artifact byte budget is exceeded."
            )
        elif isinstance(error, RuntimeInputError):
            result = APIError(
                422,
                "ARTIFACT_UNAVAILABLE",
                "Select an unexpired validated file you own in this workspace.",
            )
        elif isinstance(error, RuntimeCapacityError):
            result = APIError(
                429,
                "QUOTA_EXCEEDED",
                "The workspace has reached its active run limit.",
                retryable=True,
            )
        elif isinstance(error, KernelError):
            result = APIError(
                422, error.code, "The pinned workflow or inputs cannot execute safely."
            )
        else:
            result = APIError(
                409, "RUN_STATE_CONFLICT", "The run changed. Reload before trying again."
            )
        return await api_error(request, result)

    for runtime_error_type in (
        RuntimeNotFoundError,
        RuntimePermissionError,
        RuntimeConflictError,
        RuntimeIdempotencyConflict,
        RuntimeCapacityError,
        RuntimeInputError,
        KernelError,
    ):
        app.add_exception_handler(runtime_error_type, runtime_error)

    async def workflow_error(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, WorkflowDocumentError):
            return JSONResponse(
                status_code=error.status,
                content={
                    "error": {
                        "code": error.code,
                        "message": error.message,
                        "retryable": False,
                        "request_id": request.state.request_id,
                        "issues": [
                            {"code": item.code, "path": item.path, "message": item.message}
                            for item in error.issues[:100]
                        ],
                    }
                },
            )
        if isinstance(error, WorkflowArchivedError):
            result = APIError(
                409,
                "WORKFLOW_ARCHIVED",
                "This workflow is archived. Restore it before making changes or starting new work.",
            )
        elif isinstance(error, WorkflowLifecycleConflictError):
            result = APIError(
                409,
                "WORKFLOW_LIFECYCLE_CONFLICT",
                "The workflow lifecycle changed. Refresh and review its current state.",
            )
        elif isinstance(error, WorkflowNotFoundError):
            result = APIError(404, "WORKFLOW_NOT_FOUND", "Workflow or workspace not found.")
        elif isinstance(error, WorkflowDeleteConflictError):
            result = APIError(
                409, "WORKFLOW_DELETE_CONFLICT", "Refresh the workflow and review deletion again."
            )
        elif isinstance(error, WorkflowDeletePermissionError):
            result = APIError(
                403,
                "WORKFLOW_DELETE_FORBIDDEN",
                "You do not have permission to delete this workflow.",
            )
        elif isinstance(error, WorkflowPermissionError):
            result = APIError(
                403, "WORKFLOW_PERMISSION_REQUIRED", "Your role cannot edit workflows."
            )
        elif isinstance(error, WorkflowIdempotencyConflict):
            result = APIError(409, "IDEMPOTENCY_CONFLICT", "Use a new key for a changed command.")
        else:
            result = APIError(
                409, "DRAFT_CONFLICT", "The draft changed. Reload before trying again."
            )
        return await api_error(request, result)

    for workflow_error_type in (
        WorkflowArchivedError,
        WorkflowLifecycleConflictError,
        WorkflowDeleteConflictError,
        WorkflowDeletePermissionError,
        WorkflowDocumentError,
        WorkflowNotFoundError,
        WorkflowPermissionError,
        WorkflowIdempotencyConflict,
        WorkflowConflictError,
    ):
        app.add_exception_handler(workflow_error_type, workflow_error)
    app.include_router(
        identity_router(
            configuration,
            auth_store,
            TenancyRepository(database),
            provider,
            limiter,
        )
    )
    if configuration.artifacts_enabled:
        assert storage is not None
        app.include_router(
            artifact_router(
                ArtifactService(configuration, ArtifactRepository(database), storage),
                SessionSecurity(configuration, auth_store),
            )
        )

    if storage is not None:
        from conceptflowai.standalone.storage import LocalStorage
        from conceptflowai.standalone.storage_routes import local_storage_router

        if isinstance(storage, LocalStorage):
            app.include_router(local_storage_router(storage))

    @app.get("/health/live", response_model=Liveness, tags=["health"])
    async def live() -> Liveness:
        return Liveness()

    @app.get(
        "/health/ready",
        response_model=Readiness,
        responses={503: {"model": Readiness}},
        tags=["health"],
    )
    async def ready(response: Response) -> Readiness:
        result = await check_readiness(
            infrastructure,
            configuration.dependency_timeout_seconds,
            storage if configuration.artifacts_enabled else None,
        )
        if result.status != "ready":
            response.status_code = 503
        return result

    @app.get("/api/v1/capabilities", response_model=Capabilities, tags=["capabilities"])
    async def capabilities() -> Capabilities:
        return Capabilities(
            deployment_profile=deployment_profile,
            graph_schema_versions=["1.0"],
            executable_node_types=sorted({key[0] for key in kernel.installed_implementations()}),
            expression_operators=[],
            model_providers=[provider.id for provider in configuration.provider_policies()]
            if configuration.report_nodes_enabled or configuration.python_nodes_enabled
            else [],
            features=Features(
                identity=provider is not None,
                artifacts=configuration.artifacts_enabled,
                workflow_persistence=True,
                execution=configuration.report_nodes_enabled
                or configuration.python_nodes_enabled
                or configuration.connectors_enabled,
                connectors=configuration.connectors_enabled,
                custom_python=configuration.python_nodes_enabled,
                json_triggers=configuration.json_triggers_enabled,
                webhooks=configuration.json_triggers_enabled,
                schedules=configuration.schedules_enabled
                and (configuration.report_nodes_enabled or configuration.json_triggers_enabled),
                connections=configuration.connections_enabled,
                workspace_deletion_requests=configuration.workspace_deletion_requests_enabled,
                live_email=any(
                    policy.sender_verified for policy in configuration.delivery_policies()
                ),
                ai_planning=bool(configuration.provider_policies())
                and (configuration.report_nodes_enabled or configuration.python_nodes_enabled),
            ),
            limits=Limits(**configuration.model_dump(include=set(Limits.model_fields))),
            artifact_media_types=[CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE]
            if configuration.artifacts_enabled
            else [],
        )

    web_directory = configuration.web_assets_directory
    if web_directory is None:
        local_build = Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"
        if (local_build / "index.html").is_file():
            web_directory = local_build
    mount_frontend(app, web_directory)
    return app
