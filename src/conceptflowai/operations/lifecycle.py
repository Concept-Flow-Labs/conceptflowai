"""Workspace lifecycle projection shared by authorization and worker boundaries."""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from conceptflowai.tenancy.models import Workspace


def workspace_active(session: Session, workspace_id: UUID, *, lock: bool = False) -> bool:
    if lock:
        # Shared work authorization and exclusive deletion use the same key as
        # run admission. Hold only across local SQL/signing, never provider IO.
        session.execute(
            text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:workspace,0))"),
            {"workspace": str(workspace_id)},
        )
    return (
        session.scalar(select(Workspace.lifecycle_state).where(Workspace.id == workspace_id))
        == "ACTIVE"
    )
