"""Workflow archival changes admission authority, never admitted run execution."""

from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

LibraryState = Literal["active", "draft", "unpublished", "published", "archived", "all"]
MAX_LIFECYCLE_VERSION = 2_147_483_647


class WorkflowArchivedError(Exception):
    code = "WORKFLOW_ARCHIVED"


class WorkflowLifecycleConflictError(Exception):
    pass


def lifecycle_etag(version: int) -> str:
    if type(version) is not int or not 1 <= version <= MAX_LIFECYCLE_VERSION:
        raise ValueError("Invalid workflow lifecycle version")
    return f'"{version}"'


def require_active_workflow(
    session: Session, workflow_id: UUID, workspace_id: UUID, *, lock: bool = False
) -> None:
    # The database projection always locks and checks current metadata. The flag
    # lets mutation call sites make their required lock ordering explicit too.
    if lock:
        session.execute(
            text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:workspace,0))"),
            {"workspace": str(workspace_id)},
        )
    admitted = session.scalar(
        text("SELECT public.workflow_active(:workflow,:workspace)"),
        {"workflow": workflow_id, "workspace": workspace_id},
    )
    if admitted is not True:
        raise WorkflowArchivedError
