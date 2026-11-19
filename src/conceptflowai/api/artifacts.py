"""Private artifact HTTP contracts; uploads go directly to signed storage URLs."""

import re
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SessionSecurity
from conceptflowai.artifacts.repository import ArtifactRecord
from conceptflowai.artifacts.service import ArtifactService, UploadRequest
from conceptflowai.auth.models import Principal


class ArtifactView(BaseModel):
    id: UUID
    workspace_id: UUID
    file_name: str
    media_type: str
    size_bytes: int
    sha256: str | None
    state: str
    validation_policy: str | None
    error_code: str | None
    upload_expires_at: datetime
    expires_at: datetime


class UploadView(BaseModel):
    artifact: ArtifactView
    upload_url: str | None = Field(repr=False)
    upload_headers: dict[str, str]
    upload_method: str = "PUT"


class DownloadView(BaseModel):
    url: str = Field(repr=False)
    expires_in_seconds: int


def artifact_view(artifact: ArtifactRecord) -> ArtifactView:
    return ArtifactView(
        id=artifact.id,
        workspace_id=artifact.workspace_id,
        file_name=artifact.file_name,
        media_type=artifact.media_type,
        size_bytes=artifact.verified_size_bytes
        if artifact.verified_size_bytes is not None
        else artifact.expected_size_bytes,
        sha256=artifact.verified_sha256,
        state=artifact.state,
        validation_policy=artifact.scan_policy,
        error_code=artifact.error_code,
        upload_expires_at=artifact.upload_expires_at,
        expires_at=artifact.expires_at,
    )


def artifact_router(service: ArtifactService, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1/artifacts", tags=["artifacts"])
    current_principal = security.current_principal

    mutation_headers = [
        {"name": name, "in": "header", "required": True, "schema": {"type": "string"}}
        for name in ("Origin", "X-CSRF-Token")
    ]

    @router.post(
        "/uploads",
        response_model=UploadView,
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": UploadRequest.model_json_schema()}},
            },
            "parameters": [
                *mutation_headers,
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 128,
                        "pattern": r"^[A-Za-z0-9._:-]+$",
                    },
                },
            ],
        },
    )
    async def reserve(
        request: Request, user: Annotated[Principal, Depends(current_principal)]
    ) -> UploadView:
        security.check_csrf(request, user)
        key = request.headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
            raise APIError(
                422,
                "IDEMPOTENCY_KEY_REQUIRED",
                "Provide an Idempotency-Key of 1–128 letters, digits or ._:- characters.",
            )
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 16_384:
                raise APIError(
                    413, "REQUEST_TOO_LARGE", "Upload reservation metadata is too large."
                )
            body.extend(chunk)
        try:
            payload = UploadRequest.model_validate_json(body)
        except ValidationError:
            raise APIError(
                422,
                "UPLOAD_METADATA_INVALID",
                "Provide valid workspace, CSV filename, size and SHA-256 metadata.",
            ) from None
        reserved = await run_in_threadpool(service.reserve, user.user_id, payload, key)
        return UploadView(
            artifact=artifact_view(reserved.artifact),
            upload_url=reserved.upload.url if reserved.upload else None,
            upload_headers=reserved.upload.headers if reserved.upload else {},
        )

    @router.get("/{artifact_id}", response_model=ArtifactView)
    def metadata(
        artifact_id: UUID, user: Annotated[Principal, Depends(current_principal)]
    ) -> ArtifactView:
        return artifact_view(service.get(user.user_id, artifact_id))

    @router.post(
        "/{artifact_id}/complete",
        response_model=ArtifactView,
        status_code=202,
        openapi_extra={"parameters": mutation_headers},
    )
    def complete(
        request: Request,
        artifact_id: UUID,
        response: Response,
        user: Annotated[Principal, Depends(current_principal)],
    ) -> ArtifactView:
        security.check_csrf(request, user)
        artifact = service.complete(user.user_id, artifact_id)
        if artifact.state == "READY":
            response.status_code = 200
        response.headers["Location"] = f"/api/v1/artifacts/{artifact.id}"
        return artifact_view(artifact)

    @router.get("/{artifact_id}/preview")
    def preview(
        artifact_id: UUID,
        user: Annotated[Principal, Depends(current_principal)],
        sheet_name: Annotated[str | None, Query(min_length=1, max_length=31)] = None,
        header_row: Annotated[int, Query(ge=1, le=20)] = 1,
    ) -> dict[str, Any]:
        return service.preview(user.user_id, artifact_id, sheet_name, header_row)

    @router.get("/{artifact_id}/download", response_model=DownloadView)
    def download(
        artifact_id: UUID, user: Annotated[Principal, Depends(current_principal)]
    ) -> DownloadView:
        url, ttl = service.download(user.user_id, artifact_id)
        return DownloadView(url=url, expires_in_seconds=ttl)

    return router
