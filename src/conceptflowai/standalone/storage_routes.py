"""Same-origin capability transfer endpoints; application APIs authorize minting."""

import asyncio

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from conceptflowai.artifacts.storage import StorageError, StorageLimitExceeded, StorageMissing
from conceptflowai.standalone.storage import (
    LocalStorage,
    StorageCapabilityError,
    StorageUploadRejected,
    UploadWriter,
)

_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
}


def _token(request: Request) -> str:
    if set(request.query_params) != {"token"} or len(request.query_params.getlist("token")) != 1:
        raise StorageCapabilityError()
    return request.query_params["token"]


def _error(error: BaseException, request: Request) -> JSONResponse:
    status, code, message = 503, "LOCAL_STORAGE_UNAVAILABLE", "Private file storage is unavailable."
    if isinstance(error, StorageCapabilityError):
        status, code, message = (
            403,
            "LOCAL_STORAGE_CAPABILITY_INVALID",
            "This file link is invalid or expired.",
        )
    elif isinstance(error, StorageUploadRejected):
        status, code, message = (
            422,
            "LOCAL_STORAGE_UPLOAD_REJECTED",
            "Upload bytes and headers must match the reserved file.",
        )
    elif isinstance(error, StorageMissing):
        status, code, message = (
            404,
            "LOCAL_STORAGE_OBJECT_UNAVAILABLE",
            "This file version is unavailable.",
        )
    elif isinstance(error, StorageLimitExceeded):
        status, code, message = (
            413,
            "LOCAL_STORAGE_LIMIT_EXCEEDED",
            "The private file exceeds its permitted size.",
        )
    elif isinstance(error, TimeoutError | ClientDisconnect):
        status, code, message = (
            408,
            "LOCAL_STORAGE_UPLOAD_TIMEOUT",
            "The upload did not finish in time.",
        )
    return JSONResponse(
        {
            "error": {
                "code": code,
                "message": message,
                "retryable": False,
                "request_id": getattr(request.state, "request_id", None),
            }
        },
        status_code=status,
        headers=_HEADERS,
    )


def local_storage_router(storage: LocalStorage) -> APIRouter:
    router = APIRouter(prefix="/api/v1/local-storage", tags=["local file transfers"])

    @router.put("/object", status_code=204, response_class=Response, include_in_schema=False)
    async def upload(request: Request) -> Response:
        writer: UploadWriter | None = None
        try:
            for name in ("Content-Type", "x-amz-checksum-sha256"):
                if len(request.headers.getlist(name)) != 1:
                    raise StorageUploadRejected()
            if (
                len(request.headers.getlist("Content-Length")) > 1
                or request.headers.get("Content-Encoding", "identity") != "identity"
            ):
                raise StorageUploadRejected()
            async with asyncio.timeout(storage.timeout_seconds):
                writer = await run_in_threadpool(
                    storage.begin_upload, _token(request), request.headers
                )
                async for chunk in request.stream():
                    await run_in_threadpool(writer.write, chunk)
                stored = await run_in_threadpool(writer.finish)
            return Response(
                status_code=204, headers={**_HEADERS, "x-amz-version-id": stored.version_id}
            )
        except (StorageError, TimeoutError, ClientDisconnect) as error:
            return _error(error, request)
        finally:
            if writer is not None:
                await run_in_threadpool(writer.close)

    @router.get("/object", response_class=Response, include_in_schema=False)
    async def download(request: Request) -> Response:
        try:
            result: tuple[bytes, str] = await run_in_threadpool(storage.download, _token(request))
            return Response(
                result[0],
                media_type="application/octet-stream",
                headers={**_HEADERS, "Content-Disposition": result[1]},
            )
        except StorageError as error:
            return _error(error, request)

    return router
