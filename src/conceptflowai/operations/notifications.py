"""Bounded recipient-only attention inbox derived from authoritative private state."""

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from conceptflowai.connections.models import SourceConnection, SourceImportJob
from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.delivery.models import DeliveryEffect
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.operations.models import NotificationRead
from conceptflowai.planning.models import PlanningJob
from conceptflowai.runtime.models import Run
from conceptflowai.scheduling.models import InputItem, ScheduleBinding
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.documents import canonical_hash

MAX_NOTIFICATIONS = 100
RETENTION_DAYS = 30


class NotificationError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class Notification:
    event_key: str
    category: str
    title: str
    state: str
    error_code: str | None
    target: str
    occurred_at: datetime
    read_at: datetime | None = None


def notification(
    category: str,
    identifier: UUID,
    state: str,
    code: str | None,
    at: datetime,
    target: str,
    title: str,
) -> Notification:
    # Payloads and source labels never become notification content or event keys.
    return Notification(
        canonical_hash({"category": category, "id": str(identifier), "state": state}),
        category,
        title,
        state,
        code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) else None,
        target,
        at,
    )


def _inbox(
    session: Session, user_id: UUID, workspace_id: UUID, now: datetime
) -> list[Notification]:
    # All sources independently apply SQL RLS plus an explicit recipient filter.
    # Projection selects metadata only, with a hard per-source bound.
    since = now - timedelta(days=RETENTION_DAYS)
    rows: list[Notification] = []
    sources = (
        (
            Run,
            Run.initiator_user_id,
            Run.finished_at,
            {"FAILED"},
            "run",
            "Run needs attention",
            "/app/runs/",
        ),
        (
            PlanningJob,
            PlanningJob.actor_user_id,
            PlanningJob.finished_at,
            {"FAILED"},
            "planning",
            "Planning failed",
            "/app/plans/",
        ),
        (
            DeliveryEffect,
            DeliveryEffect.actor_user_id,
            DeliveryEffect.created_at,
            {"NOT_ACCEPTED", "INDETERMINATE"},
            "delivery",
            "Report notice needs attention",
            "/app/deliveries/",
        ),
        (
            ScheduleBinding,
            ScheduleBinding.owner_user_id,
            ScheduleBinding.updated_at,
            {"NEEDS_ATTENTION"},
            "schedule",
            "Schedule needs attention",
            "/app/schedules/",
        ),
        (
            SourceConnection,
            SourceConnection.owner_user_id,
            SourceConnection.updated_at,
            {"NEEDS_AUTH"},
            "connection",
            "Connection needs review",
            "/app/connections/",
        ),
        (
            SourceImportJob,
            SourceImportJob.owner_user_id,
            SourceImportJob.finished_at,
            {"FAILED", "NEEDS_ATTENTION"},
            "import",
            "Source import needs attention",
            "/app/connection-imports/",
        ),
        (
            InputItem,
            InputItem.owner_user_id,
            InputItem.updated_at,
            {"NEEDS_ATTENTION", "QUARANTINED"},
            "input",
            "Input needs attention",
            "/app/inputs/",
        ),
    )
    for model, owner, timestamp, states, category, title, prefix in sources:
        target = model.collection_id if model is InputItem else model.id
        query = (
            select(model.id, model.state, model.error_code, timestamp, target)
            .where(
                model.workspace_id == workspace_id,
                owner == user_id,
                model.state.in_(states),
                timestamp >= since,
            )
            .order_by(timestamp.desc(), model.id.desc())
            .limit(MAX_NOTIFICATIONS)
        )
        for identifier, state, code, occurred_at, target_id in session.execute(query):
            assert isinstance(occurred_at, datetime)
            rows.append(
                notification(
                    category, identifier, state, code, occurred_at, prefix + str(target_id), title
                )
            )
    for identifier, expires_at in session.execute(
        select(SourceConnection.id, SourceConnection.expires_at)
        .where(
            SourceConnection.workspace_id == workspace_id,
            SourceConnection.owner_user_id == user_id,
            SourceConnection.state == "ACTIVE",
            SourceConnection.expires_at <= now,
            SourceConnection.expires_at >= since,
        )
        .order_by(SourceConnection.expires_at.desc(), SourceConnection.id.desc())
        .limit(MAX_NOTIFICATIONS)
    ):
        rows.append(
            notification(
                "connection",
                identifier,
                "EXPIRED",
                "SOURCE_GRANT_EXPIRED",
                expires_at,
                "/app/connections/" + str(identifier),
                "Connection grant expired",
            )
        )
    rows.sort(key=lambda item: (item.occurred_at, item.event_key), reverse=True)
    return rows[:MAX_NOTIFICATIONS]


class NotificationsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @staticmethod
    def _authorize(session: Session, user_id: UUID, workspace_id: UUID) -> datetime:
        if not workspace_active(session, workspace_id, lock=True) or not session.scalar(
            select(Membership.user_id)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.workspace_id == workspace_id,
                Membership.user_id == user_id,
                User.active.is_(True),
            )
        ):
            raise NotificationError(404, "WORKSPACE_NOT_FOUND", "Workspace not found.")
        now = session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)
        return now.astimezone(UTC)

    def list(self, user_id: UUID, workspace_id: UUID) -> list[Notification]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            now = self._authorize(session, user_id, workspace_id)
            rows = _inbox(session, user_id, workspace_id, now)
            keys = [item.event_key for item in rows]
            read = (
                {
                    row.event_key: row.read_at
                    for row in session.scalars(
                        select(NotificationRead).where(
                            NotificationRead.workspace_id == workspace_id,
                            NotificationRead.recipient_user_id == user_id,
                            NotificationRead.event_key.in_(keys),
                        )
                    )
                }
                if keys
                else {}
            )
            return [replace(item, read_at=read.get(item.event_key)) for item in rows]

    def mark_read(self, user_id: UUID, workspace_id: UUID, event_keys: tuple[str, ...]) -> int:
        if (
            not 1 <= len(event_keys) <= MAX_NOTIFICATIONS
            or len(set(event_keys)) != len(event_keys)
            or any(re.fullmatch(r"[0-9a-f]{64}", key) is None for key in event_keys)
        ):
            raise NotificationError(
                422, "NOTIFICATION_KEYS_INVALID", "Select distinct current notification keys."
            )
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            now = self._authorize(session, user_id, workspace_id)
            visible = {item.event_key for item in _inbox(session, user_id, workspace_id, now)}
            if not set(event_keys) <= visible:
                raise NotificationError(404, "NOTIFICATION_NOT_FOUND", "Notification not found.")
            for key in event_keys:
                session.execute(
                    insert(NotificationRead)
                    .values(
                        workspace_id=workspace_id,
                        recipient_user_id=user_id,
                        event_key=key,
                        read_at=now,
                    )
                    .on_conflict_do_nothing()
                )
            # Cooperative retention removes only this recipient's old read receipts.
            session.query(NotificationRead).filter(
                NotificationRead.workspace_id == workspace_id,
                NotificationRead.recipient_user_id == user_id,
                NotificationRead.read_at < now - timedelta(days=RETENTION_DAYS),
            ).delete(synchronize_session=False)
            return len(event_keys)
