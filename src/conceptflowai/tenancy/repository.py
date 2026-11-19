"""Application membership checks complement PostgreSQL row-level security."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import Engine, select

from conceptflowai.db import transaction
from conceptflowai.tenancy.models import Membership, User, Workspace


@dataclass(frozen=True)
class WorkspaceAccess:
    id: UUID
    name: str
    role: str
    created_at: datetime
    lifecycle_state: str = "ACTIVE"
    lifecycle_version: int = 1


class TenancyRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def list_workspaces(self, user_id: UUID) -> list[WorkspaceAccess]:
        with transaction(self.engine, user_id=user_id) as session:
            rows = session.execute(
                select(Workspace, Membership.role)
                .join(Membership, Membership.workspace_id == Workspace.id)
                .join(User, User.id == Membership.user_id)
                .where(Membership.user_id == user_id, User.active.is_(True))
                .order_by(Workspace.created_at, Workspace.id)
            ).all()
            return [
                WorkspaceAccess(
                    row[0].id,
                    row[0].name,
                    row[1],
                    row[0].created_at,
                    row[0].lifecycle_state,
                    row[0].lifecycle_version,
                )
                for row in rows
            ]

    def get_workspace(self, user_id: UUID, workspace_id: UUID) -> WorkspaceAccess | None:
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            row = session.execute(
                select(Workspace, Membership.role)
                .join(Membership, Membership.workspace_id == Workspace.id)
                .join(User, User.id == Membership.user_id)
                .where(
                    Workspace.id == workspace_id,
                    Membership.user_id == user_id,
                    User.active.is_(True),
                )
            ).first()
            if row is None:
                return None
            return WorkspaceAccess(
                row[0].id,
                row[0].name,
                row[1],
                row[0].created_at,
                row[0].lifecycle_state,
                row[0].lifecycle_version,
            )
