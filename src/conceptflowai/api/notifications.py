"""Private in-app attention notices with durable recipient read receipts."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.scheduling import _schema
from conceptflowai.api.security import SessionSecurity
from conceptflowai.api.workflows import command_body
from conceptflowai.auth.models import Principal
from conceptflowai.operations.notifications import NotificationsRepository


class NotificationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    event_key: str
    category: str
    title: str
    state: str
    error_code: str | None
    target: str
    occurred_at: datetime
    read_at: datetime | None


class ReadNotifications(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    event_keys: tuple[str, ...] = Field(min_length=1, max_length=100)

    @field_validator("event_keys", mode="before")
    @classmethod
    def keys(cls, value: object) -> tuple[object, ...]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("Use an array of notification keys")
        return tuple(value)


class NotificationsReadView(BaseModel):
    marked: int


def notifications_router(
    repository: NotificationsRepository, security: SessionSecurity
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["notifications"])
    principal = security.current_principal

    @router.get("/workspaces/{workspace_id}/notifications", response_model=list[NotificationView])
    async def inbox(
        workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> list[NotificationView]:
        rows = await run_in_threadpool(repository.list, actor.user_id, workspace_id)
        return [NotificationView.model_validate(row) for row in rows]

    @router.post(
        "/workspaces/{workspace_id}/notifications/read",
        response_model=NotificationsReadView,
        openapi_extra=_schema(ReadNotifications),
    )
    async def mark_read(
        request: Request, workspace_id: UUID, actor: Annotated[Principal, Depends(principal)]
    ) -> NotificationsReadView:
        security.check_csrf(request, actor)
        body = await command_body(request, ReadNotifications)
        marked = await run_in_threadpool(
            repository.mark_read, actor.user_id, workspace_id, body.event_keys
        )
        return NotificationsReadView(marked=marked)

    return router
