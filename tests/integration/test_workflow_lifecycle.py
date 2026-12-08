"""Real workflow archive authority, stable retries and unchanged accepted execution."""

import copy
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.api.runs import view as run_view
from conceptflowai.artifacts.generated import GeneratedArtifacts
from conceptflowai.db import transaction
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.operations.repository import OperationsRepository
from conceptflowai.planning.models import PlanningBudgetWindow, PlanningJob
from conceptflowai.planning.repository import PlanningJobs, PlanningRepository
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.runtime.models import Run, RuntimeOutbox, RuntimeWorkspaceCapacity
from conceptflowai.runtime.repository import RunRepository, RuntimeJobs, RuntimeNotFoundError
from conceptflowai.runtime.service import RunAdmissionLimits
from conceptflowai.scheduling.models import RunInputAssignment, ScheduleBinding
from conceptflowai.scheduling.repository import (
    BindingSpec,
    CollectionSpec,
    SchedulerJobs,
    SchedulingConflictError,
    SchedulingRepository,
)
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.models import Workflow, WorkflowDraft, WorkflowRevision
from conceptflowai.workflows.repository import (
    WorkflowDeletePermissionError,
    WorkflowIdempotencyConflict,
    WorkflowNotFoundError,
    WorkflowRepository,
)
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_delivery_repository import delivery_engine as delivery_engine
from tests.integration.test_generated_artifacts import stage
from tests.integration.test_identity_api import sign_in
from tests.integration.test_planning_repository import LIMITS, ready, submission
from tests.integration.test_planning_repository import Actors as PlanningActors
from tests.integration.test_planning_repository import planning_engine as planning_engine
from tests.integration.test_runtime_repository import Actors, accept, complete
from tests.integration.test_runtime_repository import actors as _runtime_actors
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine
from tests.integration.test_scheduling_repository import COLUMNS, advance, artifact, kernel, setup
from tests.integration.test_scheduling_repository import actors as actors
from tests.integration.test_scheduling_repository import scheduler_engine as scheduler_engine
from tests.integration.test_workflow_api import api, create, headers, patch, workspace
from tests.integration.test_workflow_repository import definition, prepare

pytestmark = pytest.mark.integration
# Scheduling cleanup must remove FK children before the runtime actor finalizer.
runtime_actors = _runtime_actors


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


@pytest.fixture
def client(runtime_engine: Engine, runtime_database_url: str) -> Iterator[TestClient]:
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as result:
        sign_in(result)
        yield result


def lifecycle_headers(client: TestClient, token: str, key: str | None = None) -> dict[str, str]:
    return headers(client, token, key or uuid4().hex)


def transition(
    client: TestClient,
    workflow_id: str,
    token: str,
    *,
    archived: bool = True,
    key: str | None = None,
) -> Any:
    return client.post(
        f"/api/v1/workflows/{workflow_id}/{'archive' if archived else 'unarchive'}",
        headers=lifecycle_headers(client, token, key),
    )


def current(client: TestClient, workflow_id: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/workflows/{workflow_id}")
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


def archive_repository(
    repository: WorkflowRepository, actors: Actors, *, key: str | None = None
) -> Any:
    workflow = repository.get(actors.owner, actors.workflow)[0]
    return repository.transition_lifecycle(
        actors.owner,
        actors.workflow,
        workflow.lifecycle_version,
        True,
        key or uuid4().hex,
        "a" * 64,
    )


@pytest.mark.parametrize("archived", [False, True])
def test_delete_removes_draft_and_workflow_from_every_library_state(
    client: TestClient, runtime_engine: Engine, admin_engine: Engine, archived: bool
) -> None:
    identifier, draft_token, initial = create(client)
    other, _, _ = create(client)
    endpoint = f"/api/v1/workflows/{identifier}"
    assert client.delete(endpoint, headers=headers(client)).status_code == 428
    assert client.delete(endpoint, headers=headers(client, draft_token)).status_code == 422
    changed = patch(client, identifier, draft_token, [{"op": "set_metadata", "name": "Changed"}])
    assert changed.status_code == 200, changed.text
    before = current(client, identifier)
    if archived:
        assert transition(client, identifier, before["lifecycle_etag"]).status_code == 200
        assert (
            client.delete(endpoint, headers=headers(client, before["deletion_etag"])).status_code
            == 409
        )
        before = current(client, identifier)
    stale = client.delete(endpoint, headers=headers(client, initial["workflow"]["deletion_etag"]))
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "WORKFLOW_DELETE_CONFLICT"
    assert client.delete(endpoint, headers={"If-Match": before["deletion_etag"]}).status_code == 403

    auth = headers(client, before["deletion_etag"])
    assert client.request("DELETE", endpoint, headers=auth, json={}).status_code == 422
    deleted = client.delete(endpoint, headers=auth)
    assert deleted.status_code == 204 and not deleted.content
    assert deleted.headers["cache-control"] == "no-store"
    assert client.delete(endpoint, headers=auth).status_code == 204
    for path in ("", "/draft", "/revisions", "/export", "/runs"):
        assert client.get(endpoint + path).status_code == 404
    assert transition(client, identifier, '"2"', archived=False).status_code == 404
    with transaction(runtime_engine, UUID(before["owner_user_id"])) as session:
        result = session.scalar(
            text("SELECT workflow_set_lifecycle(:workflow,2,false,:key,:hash)"),
            {"workflow": UUID(identifier), "key": uuid4().hex, "hash": "a" * 64},
        )
        assert result == {"status": "not_found"}
    library = f"/api/v1/workspaces/{workspace(client)}/workflows"
    for state in ("active", "draft", "published", "archived", "all"):
        response = client.get(library, params={"state": state})
        assert response.status_code == 200
        assert identifier not in {item["id"] for item in response.json()}
    assert other in {item["id"] for item in client.get(library).json()}
    with admin_engine.connect() as connection:
        assert connection.scalar(select(Workflow.deleted_at).where(Workflow.id == UUID(identifier)))
        assert (
            connection.scalar(
                select(WorkflowDraft.workflow_id).where(
                    WorkflowDraft.workflow_id == UUID(identifier)
                )
            )
            is None
        )


def test_delete_checks_membership_and_role_with_current_workflow_owner(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    workflows = WorkflowRepository(runtime_engine)
    workflow, _ = workflows.get(actors.owner, actors.workflow)
    version = (workflow.lifecycle_version, workflow.updated_at)
    with pytest.raises(WorkflowNotFoundError):
        workflows.delete(actors.outsider, workflow.id, *version)
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="builder"
            )
        )
    with pytest.raises(WorkflowDeletePermissionError):
        workflows.delete(actors.outsider, workflow.id, *version)
    builder_key = uuid4().hex
    builder_workflow, _ = workflows.create(
        actors.outsider, actors.workspace, "Builder draft", "", definition, builder_key, "a" * 64
    )
    builder_version = (builder_workflow.lifecycle_version, builder_workflow.updated_at)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Membership)
            .where(
                Membership.workspace_id == actors.workspace, Membership.user_id == actors.outsider
            )
            .values(role="viewer")
        )
    with pytest.raises(WorkflowDeletePermissionError):
        workflows.delete(actors.outsider, builder_workflow.id, *builder_version)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Membership)
            .where(
                Membership.workspace_id == actors.workspace, Membership.user_id == actors.outsider
            )
            .values(role="builder")
        )
    workflows.delete(actors.outsider, builder_workflow.id, *builder_version)
    with pytest.raises(WorkflowIdempotencyConflict):
        workflows.create(
            actors.outsider,
            actors.workspace,
            "Builder draft",
            "",
            definition,
            builder_key,
            "a" * 64,
        )
    with admin_engine.begin() as connection:
        connection.execute(
            update(Membership)
            .where(
                Membership.workspace_id == actors.workspace, Membership.user_id == actors.outsider
            )
            .values(role="admin")
        )
    workflows.delete(actors.outsider, workflow.id, *version)


def test_delete_stops_schedules_and_new_admission_but_preserves_accepted_runs(
    runtime_engine: Engine, admin_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    workflows, runs = WorkflowRepository(runtime_engine), RunRepository(runtime_engine)
    schedules, schedule, _ = setup(runtime_engine, admin_engine, actors, attach=False)
    assert schedule.state == "ACTIVE"
    accepted = accept(runs, actors)
    workflow, _ = workflows.get(actors.owner, actors.workflow)
    workflows.delete(actors.owner, workflow.id, workflow.lifecycle_version, workflow.updated_at)

    assert schedules.get_binding(actors.owner, schedule.id).state == "PAUSED"
    with pytest.raises(RuntimeNotFoundError):
        accept(runs, actors)
    with pytest.raises(WorkflowNotFoundError):
        workflows.get_revision(actors.owner, workflow.id, 1)
    with transaction(runtime_engine, actors.owner, actors.workspace) as session:
        assert (
            session.scalar(
                select(WorkflowRevision.id).where(WorkflowRevision.workflow_id == workflow.id)
            )
            is None
        )
    jobs = RuntimeJobs(runtime_worker_engine)
    for ordinal in range(4):
        claim = jobs.claim("deleted-workflow-run")
        assert claim is not None and claim.run.id == accepted.id and claim.step.ordinal == ordinal
        assert complete(jobs, claim, final=ordinal == 3)
    result = runs.get(actors.owner, accepted.id)
    assert result.state == "SUCCEEDED" and result.outputs == {"report": "fixture-result"}
    presentation = run_view(result).presentation
    assert presentation["name"] == result.definition["name"]
    assert presentation["outputs"]["report"]["node_id"] == "download"
    assert all("config" not in node for node in presentation["nodes"])


def test_archive_restore_is_guarded_metadata_only_and_old_ack_never_rearchives(
    client: TestClient, admin_engine: Engine
) -> None:
    identifier, draft_token, original = create(client)
    before = current(client, identifier)
    assert before["lifecycle_state"] == "ACTIVE" and before["lifecycle_version"] == 1
    assert before["archived_at"] is None and before["lifecycle_etag"] == '"1"'
    original_draft = client.get(f"/api/v1/workflows/{identifier}/draft").json()
    key = uuid4().hex
    archived = transition(client, identifier, before["lifecycle_etag"], key=key)
    assert archived.status_code == 200, archived.text
    ack = archived.json()
    assert ack["workflow_id"] == identifier
    assert ack["lifecycle_state"] == "ARCHIVED" and ack["lifecycle_version"] == 2
    assert ack["archived_at"] is not None and archived.headers["etag"] == '"2"'
    assert ack["lifecycle_etag"] == archived.headers["etag"]
    assert archived.headers["cache-control"] == "no-store"
    assert client.get(f"/api/v1/workflows/{identifier}/draft").json() == original_draft
    assert client.get(f"/api/v1/workflows/{identifier}/revisions").json() == []
    assert client.get(f"/api/v1/workflows/{identifier}/runs").json() == []
    assert client.get(f"/api/v1/workflows/{identifier}/export").status_code == 200
    assert current(client, identifier)["name"] == original["workflow"]["name"]
    assert transition(client, identifier, before["lifecycle_etag"], key=key).json() == ack
    restored = transition(client, identifier, archived.headers["etag"], archived=False)
    assert restored.status_code == 200, restored.text
    restored_body = restored.json()
    assert restored_body["lifecycle_state"] == "ACTIVE" and restored_body["lifecycle_version"] == 3
    assert restored_body["archived_at"] is None and restored.headers["etag"] == '"3"'
    replay = transition(client, identifier, before["lifecycle_etag"], key=key)
    assert replay.status_code == 200 and replay.json() == ack
    assert current(client, identifier)["lifecycle_state"] == "ACTIVE"
    assert current(client, identifier)["lifecycle_version"] == 3
    assert transition(client, identifier, restored.headers["etag"], key=key).status_code == 409
    assert (
        patch(
            client, identifier, draft_token, [{"op": "set_metadata", "name": "Restored edit"}]
        ).status_code
        == 200
    )
    with admin_engine.connect() as connection:
        assert connection.scalar(select(Run.id).where(Run.workflow_id == UUID(identifier))) is None
        assert (
            connection.scalar(
                select(ScheduleBinding.id).where(ScheduleBinding.workflow_id == UUID(identifier))
            )
            is None
        )


@pytest.mark.parametrize("token", [None, "1", 'W/"1"', '"0"', '"01"', '"-1"', "*", '"1", "2"'])
def test_lifecycle_command_requires_one_exact_strong_token(
    client: TestClient, token: str | None
) -> None:
    identifier, _, _ = create(client)
    auth = headers(client, key=uuid4().hex)
    if token is not None:
        auth["If-Match"] = token
    response = client.post(f"/api/v1/workflows/{identifier}/archive", headers=auth)
    assert response.status_code == (428 if token is None else 422), response.text
    assert current(client, identifier)["lifecycle_version"] == 1


def test_stale_wrong_transition_and_changed_action_do_not_modify_lifecycle(
    client: TestClient,
) -> None:
    identifier, _, _ = create(client)
    token, key = current(client, identifier)["lifecycle_etag"], uuid4().hex
    assert transition(client, identifier, token, archived=False).status_code == 409
    archived = transition(client, identifier, token, key=key)
    assert archived.status_code == 200
    stale = transition(client, identifier, token)
    assert (
        stale.status_code == 409 and stale.json()["error"]["code"] == "WORKFLOW_LIFECYCLE_CONFLICT"
    )
    assert (
        transition(
            client, identifier, archived.headers["etag"], key=key, archived=False
        ).status_code
        == 409
    )
    assert transition(client, identifier, archived.headers["etag"]).status_code == 409
    assert current(client, identifier)["lifecycle_version"] == 2


@pytest.mark.parametrize("missing", ["Origin", "X-CSRF-Token", "Idempotency-Key"])
def test_lifecycle_rejects_missing_command_security_headers(
    client: TestClient, missing: str
) -> None:
    identifier, _, _ = create(client)
    auth = lifecycle_headers(client, current(client, identifier)["lifecycle_etag"])
    del auth[missing]
    response = client.post(f"/api/v1/workflows/{identifier}/archive", headers=auth)
    assert response.status_code == (422 if missing == "Idempotency-Key" else 403), response.text
    assert current(client, identifier)["lifecycle_version"] == 1


@pytest.mark.parametrize(
    "role,status", [("viewer", 403), ("operator", 403), ("builder", 200), ("admin", 200)]
)
def test_lifecycle_current_membership_and_role_are_rechecked(
    client: TestClient,
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    role: str,
    status: int,
) -> None:
    identifier, _, _ = create(client)
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as other:
        actor = sign_in(other)
        assert transition(other, identifier, '"1"').status_code == 404
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=UUID(workspace(client)),
                    user_id=UUID(str(actor["user_id"])),
                    role=role,
                )
            )
        response = transition(other, identifier, '"1"')
        assert response.status_code == status, response.text
        if status == 200:
            token, key = response.headers["etag"], uuid4().hex
            restore = transition(other, identifier, token, archived=False, key=key)
            assert restore.status_code == 200
            with admin_engine.begin() as connection:
                connection.execute(
                    update(Membership)
                    .where(
                        Membership.workspace_id == UUID(workspace(client)),
                        Membership.user_id == UUID(str(actor["user_id"])),
                    )
                    .values(role="viewer")
                )
            assert transition(other, identifier, token, archived=False, key=key).status_code == 403


def test_archived_api_is_readable_but_new_edits_publications_and_runs_are_blocked(
    client: TestClient, runtime_engine: Engine, admin_engine: Engine
) -> None:
    identifier, token, _ = create(client)
    published = client.post(
        f"/api/v1/workflows/{identifier}/publish", headers=headers(client, token, uuid4().hex)
    )
    assert published.status_code == 201, published.text
    user_id = UUID(str(client.get("/api/v1/auth/session").json()["user_id"]))
    actor = Actors(user_id, UUID(workspace(client)), uuid4(), uuid4(), UUID(identifier))
    source = artifact(runtime_engine, admin_engine, actor)
    run_body = {"revision": 1, "inputs": {"sales_file": str(source)}}
    run_auth = headers(client, key=uuid4().hex)
    accepted = client.post(f"/api/v1/workflows/{identifier}/runs", json=run_body, headers=run_auth)
    assert accepted.status_code == 202, accepted.text
    draft_token = client.get(f"/api/v1/workflows/{identifier}/draft").headers["etag"]
    archived = transition(client, identifier, current(client, identifier)["lifecycle_etag"])
    assert archived.status_code == 200
    edited = patch(
        client, identifier, draft_token, [{"op": "set_metadata", "name": "Must remain unchanged"}]
    )
    assert edited.status_code == 409 and edited.json()["error"]["code"] == "WORKFLOW_ARCHIVED"
    new_publication = client.post(
        f"/api/v1/workflows/{identifier}/publish", headers=headers(client, draft_token, uuid4().hex)
    )
    assert (
        new_publication.status_code == 409
        and new_publication.json()["error"]["code"] == "WORKFLOW_ARCHIVED"
    )
    retry = client.post(f"/api/v1/workflows/{identifier}/runs", json=run_body, headers=run_auth)
    assert retry.status_code == 202 and retry.json()["id"] == accepted.json()["id"]
    new_run = client.post(
        f"/api/v1/workflows/{identifier}/runs",
        json=run_body,
        headers=headers(client, key=uuid4().hex),
    )
    assert new_run.status_code == 409 and new_run.json()["error"]["code"] == "WORKFLOW_ARCHIVED"
    assert client.get(f"/api/v1/runs/{accepted.json()['id']}").status_code == 200
    assert client.get(f"/api/v1/workflows/{identifier}/revisions/1").status_code == 200
    assert client.get(f"/api/v1/workflows/{identifier}/export").status_code == 200
    assert current(client, identifier)["name"] == "Report"


def test_lifecycle_replays_require_active_user_and_active_workspace(
    client: TestClient, runtime_engine: Engine, admin_engine: Engine
) -> None:
    identifier, _, _ = create(client)
    auth = lifecycle_headers(client, '"1"', "archived-before-fence")
    assert client.post(f"/api/v1/workflows/{identifier}/archive", headers=auth).status_code == 200
    user = UUID(str(client.get("/api/v1/auth/session").json()["user_id"]))
    destination = UUID(workspace(client))
    operations = OperationsRepository(runtime_engine)
    plan = operations.plan(user, destination)
    operations.request(
        user, destination, plan.lifecycle_version, plan.plan_hash, uuid4().hex, "f" * 64
    )
    assert client.post(f"/api/v1/workflows/{identifier}/archive", headers=auth).status_code == 404
    with admin_engine.begin() as connection:
        connection.execute(update(User).where(User.id == user).values(active=False))
    assert client.post(f"/api/v1/workflows/{identifier}/archive", headers=auth).status_code == 401


@pytest.mark.parametrize("content", [b"{}", b"null", b" ", b'{"archived":false}'])
def test_lifecycle_transition_has_no_client_supplied_authority_body(
    client: TestClient, content: bytes
) -> None:
    identifier, _, _ = create(client)
    response = client.post(
        f"/api/v1/workflows/{identifier}/archive",
        content=content,
        headers=lifecycle_headers(client, '"1"'),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "WORKFLOW_COMMAND_INVALID"
    assert current(client, identifier)["lifecycle_version"] == 1


def test_lifecycle_and_draft_tokens_are_distinct_concurrency_domains(client: TestClient) -> None:
    identifier, draft_token, _ = create(client)
    wrong_lifecycle = transition(client, identifier, draft_token)
    assert wrong_lifecycle.status_code == 422
    assert wrong_lifecycle.json()["error"]["code"] == "WORKFLOW_LIFECYCLE_VERSION_INVALID"
    wrong_draft = patch(
        client, identifier, '"1"', [{"op": "set_metadata", "name": "Must not overwrite"}]
    )
    assert wrong_draft.status_code == 422
    assert wrong_draft.json()["error"]["code"] == "DRAFT_TOKEN_INVALID"
    assert current(client, identifier)["lifecycle_version"] == 1


def test_already_admitted_queued_and_running_work_finishes_after_archive(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    runs, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
    first = accept(runs, actors, key="already-queued")
    workflow = WorkflowRepository(runtime_engine)
    archive_repository(workflow, actors)
    assert accept(runs, actors, key="already-queued").id == first.id
    from conceptflowai.workflows.lifecycle import WorkflowArchivedError

    with pytest.raises(WorkflowArchivedError):
        accept(runs, actors, key="new-while-archived")
    for ordinal in range(4):
        claim = jobs.claim("archived-queued-run")
        assert claim is not None and claim.run.id == first.id and claim.step.ordinal == ordinal
        assert complete(jobs, claim, final=ordinal == 3)
    finished = runs.get(actors.owner, first.id)
    assert finished.state == "SUCCEEDED" and finished.outputs == {"report": "fixture-result"}
    # A running attempt also retains its heartbeat and completion authority.
    restored = workflow.transition_lifecycle(
        actors.owner, actors.workflow, 2, False, uuid4().hex, "b" * 64
    )
    assert restored.lifecycle_state == "ACTIVE"
    second = accept(runs, actors, key="already-running")
    claim = jobs.claim("archived-running-run")
    assert claim is not None and claim.run.id == second.id
    assert jobs.mark_started(claim.step.id, claim.lease_token, "f" * 64)
    archive_repository(workflow, actors)
    assert jobs.heartbeat(claim.step.id, claim.lease_token)
    assert jobs.finish(claim.step.id, claim.lease_token, {"value": 0})
    for ordinal in range(1, 4):
        following = jobs.claim("archived-running-run")
        assert following is not None and following.run.id == second.id
        assert complete(jobs, following, final=ordinal == 3)
    assert runs.get(actors.owner, second.id).state == "SUCCEEDED"
    with transaction(admin_engine) as session:
        assert (
            session.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            == 0
        )


def test_pending_planning_apply_is_blocked_but_prior_applied_receipt_is_replayable(
    runtime_engine: Engine, planning_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.workflows.lifecycle import WorkflowArchivedError

    workflows, planning, jobs = (
        WorkflowRepository(runtime_engine),
        PlanningRepository(runtime_engine),
        PlanningJobs(planning_engine),
    )
    draft = workflows.get(actors.owner, actors.workflow)[1]
    target = submission(
        target_workflow_id=actors.workflow, expected_draft_edit_token=draft.draft_edit_token
    )
    pending = ready(
        planning,
        jobs,
        PlanningActors(actors.owner, actors.workspace, actors.outsider, actors.other_workspace),
        proposed=target,
    )
    assert pending.result_hash is not None
    archive_repository(workflows, actors)
    with transaction(admin_engine) as session:
        before_windows = [
            (row.day, row.reserved_tokens, row.charged_tokens)
            for row in session.scalars(
                select(PlanningBudgetWindow).where(
                    PlanningBudgetWindow.workspace_id == actors.workspace
                )
            )
        ]
        before_jobs = session.scalar(
            select(text("count(*)"))
            .select_from(PlanningJob)
            .where(PlanningJob.workspace_id == actors.workspace)
        )
    with pytest.raises(WorkflowArchivedError):
        planning.accept(actors.owner, actors.workspace, uuid4().hex, "c" * 64, target, LIMITS)
    with pytest.raises(WorkflowArchivedError):
        planning.apply_proposal(
            actors.owner,
            pending.id,
            pending.state_version,
            pending.result_hash,
            lambda identity, document, result: {**(document or {}), "name": "Not allowed"},
        )
    assert workflows.get(actors.owner, actors.workflow)[1] == draft
    with transaction(admin_engine) as session:
        assert [
            (row.day, row.reserved_tokens, row.charged_tokens)
            for row in session.scalars(
                select(PlanningBudgetWindow).where(
                    PlanningBudgetWindow.workspace_id == actors.workspace
                )
            )
        ] == before_windows
        assert (
            session.scalar(
                select(text("count(*)"))
                .select_from(PlanningJob)
                .where(PlanningJob.workspace_id == actors.workspace)
            )
            == before_jobs
        )
    workflows.transition_lifecycle(actors.owner, actors.workflow, 2, False, uuid4().hex, "d" * 64)
    applied = planning.apply_proposal(
        actors.owner,
        pending.id,
        pending.state_version,
        pending.result_hash,
        lambda identity, document, result: {**(document or {}), "name": "Allowed after restore"},
    )
    archive_repository(workflows, actors)
    replay = planning.apply_proposal(
        actors.owner,
        pending.id,
        pending.state_version,
        pending.result_hash,
        lambda identity, document, result: pytest.fail(
            "Applied replay must not reapply document changes"
        ),
    )
    assert replay.applied_workflow_id == applied.applied_workflow_id
    assert replay.applied_draft_edit_token == applied.applied_draft_edit_token


@pytest.mark.parametrize("operation", ["edit", "publish", "admit"])
@pytest.mark.parametrize("archive_first", [True, False], ids=["archive-first", "work-first"])
def test_archive_serializes_workflow_edit_publication_and_manual_admission(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    operation: str,
    archive_first: bool,
) -> None:
    from threading import get_ident

    from sqlalchemy import event

    from conceptflowai.workflows.lifecycle import WorkflowArchivedError

    workflows = WorkflowRepository(runtime_engine)
    draft = workflows.get(actors.owner, actors.workflow)[1]
    held, release, entered, done = Event(), Event(), Event(), Event()
    blocked_thread: dict[str, int] = {}

    def after_execute(
        connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        matches = (
            "workflow_set_lifecycle(" in statement
            if archive_first
            else "pg_advisory_xact_lock" in statement
        )
        if matches and get_ident() == blocked_thread.get("id") and not held.is_set():
            held.set()
            assert release.wait(10)

    def work() -> Any:
        if operation == "edit":
            return workflows.update_draft(
                actors.owner,
                actors.workflow,
                draft.draft_edit_token,
                lambda document: {**document, "name": "Race edit committed"},
            )
        if operation == "publish":
            return workflows.publish(
                actors.owner,
                actors.workflow,
                draft.draft_edit_token,
                prepare,
                uuid4().hex,
                "b" * 64,
            )
        return accept(RunRepository(runtime_engine), actors, key="race-admission")

    def archive() -> Any:
        return archive_repository(workflows, actors)

    first, second = (archive, work) if archive_first else (work, archive)

    def hold_first() -> Any:
        blocked_thread["id"] = get_ident()
        return first()

    def competing() -> Any:
        entered.set()
        try:
            return second()
        finally:
            done.set()

    event.listen(runtime_engine, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(hold_first)
            assert held.wait(10)
            other_future = pool.submit(competing)
            assert entered.wait(10)
            try:
                assert not done.wait(0.1)
            finally:
                release.set()
            first_future.result(timeout=15)
            if archive_first:
                with pytest.raises(WorkflowArchivedError):
                    other_future.result(timeout=15)
            else:
                other_future.result(timeout=15)
    finally:
        release.set()
        event.remove(runtime_engine, "after_cursor_execute", after_execute)
    metadata, saved = workflows.get(actors.owner, actors.workflow)
    assert metadata.lifecycle_state == "ARCHIVED" and metadata.lifecycle_version == 2
    if operation == "edit":
        assert saved.definition["name"] == (
            draft.definition["name"] if archive_first else "Race edit committed"
        )
    with transaction(admin_engine) as session:
        count = session.scalar(
            select(text("count(*)")).select_from(Run).where(Run.workflow_id == actors.workflow)
        )
        assert count == (1 if operation == "admit" and not archive_first else 0)
        revisions = session.scalar(
            select(text("count(*)"))
            .select_from(WorkflowRevision)
            .where(WorkflowRevision.workflow_id == actors.workflow)
        )
        assert revisions == (2 if operation == "publish" and not archive_first else 1)
        if archive_first:
            assert (
                session.scalar(
                    select(RuntimeOutbox.id).where(RuntimeOutbox.workspace_id == actors.workspace)
                )
                is None
            )


@pytest.mark.parametrize("target", ["metadata", "draft", "revision", "new-run", "lifecycle-direct"])
def test_archived_workflow_cannot_be_changed_through_application_sql(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors, target: str
) -> None:
    runs = RunRepository(runtime_engine)
    original_run = accept(runs, actors)
    workflows = WorkflowRepository(runtime_engine)
    metadata, draft = workflows.get(actors.owner, actors.workflow)
    with transaction(admin_engine) as session:
        original_revision = session.scalar(
            select(WorkflowRevision).where(WorkflowRevision.workflow_id == actors.workflow)
        )
        run_row = session.get(Run, original_run.id)
        assert original_revision is not None and run_row is not None
        revision_values = {
            column.name: copy.deepcopy(getattr(original_revision, column.name))
            for column in WorkflowRevision.__table__.columns
        }
        run_values = {
            column.name: copy.deepcopy(getattr(run_row, column.name))
            for column in Run.__table__.columns
            if column.computed is None
        }
    archive_repository(workflows, actors)
    with (
        pytest.raises(DBAPIError) as error,
        transaction(runtime_engine, actors.owner, actors.workspace) as session,
    ):
        if target == "metadata":
            session.execute(
                update(Workflow)
                .where(Workflow.id == actors.workflow)
                .values(name="SQL must not edit")
            )
        elif target == "draft":
            changed = copy.deepcopy(draft.definition)
            changed["name"] = "SQL must not edit"
            session.execute(
                update(WorkflowDraft)
                .where(WorkflowDraft.workflow_id == actors.workflow)
                .values(definition=changed, draft_edit_token=str(uuid4()))
            )
        elif target == "revision":
            revision_values.update(id=uuid4(), revision=2, idempotency_key=uuid4().hex)
            revision_values["definition"]["revision"] = 2
            session.execute(insert(WorkflowRevision).values(**revision_values))
        elif target == "new-run":
            run_values.update(id=uuid4(), idempotency_key=uuid4().hex)
            session.execute(insert(Run).values(**run_values))
        else:
            session.execute(
                update(Workflow)
                .where(Workflow.id == actors.workflow)
                .values(lifecycle_state="ACTIVE", lifecycle_version=3, archived_at=None)
            )
    if target != "lifecycle-direct":
        assert "WORKFLOW_ARCHIVED" in str(error.value.orig)
    saved, actual_draft = workflows.get(actors.owner, actors.workflow)
    assert saved.lifecycle_state == "ARCHIVED" and saved.name == metadata.name
    assert actual_draft == draft
    assert len(workflows.list_revisions(actors.owner, actors.workflow)) == 1
    assert len(runs.list_own(actors.owner, actors.workflow)) == 1


def test_archive_and_restore_are_concurrent_idempotent_and_commands_are_actor_private(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    workflows = WorkflowRepository(runtime_engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: workflows.transition_lifecycle(
                    actors.owner, actors.workflow, 1, True, "same-archive", "a" * 64
                ),
                range(2),
            )
        )
    assert results[0] == results[1] and results[0].lifecycle_version == 2
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="admin")
        )
    for actor in (actors.owner, actors.outsider):
        with (
            pytest.raises(DBAPIError),
            transaction(runtime_engine, actor, actors.workspace) as session,
        ):
            session.execute(text("SELECT count(*) FROM workflow_lifecycle_commands"))
    with transaction(admin_engine) as session:
        assert (
            session.scalar(
                text(
                    "SELECT count(*) FROM workflow_lifecycle_commands WHERE workflow_id=:workflow"
                ),
                {"workflow": actors.workflow},
            )
            == 1
        )
    restore = workflows.transition_lifecycle(
        actors.owner, actors.workflow, 2, False, "restore", "b" * 64
    )
    assert restore.lifecycle_version == 3
    assert (
        workflows.transition_lifecycle(
            actors.owner, actors.workflow, 1, True, "same-archive", "a" * 64
        )
        == results[0]
    )
    assert workflows.get(actors.owner, actors.workflow)[0].lifecycle_state == "ACTIVE"
    for statement in (
        "UPDATE workflow_lifecycle_commands SET request_hash=repeat('f',64)",
        "DELETE FROM workflow_lifecycle_commands",
        "INSERT INTO workflow_lifecycle_commands DEFAULT VALUES",
    ):
        with (
            pytest.raises(DBAPIError),
            transaction(runtime_engine, actors.owner, actors.workspace) as session,
        ):
            session.execute(text(statement))


def draft_binding(repository: SchedulingRepository, actors: Actors) -> Any:
    collection = repository.create_collection(
        actors.owner,
        actors.workspace,
        CollectionSpec("Draft archive fixture", required_columns=tuple(COLUMNS)),
        uuid4().hex,
        "c" * 64,
    )
    execution_hash = (
        WorkflowRepository(repository.engine)
        .get_revision(actors.owner, actors.workflow, 1)
        .execution_hash
    )
    return repository.create_binding(
        actors.owner,
        actors.workspace,
        BindingSpec(
            actors.workflow,
            1,
            execution_hash,
            collection.id,
            1,
            {
                "kind": "interval",
                "timezone": "UTC",
                "interval_minutes": 5,
                "anchor": "2026-01-01T00:00:00+00:00",
            },
        ),
        uuid4().hex,
        "d" * 64,
    )


def binding_snapshot(engine: Engine, workspace_id: UUID) -> dict[UUID, dict[str, Any]]:
    with transaction(engine) as session:
        return {
            row.id: {
                column.name: copy.deepcopy(getattr(row, column.name))
                for column in ScheduleBinding.__table__.columns
            }
            for row in session.scalars(
                select(ScheduleBinding).where(ScheduleBinding.workspace_id == workspace_id)
            )
        }


def test_archive_pauses_every_binding_owner_and_state_without_touching_other_workflows(
    runtime_engine: Engine, admin_engine: Engine, scheduler_engine: Engine, actors: Actors
) -> None:
    from conceptflowai.workflows.lifecycle import WorkflowArchivedError

    workflows = WorkflowRepository(runtime_engine)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="builder")
        )
    repository, active, _ = setup(runtime_engine, admin_engine, actors, attach=False)
    draft = draft_binding(repository, actors)
    _, pausing, _ = setup(runtime_engine, admin_engine, actors, attach=False)
    paused = repository.pause_binding(actors.owner, pausing.id, pausing.state_version)
    other_actor = replace(actors, owner=actors.outsider)
    _, attention, _ = setup(runtime_engine, admin_engine, other_actor, attach=False)
    broken = kernel()
    broken.verify_snapshot.side_effect = KernelError("NODE_IMPLEMENTATION_CHANGED")  # type: ignore[attr-defined]
    occurrence = SchedulerJobs(scheduler_engine).advance(attention.id, broken, RunAdmissionLimits())
    assert occurrence is not None and occurrence.error_code == "NODE_IMPLEMENTATION_CHANGED"
    assert repository.get_binding(actors.outsider, attention.id).state == "NEEDS_ATTENTION"
    untouched, untouched_draft = workflows.create(
        actors.owner, actors.workspace, "Other workflow", "", definition, uuid4().hex, "f" * 64
    )
    workflows.publish(
        actors.owner, untouched.id, untouched_draft.draft_edit_token, prepare, uuid4().hex, "e" * 64
    )
    _, unrelated, _ = setup(
        runtime_engine, admin_engine, replace(actors, workflow=untouched.id), attach=False
    )
    before = binding_snapshot(admin_engine, actors.workspace)
    archived = archive_repository(workflows, actors)
    after = binding_snapshot(admin_engine, actors.workspace)
    target = {active.id, draft.id, paused.id, attention.id}
    assert {before[identifier]["state"] for identifier in target} == {
        "ACTIVE",
        "DRAFT",
        "PAUSED",
        "NEEDS_ATTENTION",
    }
    for identifier in target:
        row = after[identifier]
        assert (
            row["state"] == "PAUSED"
            and row["state_version"] == before[identifier]["state_version"] + 1
        )
        assert row["authorized_at"] is None and row["next_due_at"] is None
        assert row["error_code"] == "WORKFLOW_ARCHIVED"
        mutable = {
            "state",
            "state_version",
            "authorized_at",
            "next_due_at",
            "error_code",
            "updated_at",
        }
        assert {name: value for name, value in row.items() if name not in mutable} == {
            name: value for name, value in before[identifier].items() if name not in mutable
        }
    assert after[unrelated.id] == before[unrelated.id]
    assert advance(scheduler_engine, active) is None
    with pytest.raises(WorkflowArchivedError):
        repository.activate_binding(
            actors.owner, active.id, after[active.id]["state_version"], active.scope_hash
        )
    with pytest.raises(WorkflowArchivedError):
        draft_binding(repository, actors)
    restored = workflows.transition_lifecycle(
        actors.owner, actors.workflow, archived.lifecycle_version, False, uuid4().hex, "b" * 64
    )
    assert restored.lifecycle_state == "ACTIVE"
    unchanged = binding_snapshot(admin_engine, actors.workspace)
    assert {identifier: unchanged[identifier] for identifier in target} == {
        identifier: after[identifier] for identifier in target
    }
    with pytest.raises(SchedulingConflictError):
        repository.activate_binding(
            actors.owner, active.id, active.state_version, active.scope_hash
        )
    enabled = repository.activate_binding(
        actors.owner, active.id, after[active.id]["state_version"], active.scope_hash
    )
    assert enabled.state == "ACTIVE" and enabled.next_due_at is not None
    assert enabled.state_version == after[active.id]["state_version"] + 1


def test_legitimate_scheduler_admission_before_archive_survives_and_can_be_canceled(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    admitted = advance(scheduler_engine, binding)
    assert admitted is not None and admitted.state == "ACCEPTED" and admitted.run_id is not None
    workflows, runs = WorkflowRepository(runtime_engine), RunRepository(runtime_engine)
    archive_repository(workflows, actors)
    record = runs.get(actors.owner, admitted.run_id)
    assert record.state == "QUEUED"
    changed = runs.cancel(actors.owner, record.id, record.state_version)
    assert changed.state == "CANCELLED"
    assert RuntimeJobs(runtime_worker_engine).claim("archive-cancel") is None
    assert runs.get(actors.owner, record.id).state == "CANCELLED"
    assert advance(scheduler_engine, binding) is None
    assert repository.get_binding(actors.owner, binding.id).state == "PAUSED"


def test_scheduled_run_consumes_original_input_and_completes_after_archive(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    actors: Actors,
) -> None:
    repository, binding, item = setup(runtime_engine, admin_engine, actors)
    assert item is not None
    occurrence = advance(scheduler_engine, binding)
    assert occurrence is not None and occurrence.run_id is not None
    archive_repository(WorkflowRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("archived-scheduled-source")
    assert claim is not None and claim.run.id == occurrence.run_id
    assert claim.run.inputs == {"sales_file": str(item.artifact_id)}
    generated = GeneratedArtifacts(runtime_worker_engine)
    table = stage(generated, claim.step.id, claim.lease_token)
    generated.bind_version(table.id, claim.step.id, claim.lease_token, "archived-table-version")
    assert jobs.mark_started(claim.step.id, claim.lease_token, "f" * 64)
    assert jobs.finish(
        claim.step.id,
        claim.lease_token,
        {"table_artifact": str(table.id)},
        generated_artifact_ids=[table.id],
    )
    consumed = repository.list_items(actors.owner, binding.collection_id)[0]
    assert consumed.state == "CONSUMED" and consumed.consumed_at is not None
    with transaction(admin_engine) as session:
        receipt = session.scalar(
            select(RunInputAssignment.consumption_receipt).where(
                RunInputAssignment.run_id == occurrence.run_id
            )
        )
        assert receipt is not None
        assert receipt["table_artifact_id"] == str(table.id)
        assert receipt["source"]["sha256"] == item.artifact_sha256
    for ordinal in range(1, 4):
        downstream = jobs.claim("archived-scheduled-downstream")
        assert downstream is not None and downstream.run.id == occurrence.run_id
        assert complete(jobs, downstream, final=ordinal == 3)
    result = RunRepository(runtime_engine).get(actors.owner, occurrence.run_id)
    assert result.state == "SUCCEEDED" and result.inputs == claim.run.inputs
    assert repository.get_binding(actors.owner, binding.id).state == "PAUSED"
    assert advance(scheduler_engine, binding) is None


def test_archived_schedule_direct_sql_cannot_restore_authority_or_cursor(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    _, binding, _ = setup(runtime_engine, admin_engine, actors, attach=False)
    archive_repository(WorkflowRepository(runtime_engine), actors)
    before = binding_snapshot(admin_engine, actors.workspace)[binding.id]
    for values in (
        {
            "state": "ACTIVE",
            "state_version": before["state_version"] + 1,
            "authorized_at": text("clock_timestamp()"),
            "next_due_at": text("clock_timestamp()+interval '5 minutes'"),
        },
        {"next_due_at": text("clock_timestamp()+interval '5 minutes'")},
        {"scope_hash": "9" * 64},
    ):
        with (
            pytest.raises(DBAPIError),
            transaction(runtime_engine, actors.owner, actors.workspace) as session,
        ):
            session.execute(
                update(ScheduleBinding).where(ScheduleBinding.id == binding.id).values(**values)
            )
    assert binding_snapshot(admin_engine, actors.workspace)[binding.id] == before


def test_command_replay_verifies_action_and_version_independently_of_claimed_hash(
    runtime_engine: Engine, actors: Actors
) -> None:
    workflows = WorkflowRepository(runtime_engine)
    archived = workflows.transition_lifecycle(
        actors.owner, actors.workflow, 1, True, "sql-replay", "a" * 64
    )
    workflows.transition_lifecycle(
        actors.owner, actors.workflow, 2, False, "restore-after-sql-replay", "b" * 64
    )
    for version, action in ((3, True), (1, False), (2, False)):
        with transaction(runtime_engine, actors.owner, actors.workspace) as session:
            result = session.scalar(
                text("SELECT workflow_set_lifecycle(:workflow,:version,:archive,:key,:hash)"),
                {
                    "workflow": actors.workflow,
                    "version": version,
                    "archive": action,
                    "key": "sql-replay",
                    "hash": "a" * 64,
                },
            )
            assert result == {"status": "idempotency_conflict"}
        saved = workflows.get(actors.owner, actors.workflow)[0]
        assert saved.lifecycle_state == "ACTIVE" and saved.lifecycle_version == 3
    assert (
        workflows.transition_lifecycle(
            actors.owner, actors.workflow, 1, True, "sql-replay", "a" * 64
        )
        == archived
    )


def test_archiving_preserves_existing_run_delivery_review_dispatch_and_revocation(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    from datetime import UTC, datetime, timedelta

    from conceptflowai.delivery.repository import DeliveryJobs, DeliveryRepository
    from conceptflowai.workflows.lifecycle import WorkflowArchivedError
    from tests.integration.test_delivery_repository import ACCEPTED, SENDER, approve, report
    from tests.integration.test_delivery_repository import prepare as prepare_delivery

    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    repository = DeliveryRepository(runtime_engine)
    standing = repository.create_standing(
        actors.owner,
        actors.workspace,
        actors.workflow,
        1,
        SENDER,
        "existing-standing",
        "e" * 64,
        daily_limit=3,
        max_uses=2,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        expected_execution_hash=source.execution_hash,
    )
    effect = prepare_delivery(repository, actors, source)
    archive_repository(WorkflowRepository(runtime_engine), actors)
    with pytest.raises(WorkflowArchivedError):
        repository.create_standing(
            actors.owner,
            actors.workspace,
            actors.workflow,
            1,
            SENDER,
            "new-standing-after-archive",
            "f" * 64,
            daily_limit=3,
            expires_at=datetime.now(UTC) + timedelta(days=7),
            expected_execution_hash=source.execution_hash,
        )
    approved = approve(repository, actors, effect)
    assert approved.state == "READY"
    jobs = DeliveryJobs(delivery_engine)
    claim = jobs.claim(SENDER.identity_hash, "archived-run-delivery")
    assert claim is not None and claim.effect.id == effect.id
    assert jobs.mark_dispatch_started(effect.id, claim.lease_token)
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
    assert repository.get(actors.owner, effect.id).state == "ACCEPTED"
    revoked = repository.revoke_standing(actors.owner, standing.id, standing.state_version)
    assert revoked.revoked_at is not None
    assert repository.get(actors.owner, effect.id).state == "ACCEPTED"


@pytest.mark.parametrize(
    "operation",
    [
        "schedule-create",
        "schedule-activate",
        "schedule-advance",
        "planning-accept",
        "planning-apply",
    ],
)
@pytest.mark.parametrize("archive_first", [True, False], ids=["archive-first", "work-first"])
def test_archive_serializes_scheduler_authority_and_targeted_planning(
    runtime_engine: Engine,
    admin_engine: Engine,
    scheduler_engine: Engine,
    planning_engine: Engine,
    actors: Actors,
    operation: str,
    archive_first: bool,
) -> None:
    from threading import get_ident

    from sqlalchemy import event

    from conceptflowai.workflows.lifecycle import WorkflowArchivedError

    workflows = WorkflowRepository(runtime_engine)
    draft = workflows.get(actors.owner, actors.workflow)[1]
    schedules = SchedulingRepository(runtime_engine)
    binding = (
        setup(runtime_engine, admin_engine, actors)[1]
        if operation == "schedule-advance"
        else draft_binding(schedules, actors)
        if operation.startswith("schedule-")
        else None
    )
    planning = PlanningRepository(runtime_engine)
    target = submission(
        target_workflow_id=actors.workflow, expected_draft_edit_token=draft.draft_edit_token
    )
    pending = (
        ready(
            planning,
            PlanningJobs(planning_engine),
            PlanningActors(actors.owner, actors.workspace, actors.outsider, actors.other_workspace),
            proposed=target,
        )
        if operation == "planning-apply"
        else None
    )
    held, release, entered, done = Event(), Event(), Event(), Event()
    first_thread: dict[str, int] = {}

    def after_execute(
        connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        matches = (
            "workflow_set_lifecycle(" in statement
            if archive_first
            else "pg_advisory_xact_lock" in statement
        )
        if matches and get_ident() == first_thread.get("id") and not held.is_set():
            held.set()
            assert release.wait(10)

    def work() -> Any:
        if operation == "schedule-create":
            assert binding is not None
            return schedules.create_binding(
                actors.owner,
                actors.workspace,
                BindingSpec(
                    actors.workflow,
                    1,
                    binding.execution_hash,
                    binding.collection_id,
                    1,
                    binding.recurrence,
                ),
                "racing-new-binding",
                "e" * 64,
            )
        if operation == "schedule-activate":
            assert binding is not None
            return schedules.activate_binding(
                actors.owner, binding.id, binding.state_version, binding.scope_hash
            )
        if operation == "schedule-advance":
            assert binding is not None
            return advance(scheduler_engine, binding)
        if operation == "planning-accept":
            return planning.accept(
                actors.owner, actors.workspace, "racing-new-plan", "e" * 64, target, LIMITS
            )
        assert pending is not None and pending.result_hash is not None
        return planning.apply_proposal(
            actors.owner,
            pending.id,
            pending.state_version,
            pending.result_hash,
            lambda identity, document, result: {**(document or {}), "name": "Racing proposal"},
        )

    def archive() -> Any:
        return archive_repository(workflows, actors)

    first, second = (archive, work) if archive_first else (work, archive)

    def hold_first() -> Any:
        first_thread["id"] = get_ident()
        return first()

    def competing() -> Any:
        entered.set()
        try:
            return second()
        finally:
            done.set()

    engines = (runtime_engine, scheduler_engine)
    for engine in engines:
        event.listen(engine, "after_cursor_execute", after_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(hold_first)
            assert held.wait(10)
            second_future = pool.submit(competing)
            assert entered.wait(10)
            try:
                assert not done.wait(0.1)
            finally:
                release.set()
            first_result = first_future.result(timeout=15)
            if archive_first and operation != "schedule-advance":
                expected = (
                    SchedulingConflictError
                    if operation == "schedule-activate"
                    else WorkflowArchivedError
                )
                with pytest.raises(expected):
                    second_future.result(timeout=15)
                work_result = None
            else:
                second_result = second_future.result(timeout=15)
                work_result = second_result if archive_first else first_result
    finally:
        release.set()
        for engine in engines:
            event.remove(engine, "after_cursor_execute", after_execute)
    assert workflows.get(actors.owner, actors.workflow)[0].lifecycle_state == "ARCHIVED"
    if binding is not None:
        rows = schedules.list_bindings(actors.owner, actors.workspace)
        assert len(rows) == (2 if operation == "schedule-create" and not archive_first else 1)
        assert all(row.state == "PAUSED" and row.authorized_at is None for row in rows)
    if operation == "schedule-advance":
        assert (work_result is None) == archive_first
        if not archive_first:
            assert work_result is not None
            assert work_result.state == "ACCEPTED" and work_result.run_id is not None
    if operation == "planning-accept":
        records = planning.list_jobs(actors.owner, actors.workspace)
        assert len(records) == (0 if archive_first else 1)
    if operation == "planning-apply":
        saved = workflows.get(actors.owner, actors.workflow)[1]
        assert saved.definition["name"] == (
            draft.definition["name"] if archive_first else "Racing proposal"
        )


def test_owner_and_operator_plans_count_commands_and_purge_only_target_ledger(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    import os
    import re
    from datetime import timedelta

    from sqlalchemy.engine import make_url

    from conceptflowai.db import create_database_engine
    from conceptflowai.operations.purge import PurgeRepository
    from tests.integration.test_workspace_purge import _claim, _fenced, _time

    if (
        not os.environ.get("OPERATIONS_DATABASE_URL")
        or re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None
    ):
        pytest.skip("Use the isolated harness; no metadata purge against a development database.")
    workflows = WorkflowRepository(runtime_engine)
    archive_repository(workflows, actors)
    workflows.transition_lifecycle(
        actors.owner, actors.workflow, 2, False, "restored-before-purge", "b" * 64
    )
    other, _ = workflows.create(
        actors.outsider,
        actors.other_workspace,
        "Retained other workflow",
        "",
        definition,
        uuid4().hex,
        "c" * 64,
    )
    workflows.transition_lifecycle(actors.outsider, other.id, 1, True, "other-archive", "d" * 64)
    owner = OperationsRepository(runtime_engine)
    assert (
        owner.plan(actors.owner, actors.workspace).record_counts["workflow_lifecycle_commands"] == 2
    )
    assert (
        owner.plan(actors.outsider, actors.other_workspace).record_counts[
            "workflow_lifecycle_commands"
        ]
        == 1
    )
    engine = create_database_engine(
        make_url(os.environ["OPERATIONS_DATABASE_URL"])
        .set(database=runtime_engine.url.database)
        .render_as_string(hide_password=False)
    )
    try:
        repository = PurgeRepository(engine)
        plan, receipt = _fenced(runtime_engine, repository, actors)
        assert plan.record_counts["workflow_lifecycle_commands"] == 2
        _time(admin_engine, plan.not_before + timedelta(seconds=1))
        plan = repository.plan(plan.id, plan.generation)
        assert not plan.blockers
        claimed = _claim(repository, plan, receipt)
        assert claimed.lease_token is not None
        repository.objects_verified_empty(claimed.id, claimed.lease_token)
        assert repository.delete_content(claimed.id, claimed.lease_token).phase == "VERIFY"
        assert repository.complete(claimed.id, claimed.lease_token).state == "COMPLETED"
        assert all(
            value == 0 for value in repository.plan(plan.id, plan.generation).record_counts.values()
        )
    finally:
        engine.dispose()
    with transaction(admin_engine) as session:
        counts: dict[UUID, int] = dict(
            session.execute(
                text(
                    "SELECT workspace_id,count(*) FROM workflow_lifecycle_commands "
                    "GROUP BY workspace_id"
                )
            ).all()
        )
        assert actors.workspace not in counts and counts[actors.other_workspace] == 1
    assert workflows.get(actors.outsider, other.id)[0].lifecycle_state == "ARCHIVED"
    status = owner.status(actors.owner, actors.workspace)
    assert status is not None and status.state == "COMPLETED"


@pytest.mark.parametrize("replay", [False, True], ids=["new-draft", "create-key-replay"])
@pytest.mark.parametrize("archive_first", [True, False], ids=["archive-first", "create-first"])
def test_workflow_creation_and_exact_creation_retry_serialize_with_other_workflow_archive(
    runtime_engine: Engine, actors: Actors, replay: bool, archive_first: bool
) -> None:
    from threading import get_ident

    from sqlalchemy import event

    workflows = WorkflowRepository(runtime_engine)
    key = "creation-during-unrelated-archive"
    factory_calls: list[UUID] = []

    def document(identity: UUID) -> dict[str, Any]:
        factory_calls.append(identity)
        return definition(identity)

    def create_draft() -> Any:
        return workflows.create(
            actors.owner, actors.workspace, "Parallel draft", "Preserved", document, key, "e" * 64
        )

    original = create_draft() if replay else None
    held, release, entered, done = Event(), Event(), Event(), Event()
    first_thread: dict[str, int] = {}
    second_thread: dict[str, int] = {}

    def after_execute(
        connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        matches = (
            "workflow_set_lifecycle(" in statement
            if archive_first
            else "pg_advisory_xact_lock" in statement
        )
        if matches and get_ident() == first_thread.get("id") and not held.is_set():
            held.set()
            assert release.wait(10)

    def before_execute(
        connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        matches = (
            "pg_advisory_xact_lock_shared" in statement
            if archive_first
            else "workflow_set_lifecycle(" in statement
        )
        if matches and get_ident() == second_thread.get("id"):
            entered.set()

    def archive() -> Any:
        return archive_repository(workflows, actors)

    first, second = (archive, create_draft) if archive_first else (create_draft, archive)

    def hold_first() -> Any:
        first_thread["id"] = get_ident()
        return first()

    def competing() -> Any:
        second_thread["id"] = get_ident()
        try:
            return second()
        finally:
            done.set()

    event.listen(runtime_engine, "after_cursor_execute", after_execute)
    event.listen(runtime_engine, "before_cursor_execute", before_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(hold_first)
            assert held.wait(10)
            second_future = pool.submit(competing)
            assert entered.wait(10)
            try:
                assert not done.wait(0.1)
            finally:
                release.set()
            first_result = first_future.result(timeout=15)
            second_result = second_future.result(timeout=15)
            created = second_result if archive_first else first_result
    finally:
        release.set()
        event.remove(runtime_engine, "after_cursor_execute", after_execute)
        event.remove(runtime_engine, "before_cursor_execute", before_execute)
    metadata, draft = created
    assert len(factory_calls) == 1 and factory_calls[0] == metadata.id
    assert metadata.lifecycle_state == "ACTIVE" and metadata.lifecycle_version == 1
    assert metadata.name == "Parallel draft" and metadata.description == "Preserved"
    assert metadata.published_revision is None and draft.definition == definition(metadata.id)
    assert workflows.get(actors.owner, metadata.id) == created
    assert workflows.get(actors.owner, actors.workflow)[0].lifecycle_state == "ARCHIVED"
    assert len(workflows.list_workflows(actors.owner, actors.workspace, state="all")) == 2
    if original is not None:
        assert created == original
