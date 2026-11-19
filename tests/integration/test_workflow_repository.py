"""Real PostgreSQL authorization, concurrency and publication snapshot boundaries."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import RuntimeRoleError, transaction
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.models import Workflow, WorkflowDraft, WorkflowRevision
from conceptflowai.workflows.repository import (
    DraftRecord,
    PreparedRevision,
    RevisionRecord,
    WorkflowConflictError,
    WorkflowIdempotencyConflict,
    WorkflowNotFoundError,
    WorkflowPermissionError,
    WorkflowRecord,
    WorkflowRepository,
)

pytestmark = pytest.mark.integration
FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/workflow-schema/fixtures/sales-report.valid.json"
)


@dataclass(frozen=True)
class Actors:
    first: UUID
    first_workspace: UUID
    second: UUID
    second_workspace: UUID


@pytest.fixture
def actors(runtime_engine: Engine) -> Actors:
    store, tenancy = AuthStore(runtime_engine), TenancyRepository(runtime_engine)
    first = store.sign_in(VerifiedIdentity("workflow-tests", uuid4().hex, None, False), 600)[1]
    second = store.sign_in(VerifiedIdentity("workflow-tests", uuid4().hex, None, False), 600)[1]
    return Actors(
        first.user_id,
        tenancy.list_workspaces(first.user_id)[0].id,
        second.user_id,
        tenancy.list_workspaces(second.user_id)[0].id,
    )


def definition(workflow_id: UUID) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(FIXTURE.read_text())
    document.update(workflow_id="wf_" + workflow_id.hex, revision=0, name="Sales", description="")
    return document


def prepare(document: dict[str, Any], number: int) -> PreparedRevision:
    # Repository tests exercise storage atomicity with explicit synthetic hashes;
    # root service tests independently require trusted installed implementation pins.
    document["revision"] = number
    return document, "a" * 64, "b" * 64, [{"implementation_digest": "sha256:" + "c" * 64}]


def create(
    repository: WorkflowRepository,
    actors: Actors,
    *,
    user_id: UUID | None = None,
    workspace_id: UUID | None = None,
    key: str | None = None,
    request_hash: str = "a" * 64,
) -> tuple[WorkflowRecord, DraftRecord]:
    return repository.create(
        user_id or actors.first,
        workspace_id or actors.first_workspace,
        "Sales",
        "",
        definition,
        key or uuid4().hex,
        request_hash,
    )


def publish(
    repository: WorkflowRepository,
    actors: Actors,
    workflow: WorkflowRecord,
    draft: DraftRecord,
    *,
    key: str | None = None,
) -> RevisionRecord:
    return repository.publish(
        actors.first,
        workflow.id,
        draft.draft_edit_token,
        prepare,
        key or uuid4().hex,
        "a" * 64,
    )


def rename(document: dict[str, Any]) -> dict[str, Any]:
    document["name"] = "Changed"
    return document


def member(admin_engine: Engine, actors: Actors, role: str) -> None:
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.first_workspace, user_id=actors.second, role=role)
        )


def test_creation_survives_repository_recreation_and_is_idempotent(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors, key="same-command")
    assert workflow.published_revision is None
    assert draft.definition["workflow_id"] == "wf_" + workflow.id.hex
    assert draft.definition["revision"] == 0
    assert WorkflowRepository(runtime_engine).get(actors.first, workflow.id) == (workflow, draft)
    assert create(repository, actors, key="same-command") == (workflow, draft)
    with pytest.raises(WorkflowIdempotencyConflict):
        create(repository, actors, key="same-command", request_hash="b" * 64)


def test_concurrent_creation_retry_creates_one_workflow_and_draft(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create(repository, actors, key="duplicate"), range(2)))
    assert results[0] == results[1]
    assert repository.list_workflows(actors.first, actors.first_workspace) == [results[0][0]]


def test_foreign_workspace_and_spoofed_context_are_denied(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, _ = create(repository, actors)
    with pytest.raises(WorkflowNotFoundError):
        repository.get(actors.second, workflow.id)
    with pytest.raises(WorkflowNotFoundError):
        create(repository, actors, workspace_id=actors.second_workspace)
    with transaction(runtime_engine, actors.second, actors.first_workspace) as session:
        assert session.scalars(select(Workflow)).all() == []
        assert session.scalars(select(WorkflowDraft)).all() == []
    with transaction(runtime_engine, actors.first, actors.second_workspace) as session:
        assert session.scalars(select(Workflow)).all() == []
    with transaction(runtime_engine) as session:
        assert session.scalars(select(Workflow)).all() == []


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_read_only_members_can_read_but_cannot_mutate_or_publish(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors, role: str
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    member(admin_engine, actors, role)
    assert repository.get(actors.second, workflow.id)[1] == draft
    assert (
        repository.inspect_draft(actors.second, workflow.id, lambda session, document: document)
        == draft.definition
    )
    with pytest.raises(WorkflowPermissionError):
        create(repository, actors, user_id=actors.second)
    with pytest.raises(WorkflowPermissionError):
        repository.update_draft(actors.second, workflow.id, draft.draft_edit_token, rename)
    with pytest.raises(WorkflowPermissionError):
        repository.publish(
            actors.second, workflow.id, draft.draft_edit_token, prepare, uuid4().hex, "a" * 64
        )


@pytest.mark.parametrize("role", ["admin", "builder"])
def test_editing_members_can_update_and_publish(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors, role: str
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    member(admin_engine, actors, role)
    changed = repository.update_draft(actors.second, workflow.id, draft.draft_edit_token, rename)
    assert changed.last_editor_user_id == actors.second
    revision = repository.publish(
        actors.second, workflow.id, changed.draft_edit_token, prepare, uuid4().hex, "a" * 64
    )
    assert revision.publisher_user_id == actors.second
    assert revision.definition["name"] == "Changed"


def test_stale_edits_and_callback_errors_leave_definition_and_token_intact(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, old = create(repository, actors)
    changed = repository.update_draft(actors.first, workflow.id, old.draft_edit_token, rename)
    assert changed.draft_edit_token != old.draft_edit_token
    assert repository.get(actors.first, workflow.id)[0].name == "Changed"
    with pytest.raises(WorkflowConflictError):
        repository.update_draft(actors.first, workflow.id, old.draft_edit_token, rename)

    def fail(document: dict[str, Any]) -> dict[str, Any]:
        document["name"] = "Not committed"
        raise ValueError("Invalid operation")

    with pytest.raises(ValueError, match="Invalid operation"):
        repository.update_draft(actors.first, workflow.id, changed.draft_edit_token, fail)
    assert repository.get(actors.first, workflow.id)[1] == changed


def test_simultaneous_edits_accept_exactly_one_token(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)

    def edit(_: int) -> bool:
        try:
            repository.update_draft(actors.first, workflow.id, draft.draft_edit_token, rename)
            return True
        except WorkflowConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(edit, range(2))) == [False, True]


def test_publication_snapshots_are_immutable_and_do_not_replace_draft(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    first = publish(repository, actors, workflow, draft)
    stored, after = repository.get(actors.first, workflow.id)
    assert first.revision == stored.published_revision == 1
    assert first.definition["revision"] == 1
    assert after.definition == draft.definition and after.definition["revision"] == 0
    assert after.draft_edit_token != draft.draft_edit_token
    changed = repository.update_draft(actors.first, workflow.id, after.draft_edit_token, rename)
    second = publish(repository, actors, workflow, changed)
    assert second.revision == 2
    assert repository.get_revision(actors.first, workflow.id, 1) == first
    assert repository.get_revision(actors.first, workflow.id, 2) == second
    assert first.definition["name"] == "Sales" and second.definition["name"] == "Changed"
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.first) as session:
        session.execute(
            update(WorkflowRevision)
            .where(WorkflowRevision.id == first.id)
            .values(definition=second.definition)
        )
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.first) as session:
        session.execute(delete(WorkflowRevision).where(WorkflowRevision.id == first.id))
    assert repository.get_revision(actors.first, workflow.id, 1) == first


def test_publication_retries_cannot_change_body_or_source_token(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    first = publish(repository, actors, workflow, draft, key="same-publication")
    assert publish(repository, actors, workflow, draft, key="same-publication") == first
    current = repository.get(actors.first, workflow.id)[1]
    with pytest.raises(WorkflowIdempotencyConflict):
        repository.publish(
            actors.first,
            workflow.id,
            current.draft_edit_token,
            prepare,
            "same-publication",
            "a" * 64,
        )
    with pytest.raises(WorkflowIdempotencyConflict):
        repository.publish(
            actors.first, workflow.id, draft.draft_edit_token, prepare, "same-publication", "b" * 64
        )
    with pytest.raises(WorkflowConflictError):
        publish(repository, actors, workflow, draft)


def test_concurrent_publication_retry_creates_one_revision(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: publish(repository, actors, workflow, draft, key="duplicate"), range(2)
            )
        )
    assert results[0].id == results[1].id
    assert len(repository.list_revisions(actors.first, workflow.id)) == 1


def test_concurrent_different_publication_keys_accept_one_draft_token(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)

    def attempt(index: int) -> bool:
        try:
            publish(repository, actors, workflow, draft, key=f"publication-{index}")
            return True
        except WorkflowConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [False, True]
    assert len(repository.list_revisions(actors.first, workflow.id)) == 1


def test_failed_publication_and_resource_guard_leave_draft_unchanged(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)

    def fail(document: dict[str, Any], number: int) -> PreparedRevision:
        raise ValueError("Implementation not installed")

    with pytest.raises(ValueError, match="Implementation not installed"):
        repository.publish(
            actors.first, workflow.id, draft.draft_edit_token, fail, "failed", "a" * 64
        )

    def guard(session: Session, document: dict[str, Any]) -> None:
        assert session.info["workflow_workspace_id"] == str(actors.first_workspace)
        assert document == draft.definition
        raise ValueError("Resource authorization failed")

    with pytest.raises(ValueError, match="Resource authorization failed"):
        repository.publish(
            actors.first,
            workflow.id,
            draft.draft_edit_token,
            prepare,
            "guard",
            "a" * 64,
            resource_guard=guard,
        )
    assert repository.get(actors.first, workflow.id) == (workflow, draft)
    assert repository.list_revisions(actors.first, workflow.id) == []


def test_inspection_binds_expected_token_and_exposes_scoped_session(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    result = repository.inspect_draft(
        actors.first,
        workflow.id,
        lambda session, document: (session.info["workflow_workspace_id"], document),
        expected_token=draft.draft_edit_token,
    )
    assert result == (str(actors.first_workspace), draft.definition)
    with pytest.raises(WorkflowConflictError):
        repository.inspect_draft(
            actors.first, workflow.id, lambda session, document: None, expected_token="stale"
        )


def test_list_pagination_and_revision_foreign_access(
    runtime_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflows = [create(repository, actors)[0] for _ in range(3)]
    first_page = repository.list_workflows(actors.first, actors.first_workspace, 2)
    second_page = repository.list_workflows(
        actors.first, actors.first_workspace, 2, first_page[-1].id
    )
    assert {row.id for row in first_page + second_page} == {row.id for row in workflows}
    workflow = workflows[0]
    for _ in range(3):
        draft = repository.get(actors.first, workflow.id)[1]
        publish(repository, actors, workflow, draft)
    assert [row.revision for row in repository.list_revisions(actors.first, workflow.id, 2)] == [
        3,
        2,
    ]
    assert [row.revision for row in repository.list_revisions(actors.first, workflow.id, 2, 2)] == [
        1
    ]
    with pytest.raises(WorkflowNotFoundError):
        repository.get_revision(actors.second, workflow.id, 1)
    with pytest.raises(WorkflowNotFoundError):
        repository.get_revision(actors.first, workflow.id, 99)
    with pytest.raises(WorkflowNotFoundError):
        repository.list_workflows(actors.second, actors.first_workspace)


def test_role_downgrade_revocation_and_deactivation_recheck_access(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    member(admin_engine, actors, "builder")
    revision = repository.publish(
        actors.second, workflow.id, draft.draft_edit_token, prepare, "retry", "a" * 64
    )
    with transaction(admin_engine) as session:
        session.execute(
            update(Membership)
            .where(
                Membership.workspace_id == actors.first_workspace,
                Membership.user_id == actors.second,
            )
            .values(role="viewer")
        )
    with pytest.raises(WorkflowPermissionError):
        repository.publish(
            actors.second, workflow.id, draft.draft_edit_token, prepare, "retry", "a" * 64
        )
    assert repository.get_revision(actors.second, workflow.id, 1) == revision
    with transaction(admin_engine) as session:
        session.execute(
            delete(Membership).where(
                Membership.workspace_id == actors.first_workspace,
                Membership.user_id == actors.second,
            )
        )
    with pytest.raises(WorkflowNotFoundError):
        repository.get(actors.second, workflow.id)
    with transaction(admin_engine) as session:
        session.execute(update(User).where(User.id == actors.first).values(active=False))
    with pytest.raises(WorkflowNotFoundError):
        repository.get(actors.first, workflow.id)


def test_creator_membership_revocation_preserves_shared_workflow_and_history(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    member(admin_engine, actors, "builder")
    workflow, draft = create(repository, actors, user_id=actors.second)
    revision = repository.publish(
        actors.second, workflow.id, draft.draft_edit_token, prepare, "publish", "a" * 64
    )
    with transaction(admin_engine) as session:
        session.execute(
            delete(Membership).where(
                Membership.workspace_id == actors.first_workspace,
                Membership.user_id == actors.second,
            )
        )
    with pytest.raises(WorkflowNotFoundError):
        repository.get(actors.second, workflow.id)
    remaining, _ = repository.get(actors.first, workflow.id)
    assert remaining.owner_user_id == actors.second
    assert repository.get_revision(actors.first, workflow.id, 1) == revision


def test_database_enforces_identity_composite_references_and_monotonic_pointer(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repository = WorkflowRepository(runtime_engine)
    workflow, draft = create(repository, actors)
    first = publish(repository, actors, workflow, draft)
    current = repository.get(actors.first, workflow.id)[1]
    publish(repository, actors, workflow, current)
    with pytest.raises(DBAPIError), transaction(runtime_engine, actors.first) as session:
        session.execute(
            update(Workflow).where(Workflow.id == workflow.id).values(owner_user_id=actors.second)
        )
    with pytest.raises(IntegrityError), transaction(runtime_engine, actors.first) as session:
        session.execute(
            update(Workflow).where(Workflow.id == workflow.id).values(published_revision=1)
        )
    with pytest.raises(IntegrityError), transaction(admin_engine) as session:
        session.execute(
            insert(WorkflowRevision).values(
                id=uuid4(),
                workflow_id=workflow.id,
                workspace_id=actors.second_workspace,
                revision=1,
                definition=first.definition,
                definition_hash="a" * 64,
                execution_hash="b" * 64,
                pinned_dependencies=first.pinned_dependencies,
                publisher_user_id=actors.second,
                source_draft_edit_token=str(uuid4()),
                idempotency_key="foreign",
                request_hash="a" * 64,
            )
        )
    invalid = copy.deepcopy(current.definition)
    invalid.pop("workflow_id")
    with pytest.raises(IntegrityError), transaction(admin_engine) as session:
        session.execute(
            update(WorkflowDraft)
            .where(WorkflowDraft.workflow_id == workflow.id)
            .values(definition=invalid)
        )


def test_runtime_guard_rejects_admin_and_artifact_worker_has_no_workflow_access(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    workflow, _ = create(WorkflowRepository(runtime_engine), actors)
    with pytest.raises(RuntimeRoleError):
        WorkflowRepository(admin_engine).get(actors.first, workflow.id)
    with admin_engine.connect() as connection:
        for table in ("workflows", "workflow_drafts", "workflow_revisions"):
            assert (
                connection.scalar(
                    text(
                        "SELECT has_table_privilege('conceptflowai_artifact_worker', "
                        ":table, 'SELECT')"
                    ),
                    {"table": table},
                )
                is False
            )
