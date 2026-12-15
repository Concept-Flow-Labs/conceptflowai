"""Private durable manual-run acceptance, inspection and versioned cancellation."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body, edit_token, idempotency_key
from conceptflowai.auth.models import Principal
from conceptflowai.runtime.repository import RunRecord
from conceptflowai.runtime.result_files import DownloadFormat, ResultFileError, result_file
from conceptflowai.runtime.service import (
    ActionInputView,
    PreviewRequest,
    RunRequest,
    RunService,
    UnsavedPreviewRequest,
)


class RunSummary(BaseModel):
    id: UUID
    workspace_id: UUID
    workflow_id: UUID | None
    revision: int
    state: str
    state_version: int
    execution_hash: str
    error_code: str | None
    expires_at: datetime
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunView(RunSummary):
    inputs: dict[str, Any]
    outputs: dict[str, Any] | None
    presentation: dict[str, Any]
    resumed_from_run_id: UUID | None = None


class StepView(BaseModel):
    id: UUID
    node_id: str
    ordinal: int
    state: str
    attempts: int
    error_code: str | None
    error_details: dict[str, int] | None
    started_at: datetime | None
    finished_at: datetime | None


class AttemptView(BaseModel):
    attempt_number: int
    started_at: datetime
    finished_at: datetime | None
    input_digest: str | None
    error_code: str | None
    error_details: dict[str, int] | None
    outcome: str


class StepDetailView(BaseModel):
    id: UUID
    node_id: str
    state: str
    attempts: int
    output: dict[str, Any] | None
    error_code: str | None
    error_details: dict[str, int] | None
    history: list[AttemptView]


class RunEventView(BaseModel):
    sequence: int
    event_type: str
    state: str
    step_id: UUID | None
    node_id: str | None
    error_code: str | None
    created_at: datetime


def summary(record: RunRecord) -> RunSummary:
    return RunSummary(**{field: getattr(record, field) for field in RunSummary.model_fields})


def view(record: RunRecord) -> RunView:
    definition = record.definition

    def node_references(values: dict[str, Any], *ports: str) -> dict[str, Any]:
        return {
            port: {"source": "node", "node_id": reference["node_id"]}
            for port in ports
            if isinstance(reference := values.get(port), dict) and reference.get("source") == "node"
        }

    # Render retained runs from their own snapshot without returning node configuration.
    presentation = {
        "name": definition["name"],
        "execution_profile": definition.get("policy", {}).get("execution_profile"),
        "entry_node_id": definition["entry_node_id"],
        "edges": [
            {key: edge[key] for key in ("from", "to", "port")} for edge in definition["edges"]
        ],
        "nodes": [
            {
                **{key: node[key] for key in ("id", "type", "label")},
                "inputs": node_references(node["inputs"], "artifact_id", "metrics"),
            }
            for node in definition["nodes"]
        ],
        "outputs": node_references(definition["outputs"], "report"),
        "ui": {"result_download_format": definition.get("ui", {}).get("result_download_format")},
    }
    return RunView(
        **summary(record).model_dump(),
        inputs=record.inputs,
        outputs=record.outputs,
        presentation=presentation,
        resumed_from_run_id=record.resumed_from_run_id,
    )


def state_version(request: Request) -> int:
    values = request.headers.getlist("If-Match")
    if not values:
        raise APIError(428, "RUN_VERSION_REQUIRED", "Send the exact run ETag in If-Match.")
    try:
        if len(values) != 1:
            raise ValueError
        value = values[0]
        version = int(value[1:-1])
        if version < 1 or value != f'"{version}"':
            raise ValueError
        return version
    except (ValueError, TypeError):
        raise APIError(
            422, "RUN_VERSION_INVALID", "Use one exact strong quoted run ETag."
        ) from None


def run_router(service: RunService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["runs"])
    principal = security.current_principal
    mutation_headers = [
        {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
        for name in ("Origin", "X-CSRF-Token")
    ]

    @router.post(
        "/workflows/{workflow_id}/runs",
        response_model=RunView,
        status_code=202,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": RunRequest.model_json_schema()}},
            },
            "parameters": mutation_headers
            + [
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
        },
    )
    async def accept(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> RunView:
        security.check_csrf(request, user)
        key = idempotency_key(request)
        payload = await command_body(request, RunRequest)
        record = await run_in_threadpool(service.accept, user.user_id, workflow_id, payload, key)
        response.headers["Location"] = f"/api/v1/runs/{record.id}"
        response.headers["ETag"] = f'"{record.state_version}"'
        return view(record)

    @router.post(
        "/workflows/{workflow_id}/preview-run",
        response_model=RunView,
        status_code=202,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": PreviewRequest.model_json_schema()}},
            },
            "parameters": mutation_headers
            + [
                {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
                for name in ("Idempotency-Key", "If-Match")
            ],
        },
    )
    async def preview(
        request: Request,
        response: Response,
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> RunView:
        security.check_csrf(request, user)
        key, token = idempotency_key(request), edit_token(request)
        payload = await command_body(request, PreviewRequest)
        record = await run_in_threadpool(
            service.preview, user.user_id, workflow_id, token, payload, key
        )
        response.headers["Location"] = f"/api/v1/runs/{record.id}"
        response.headers["ETag"] = f'"{record.state_version}"'
        return view(record)

    @router.post(
        "/workspaces/{workspace_id}/preview-run",
        response_model=RunView,
        status_code=202,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": UnsavedPreviewRequest.model_json_schema()}
                },
            },
            "parameters": mutation_headers
            + [
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
        },
    )
    async def preview_unsaved(
        request: Request,
        response: Response,
        workspace_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> RunView:
        security.check_csrf(request, user)
        key = idempotency_key(request)
        payload = await command_body(request, UnsavedPreviewRequest)
        record = await run_in_threadpool(
            service.preview_unsaved, user.user_id, workspace_id, payload, key
        )
        response.headers["Location"] = f"/api/v1/runs/{record.id}"
        response.headers["ETag"] = f'"{record.state_version}"'
        return view(record)

    @router.get("/workflows/{workflow_id}/runs", response_model=list[RunSummary])
    def library(
        workflow_id: UUID,
        user: Annotated[Principal, Depends(principal)],
        limit: int = Query(50, ge=1, le=100),
        before: UUID | None = None,
    ) -> list[RunSummary]:
        return [
            summary(run)
            for run in service.repository.list_own(user.user_id, workflow_id, limit, before)
        ]

    @router.get("/runs/{run_id}", response_model=RunView)
    def get(
        response: Response, run_id: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> RunView:
        run = service.repository.get(user.user_id, run_id)
        response.headers["ETag"] = f'"{run.state_version}"'
        return view(run)

    @router.get(
        "/runs/{run_id}/result/{format}",
        response_class=Response,
        responses={
            200: {
                "content": {
                    kind: {"schema": {"type": "string", "format": "binary"}}
                    for kind in ("application/json", "application/pdf", "application/octet-stream")
                }
            }
        },
    )
    def download_result(
        run_id: UUID, format: DownloadFormat, user: Annotated[Principal, Depends(principal)]
    ) -> Response:
        run = service.repository.get(user.user_id, run_id)
        if run.state != "SUCCEEDED" or not run.outputs or "result" not in run.outputs:
            raise APIError(404, "RUN_RESULT_UNAVAILABLE", "This run has no completed result.")
        try:
            name, media_type, data = result_file(run.outputs["result"], format)
        except ResultFileError as exc:
            raise APIError(
                422, str(exc), "This result cannot use the selected file format."
            ) from None
        return Response(
            data,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    @router.get("/runs/{run_id}/steps", response_model=list[StepView])
    def steps(run_id: UUID, user: Annotated[Principal, Depends(principal)]) -> list[dict[str, Any]]:
        return [
            {
                "id": step.id,
                "node_id": step.node_id,
                "ordinal": step.ordinal,
                "state": step.state,
                "attempts": step.attempts,
                "error_code": step.error_code,
                "error_details": step.error_details,
                "started_at": step.started_at,
                "finished_at": step.finished_at,
            }
            for step in service.repository.steps(user.user_id, run_id)
        ]

    @router.get("/runs/{run_id}/steps/{step_id}", response_model=StepDetailView)
    def step(
        run_id: UUID, step_id: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> dict[str, Any]:
        record, attempts = service.repository.get_step(user.user_id, run_id, step_id)
        return {
            "id": record.id,
            "node_id": record.node_id,
            "state": record.state,
            "attempts": record.attempts,
            "output": record.output,
            "error_code": record.error_code,
            "error_details": record.error_details,
            "history": [
                {
                    "attempt_number": attempt.attempt_number,
                    "started_at": attempt.started_at,
                    "finished_at": attempt.finished_at,
                    "input_digest": attempt.input_digest,
                    "error_code": attempt.error_code,
                    "error_details": attempt.error_details,
                    "outcome": attempt.state,
                }
                for attempt in attempts
            ],
        }

    @router.get("/runs/{run_id}/steps/{step_id}/action-input", response_model=ActionInputView)
    def action_input(
        run_id: UUID, step_id: UUID, user: Annotated[Principal, Depends(principal)]
    ) -> ActionInputView:
        captured = service.action_input(user.user_id, run_id, step_id)
        if captured is None:
            raise APIError(
                404, "ACTION_INPUT_UNAVAILABLE", "This attempt has no verifiable Action input."
            )
        return captured

    @router.get("/runs/{run_id}/events", response_model=list[RunEventView])
    def events(
        run_id: UUID,
        user: Annotated[Principal, Depends(principal)],
        after: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=100),
    ) -> list[dict[str, Any]]:
        return [
            {
                "sequence": event.sequence,
                "event_type": event.event_type,
                "state": event.state,
                "step_id": event.step_id,
                "node_id": event.node_id,
                "error_code": event.error_code,
                "created_at": event.created_at,
            }
            for event in service.repository.events(user.user_id, run_id, after, limit)
        ]

    @router.post(
        "/runs/{run_id}/resume",
        response_model=RunView,
        status_code=202,
        openapi_extra={
            "parameters": mutation_headers
            + [
                {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
                for name in ("Idempotency-Key", "If-Match")
            ]
        },
    )
    def resume(
        request: Request,
        response: Response,
        run_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> RunView:
        security.check_csrf(request, user)
        record = service.resume(
            user.user_id, run_id, state_version(request), idempotency_key(request)
        )
        response.headers["Location"] = f"/api/v1/runs/{record.id}"
        response.headers["ETag"] = f'"{record.state_version}"'
        return view(record)

    @router.post(
        "/runs/{run_id}/cancel",
        response_model=RunView,
        openapi_extra={
            "parameters": mutation_headers
            + [{"name": "If-Match", "in": "header", "required": True, "schema": {"type": "string"}}]
        },
    )
    def cancel(
        request: Request,
        response: Response,
        run_id: UUID,
        user: Annotated[Principal, Depends(principal)],
    ) -> RunView:
        security.check_csrf(request, user)
        record = service.repository.cancel(user.user_id, run_id, state_version(request))
        response.headers["ETag"] = f'"{record.state_version}"'
        return view(record)

    return router
