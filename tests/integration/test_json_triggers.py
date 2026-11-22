"""Disposable PostgreSQL JSON trigger authority; no live services or code execution."""

import copy
import hashlib
import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import create_database_engine, transaction
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.models import (
    Run,
    RunEvent,
    RunStep,
    RuntimeOutbox,
    RuntimeWorkspaceCapacity,
)
from conceptflowai.runtime.repository import RuntimeCapacityError, admit_prepared_run
from conceptflowai.runtime.service import RunAdmissionLimits, prepare_run
from conceptflowai.tenancy.models import AuthSession, Membership, User, Workspace
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.triggers import repository as trigger_repository
from conceptflowai.triggers.models import JsonTrigger, JsonTriggerCommand
from conceptflowai.triggers.repository import (
    CreatedTrigger,
    JsonTriggerError,
    JsonTriggerRecord,
    JsonTriggerRepository,
    TriggerSpec,
)
from conceptflowai.workflows.documents import publication_snapshot
from conceptflowai.workflows.models import Workflow, WorkflowRevision
from conceptflowai.workflows.repository import RevisionRecord, WorkflowRepository
from tests.integration.conftest import PrivateDatabaseURL
from tests.unit.test_python_function_workflow import IMAGE, definition

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None
        or not all(
            os.environ.get(name)
            for name in ("MIGRATION_DATABASE_URL", "DATABASE_URL", "SCHEDULER_DATABASE_URL")
        ),
        reason="JSON trigger SQL acceptance runs only in the disposable isolated harness",
    ),
]


@dataclass(frozen=True)
class TriggerActors:
    owner: UUID
    workspace: UUID
    outsider: UUID
    other_workspace: UUID
    workflow: UUID
    published: RevisionRecord = field(repr=False)


@pytest.fixture
def kernel() -> ExecutionKernel:
    # This is only a pinned identity for publication/admission; no executor runs.
    return installed_kernel(python_image_digest=IMAGE, include_reports=False)


def publish_function(
    engine: Engine, kernel: ExecutionKernel, user_id: UUID, workspace_id: UUID
) -> tuple[UUID, RevisionRecord]:
    workflows = WorkflowRepository(engine)

    def document(identity: UUID) -> dict[str, Any]:
        value = definition()
        value["workflow_id"] = "wf_" + identity.hex
        return value

    workflow, draft = workflows.create(
        user_id, workspace_id, "JSON trigger fixture", "", document, uuid4().hex, "a" * 64
    )

    def prepare(
        value: dict[str, Any], number: int
    ) -> tuple[dict[str, Any], str, str, list[dict[str, Any]]]:
        snapshot = publication_snapshot(value, number, kernel.installed_implementations())
        return (
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )

    published = workflows.publish(
        user_id, workflow.id, draft.draft_edit_token, prepare, uuid4().hex, "b" * 64
    )
    return workflow.id, published


@pytest.fixture
def actors(
    runtime_engine: Engine, admin_engine: Engine, kernel: ExecutionKernel
) -> Iterator[TriggerActors]:
    auth, tenancy = AuthStore(runtime_engine), TenancyRepository(runtime_engine)
    first = auth.sign_in(VerifiedIdentity("json-trigger-tests", uuid4().hex, None, False), 600)[
        1
    ].user_id
    second = auth.sign_in(VerifiedIdentity("json-trigger-tests", uuid4().hex, None, False), 600)[
        1
    ].user_id
    workspace = tenancy.list_workspaces(first)[0].id
    other = tenancy.list_workspaces(second)[0].id
    identities, workspaces = [first, second], [workspace, other]
    try:
        workflow, published = publish_function(runtime_engine, kernel, first, workspace)
        yield TriggerActors(first, workspace, second, other, workflow, published)
    finally:
        # Only this fixture's rows are touched. Deferred command→run references
        # must be removed before the base runtime rows; no global DELETE fixture.
        with admin_engine.begin() as connection:
            for kind in (JsonTriggerCommand, JsonTrigger, Run, RuntimeWorkspaceCapacity, Workflow):
                connection.execute(delete(kind).where(kind.workspace_id.in_(workspaces)))
            connection.execute(delete(AuthSession).where(AuthSession.user_id.in_(identities)))
            connection.execute(delete(Membership).where(Membership.workspace_id.in_(workspaces)))
            connection.execute(delete(Workspace).where(Workspace.id.in_(workspaces)))
            connection.execute(delete(User).where(User.id.in_(identities)))


@pytest.fixture
def repository(runtime_engine: Engine, kernel: ExecutionKernel) -> JsonTriggerRepository:
    return JsonTriggerRepository(runtime_engine, kernel)


@pytest.fixture
def scheduler_engine(runtime_engine: Engine) -> Iterator[Engine]:
    # Environment-only: never fall back to a developer's private dotenv file.
    configured = PrivateDatabaseURL(os.environ.get("SCHEDULER_DATABASE_URL") or "")
    if not configured:
        pytest.fail("The isolated harness must supply its restricted scheduler database URL")
    engine = create_database_engine(
        PrivateDatabaseURL(
            make_url(configured)
            .set(database=runtime_engine.url.database)
            .render_as_string(hide_password=False)
        )
    )
    try:
        yield engine
    finally:
        engine.dispose()


def create_webhook(repository: JsonTriggerRepository, actors: TriggerActors) -> CreatedTrigger:
    return repository.create(
        actors.owner,
        actors.workflow,
        TriggerSpec("Private webhook", "webhook", 1, actors.published.execution_hash),
        uuid4().hex,
        "c" * 64,
    )


def activate(
    repository: JsonTriggerRepository, actors: TriggerActors, row: JsonTriggerRecord
) -> JsonTriggerRecord:
    return repository.transition(
        actors.owner, row.id, "activate", row.state_version, uuid4().hex, row.scope_hash
    )


def create_timer(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    *,
    grace: int = 900,
) -> JsonTriggerRecord:
    anchor = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=10)
    return repository.create(
        actors.owner,
        actors.workflow,
        TriggerSpec(
            "Fixed JSON timer",
            "timer",
            1,
            actors.published.execution_hash,
            inputs={"value": 4},
            recurrence={
                "kind": "interval",
                "timezone": "UTC",
                "interval_minutes": 5,
                "anchor": anchor.isoformat(),
            },
            misfire_grace_seconds=grace,
        ),
        uuid4().hex,
        "d" * 64,
    ).trigger


def force_due(admin_engine: Engine, row: JsonTriggerRecord) -> datetime:
    assert row.kind == "timer" and row.recurrence is not None
    anchor = datetime.fromisoformat(row.recurrence["anchor"])
    now = datetime.now(UTC)
    steps = (now - anchor) // timedelta(minutes=5)
    slot = anchor + steps * timedelta(minutes=5)
    # A migration-role-only fixture clock adjustment follows the metadata guard's
    # monotonic version rule; production mutation endpoints never allow this.
    with admin_engine.begin() as connection:
        connection.execute(
            update(JsonTrigger)
            .where(JsonTrigger.id == row.id)
            .values(next_due_at=slot, state_version=row.state_version + 1)
        )
    return slot


def test_create_is_private_and_token_is_only_returned_once(
    repository: JsonTriggerRepository, actors: TriggerActors, admin_engine: Engine
) -> None:
    key = uuid4().hex
    spec = TriggerSpec("Private webhook", "webhook", 1, actors.published.execution_hash)
    created = repository.create(actors.owner, actors.workflow, spec, key, "c" * 64)
    assert created.webhook_token is not None and len(created.webhook_token) == 43
    assert created.webhook_token not in repr(created)
    assert "token_hash" not in JsonTriggerRecord.__dataclass_fields__
    replay = JsonTriggerRepository(repository.engine, repository.kernel).create(
        actors.owner, actors.workflow, spec, key, "c" * 64
    )
    assert replay.trigger == created.trigger and replay.webhook_token is None
    with admin_engine.connect() as connection:
        stored = connection.scalar(
            select(JsonTrigger.token_hash).where(JsonTrigger.id == created.trigger.id)
        )
        assert connection.scalar(
            select(JsonTrigger.recurrence.is_(None)).where(JsonTrigger.id == created.trigger.id)
        )
    assert stored == hashlib.sha256(created.webhook_token.encode()).hexdigest()
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(created.trigger.id, created.webhook_token, {"value": 1}, uuid4().hex)
    assert error.value.code == "JSON_TRIGGER_UNAUTHORIZED"


def test_webhook_admission_is_pinned_atomic_and_durably_idempotent(
    repository: JsonTriggerRepository, actors: TriggerActors, admin_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    row = activate(repository, actors, created.trigger)
    key = uuid4().hex
    accepted = repository.webhook(row.id, created.webhook_token, {"value": 3}, key)
    replay = JsonTriggerRepository(repository.engine, repository.kernel).webhook(
        row.id, created.webhook_token, {"value": 3}, key
    )
    assert accepted.state == "QUEUED" and not accepted.replayed
    assert replay.run_id == accepted.run_id and replay.replayed
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(row.id, created.webhook_token, {"value": 4}, key)
    assert error.value.code == "JSON_TRIGGER_IDEMPOTENCY_CONFLICT"
    with admin_engine.connect() as connection:
        run = connection.execute(select(Run).where(Run.id == accepted.run_id)).one()
        assert run.definition == actors.published.definition
        assert run.pinned_dependencies == actors.published.pinned_dependencies
        assert run.execution_hash == row.execution_hash and run.inputs == {"value": 3}
        assert run.max_attempts == 1 and run.artifact_snapshots == []
        for kind in (Run, RunStep, RuntimeOutbox, RunEvent):
            assert (
                connection.scalar(
                    select(func.count())
                    .select_from(kind)
                    .where(kind.workspace_id == actors.workspace)
                )
                == 1
            )
        command = connection.execute(
            select(JsonTriggerCommand).where(
                JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "webhook"
            )
        ).one()
        assert command.run_id == accepted.run_id and command.state == "ADMITTED"
        assert command.result == {} and run.request_hash == command.request_hash


@pytest.mark.parametrize("inputs", [{}, {"value": -1}, {"value": "3"}, {"value": 3, "extra": True}])
def test_invalid_webhook_inputs_create_neither_commands_nor_runs(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    admin_engine: Engine,
    inputs: dict[str, Any],
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    row = activate(repository, actors, created.trigger)
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(row.id, created.webhook_token, inputs, uuid4().hex)
    assert error.value.code == "JSON_TRIGGER_INPUT_INVALID"
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 0
        )
        assert (
            connection.scalar(
                select(func.count())
                .select_from(JsonTriggerCommand)
                .where(
                    JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "webhook"
                )
            )
            == 0
        )


def test_concurrent_duplicate_webhooks_admit_one_run(
    repository: JsonTriggerRepository, actors: TriggerActors, admin_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    token = created.webhook_token
    assert token is not None
    row = activate(repository, actors, created.trigger)
    key = uuid4().hex
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: repository.webhook(row.id, token, {"value": 4}, key), range(2))
        )
    assert results[0].run_id == results[1].run_id
    assert sorted(result.replayed for result in results) == [False, True]
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 1
        )


def test_cross_owner_and_spoofed_workspace_context_cannot_read_private_triggers(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    admin_engine: Engine,
    runtime_engine: Engine,
) -> None:
    created = create_webhook(repository, actors)
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="admin"
            )
        )
    assert repository.list_triggers(actors.outsider, actors.workflow) == []
    with pytest.raises(JsonTriggerError) as error:
        repository.get(actors.outsider, created.trigger.id)
    assert error.value.status == 404
    for user, workspace in [
        (actors.outsider, actors.workspace),
        (actors.owner, actors.other_workspace),
    ]:
        with transaction(runtime_engine, user_id=user, workspace_id=workspace) as session:
            assert (
                list(
                    session.scalars(select(JsonTrigger).where(JsonTrigger.id == created.trigger.id))
                )
                == []
            )
            assert (
                list(
                    session.scalars(
                        select(JsonTriggerCommand).where(
                            JsonTriggerCommand.trigger_id == created.trigger.id
                        )
                    )
                )
                == []
            )


def test_scope_version_revoke_and_bad_token_fail_closed(
    repository: JsonTriggerRepository, actors: TriggerActors
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    with pytest.raises(JsonTriggerError) as error:
        repository.transition(
            actors.owner, created.trigger.id, "activate", 1, uuid4().hex, "0" * 64
        )
    assert error.value.code == "JSON_TRIGGER_SCOPE_CHANGED"
    row = activate(repository, actors, created.trigger)
    with pytest.raises(JsonTriggerError) as error:
        repository.transition(actors.owner, row.id, "pause", 1, uuid4().hex)
    assert error.value.code == "JSON_TRIGGER_CONFLICT"
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(row.id, "A" * 43, {"value": 1}, uuid4().hex)
    assert error.value.status == 401
    revoked = repository.transition(actors.owner, row.id, "revoke", row.state_version, uuid4().hex)
    assert revoked.state == "REVOKED"
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(row.id, created.webhook_token, {"value": 1}, uuid4().hex)
    assert error.value.status == 401
    with pytest.raises(JsonTriggerError) as error:
        activate(repository, actors, revoked)
    assert error.value.code == "JSON_TRIGGER_CONFLICT"


def test_missing_current_kernel_pins_block_existing_authority(
    repository: JsonTriggerRepository, actors: TriggerActors
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    row = activate(repository, actors, created.trigger)
    changed_kernel = installed_kernel(
        python_image_digest="sha256:" + "2" * 64, include_reports=False
    )
    changed = JsonTriggerRepository(repository.engine, changed_kernel)
    with pytest.raises(JsonTriggerError) as error:
        changed.webhook(row.id, created.webhook_token, {"value": 1}, uuid4().hex)
    assert error.value.code == "JSON_TRIGGER_PINS_UNAVAILABLE"


def test_inactive_owner_cannot_authorize_webhook(
    repository: JsonTriggerRepository, actors: TriggerActors, admin_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    activate(repository, actors, created.trigger)
    with admin_engine.begin() as connection:
        connection.execute(update(User).where(User.id == actors.owner).values(active=False))
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(created.trigger.id, created.webhook_token, {"value": 1}, uuid4().hex)
    assert error.value.status == 401


def test_activation_receipt_replays_and_private_policy_cannot_be_rewritten(
    repository: JsonTriggerRepository, actors: TriggerActors, runtime_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    key = uuid4().hex
    active = repository.transition(
        actors.owner, created.trigger.id, "activate", 1, key, created.trigger.scope_hash
    )
    assert (
        repository.transition(
            actors.owner, created.trigger.id, "activate", 1, key, created.trigger.scope_hash
        )
        == active
    )
    updates: list[dict[str, Any]] = [
        {"token_hash": "0" * 64},
        {"inputs": {"value": 99}},
        {"execution_hash": "0" * 64},
    ]
    for values in updates:
        with (
            pytest.raises(DBAPIError),
            transaction(runtime_engine, user_id=actors.owner) as session,
        ):
            session.execute(update(JsonTrigger).where(JsonTrigger.id == active.id).values(**values))
    with pytest.raises(DBAPIError), transaction(runtime_engine, user_id=actors.owner) as session:
        session.execute(
            update(JsonTriggerCommand)
            .where(
                JsonTriggerCommand.trigger_id == active.id,
                JsonTriggerCommand.idempotency_key == key,
            )
            .values(result={"state": "REVOKED"})
        )


def test_webhook_quota_is_ten_and_failure_rolls_back_its_receipt(
    repository: JsonTriggerRepository, actors: TriggerActors, admin_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    row = activate(repository, actors, created.trigger)
    for index in range(10):
        repository.webhook(row.id, created.webhook_token, {"value": index}, "quota:" + str(index))
    with pytest.raises(RuntimeCapacityError):
        repository.webhook(row.id, created.webhook_token, {"value": 10}, "quota:overflow")
    assert repository.webhook(row.id, created.webhook_token, {"value": 0}, "quota:0").replayed
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 10
        )
        assert (
            connection.scalar(
                select(func.count())
                .select_from(JsonTriggerCommand)
                .where(
                    JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "webhook"
                )
            )
            == 10
        )
        assert (
            connection.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            == 10
        )


def test_timer_admits_fixed_json_without_file_collections(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kernel: ExecutionKernel,
) -> None:
    row = activate(repository, actors, create_timer(repository, actors))
    slot = force_due(admin_engine, row)
    worker = JsonTriggerRepository(scheduler_engine, kernel)
    assert row.id in worker.due(20)
    assert worker.advance(row.id)
    assert not worker.advance(row.id)
    with admin_engine.connect() as connection:
        command = connection.execute(
            select(JsonTriggerCommand).where(
                JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "timer"
            )
        ).one()
        run = connection.execute(select(Run).where(Run.id == command.run_id)).one()
        assert command.state == "ADMITTED" and command.scheduled_for == slot
        assert run.inputs == {"value": 4} and run.artifact_snapshots == []
        assert run.definition == actors.published.definition
        assert (
            run.pinned_dependencies == actors.published.pinned_dependencies
            and run.max_attempts == 1
        )
        next_due = connection.scalar(
            select(JsonTrigger.next_due_at).where(JsonTrigger.id == row.id)
        )
        assert next_due is not None and next_due > slot


def test_timer_overlap_skips_one_slot_without_a_second_run(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kernel: ExecutionKernel,
) -> None:
    webhook = create_webhook(repository, actors)
    assert webhook.webhook_token is not None
    activate(repository, actors, webhook.trigger)
    repository.webhook(webhook.trigger.id, webhook.webhook_token, {"value": 1}, uuid4().hex)
    row = activate(repository, actors, create_timer(repository, actors))
    force_due(admin_engine, row)
    worker = JsonTriggerRepository(scheduler_engine, kernel)
    assert worker.advance(row.id) and not worker.advance(row.id)
    assert repository.get(actors.owner, row.id).error_code == "JSON_TRIGGER_OVERLAP"
    with admin_engine.connect() as connection:
        command = connection.execute(
            select(JsonTriggerCommand).where(
                JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "timer"
            )
        ).one()
        assert command.state == "SKIPPED" and command.run_id is None
        assert command.error_code == "JSON_TRIGGER_OVERLAP"
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 1
        )


def test_timer_misfire_is_bounded_and_records_no_run(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kernel: ExecutionKernel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = activate(repository, actors, create_timer(repository, actors, grace=0))
    slot = force_due(admin_engine, row)
    monkeypatch.setattr(trigger_repository, "_now", lambda session: slot + timedelta(seconds=1))
    assert JsonTriggerRepository(scheduler_engine, kernel).advance(row.id)
    assert repository.get(actors.owner, row.id).error_code == "JSON_TRIGGER_MISFIRE"
    with admin_engine.connect() as connection:
        command = connection.execute(
            select(JsonTriggerCommand).where(
                JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "timer"
            )
        ).one()
        assert command.state == "SKIPPED" and command.run_id is None
        assert command.error_code == "JSON_TRIGGER_MISFIRE"
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 0
        )


def test_timer_capacity_skip_preserves_other_workflows_and_clears_deferred_run_reference(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    runtime_engine: Engine,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kernel: ExecutionKernel,
) -> None:
    other_id, published = publish_function(runtime_engine, kernel, actors.owner, actors.workspace)
    other = replace(actors, workflow=other_id, published=published)
    webhook = create_webhook(repository, other)
    assert webhook.webhook_token is not None
    activate(repository, other, webhook.trigger)
    for index in range(10):
        repository.webhook(webhook.trigger.id, webhook.webhook_token, {"value": index}, str(index))
    row = activate(repository, actors, create_timer(repository, actors))
    force_due(admin_engine, row)
    assert JsonTriggerRepository(scheduler_engine, kernel).advance(row.id)
    assert repository.get(actors.owner, row.id).error_code == "JSON_TRIGGER_CAPACITY"
    with admin_engine.connect() as connection:
        command = connection.execute(
            select(JsonTriggerCommand).where(
                JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "timer"
            )
        ).one()
        assert command.state == "SKIPPED" and command.run_id is None
        assert command.error_code == "JSON_TRIGGER_CAPACITY"
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 10
        )


def test_command_run_reference_cannot_cross_workspaces(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    runtime_engine: Engine,
    kernel: ExecutionKernel,
) -> None:
    other_id, published = publish_function(
        runtime_engine, kernel, actors.outsider, actors.other_workspace
    )
    other = replace(
        actors,
        owner=actors.outsider,
        workspace=actors.other_workspace,
        workflow=other_id,
        published=published,
    )
    foreign = create_webhook(repository, other)
    assert foreign.webhook_token is not None
    activate(repository, other, foreign.trigger)
    admission = repository.webhook(
        foreign.trigger.id, foreign.webhook_token, {"value": 1}, uuid4().hex
    )
    own = create_webhook(repository, actors).trigger
    with (
        pytest.raises(DBAPIError) as error,
        transaction(runtime_engine, user_id=actors.owner) as session,
    ):
        session.add(
            JsonTriggerCommand(
                id=uuid4(),
                workspace_id=actors.workspace,
                owner_user_id=actors.owner,
                trigger_id=own.id,
                kind="webhook",
                idempotency_key=uuid4().hex,
                request_hash="e" * 64,
                trigger_version=own.state_version,
                scope_hash=own.scope_hash,
                run_id=admission.run_id,
                state="ADMITTING",
                result={},
                created_at=datetime.now(UTC),
            )
        )
        session.flush()
    assert getattr(error.value.orig, "sqlstate", None) == "23503"


def test_worker_can_retire_owner_revoked_timer_without_admitting(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kernel: ExecutionKernel,
) -> None:
    # A personal workspace owner cannot legally be demoted: its deferred owner
    # membership FK must remain intact. Revoke a separate builder's authority.
    with admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(
                workspace_id=actors.workspace, user_id=actors.outsider, role="builder"
            )
        )
    builder = replace(actors, owner=actors.outsider)
    row = activate(repository, builder, create_timer(repository, builder))
    force_due(admin_engine, row)
    with admin_engine.begin() as connection:
        connection.execute(
            update(Membership)
            .where(Membership.workspace_id == actors.workspace, Membership.user_id == builder.owner)
            .values(role="viewer")
        )
    assert JsonTriggerRepository(scheduler_engine, kernel).advance(row.id)
    assert repository.get(builder.owner, row.id).state == "NEEDS_ATTENTION"
    with transaction(scheduler_engine) as session:
        assert session.scalar(select(JsonTrigger).where(JsonTrigger.id == row.id)) is None
    with pytest.raises(DBAPIError) as error, transaction(scheduler_engine) as session:
        session.execute(
            update(JsonTrigger)
            .where(JsonTrigger.id == row.id)
            .values(
                state="ACTIVE",
                state_version=row.state_version + 3,
                next_due_at=datetime.now(UTC),
                authorized_at=datetime.now(UTC),
            )
        )
    assert getattr(error.value.orig, "sqlstate", None) == "42501"
    with admin_engine.connect() as connection:
        state = connection.execute(select(JsonTrigger).where(JsonTrigger.id == row.id)).one()
        assert state.state == "NEEDS_ATTENTION" and state.next_due_at is None
        assert state.authorized_at is None and state.inputs == {"value": 4}
        command = connection.execute(
            select(JsonTriggerCommand).where(
                JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "timer"
            )
        ).one()
        assert command.state == "SKIPPED" and command.run_id is None
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 0
        )


def test_timer_retirement_helper_is_unavailable_to_application_connections(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    runtime_engine: Engine,
    admin_engine: Engine,
) -> None:
    row = activate(repository, actors, create_timer(repository, actors))
    with (
        pytest.raises(DBAPIError) as error,
        transaction(runtime_engine, user_id=actors.owner) as session,
    ):
        session.scalar(
            text("SELECT json_trigger_retire(:id,:version,:receipt)"),
            {"id": row.id, "version": row.state_version, "receipt": uuid4()},
        )
    assert getattr(error.value.orig, "sqlstate", None) == "42501"
    assert repository.get(actors.owner, row.id).state == "ACTIVE"
    with admin_engine.connect() as connection:
        for table, columns in [
            ("json_triggers", ["inputs", "recurrence", "token_hash", "name"]),
            ("json_trigger_commands", ["result", "request_hash", "idempotency_key"]),
        ]:
            for column in columns:
                assert not connection.scalar(
                    text(
                        "SELECT has_column_privilege("
                        "'conceptflowai_operations_authorizer',:table,:column,'SELECT')"
                    ),
                    {"table": table, "column": column},
                )


def test_timer_retirement_requires_matching_persisted_no_run_receipt(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
) -> None:
    row = activate(repository, actors, create_timer(repository, actors))
    other = activate(repository, actors, create_timer(repository, actors))
    with transaction(scheduler_engine) as session:
        current = session.scalar(select(JsonTrigger).where(JsonTrigger.id == row.id))
        assert current is not None
        receipt = JsonTriggerRepository._command(
            current, "timer", uuid4().hex, "a" * 64, datetime.now(UTC), row.next_due_at
        )
        receipt.state, receipt.run_id = "SKIPPED", None
        receipt.error_code = "JSON_TRIGGER_PINS_UNAVAILABLE"
        session.add(receipt)
        session.flush()
        for identity, version, proof in [
            (row.id, row.state_version, uuid4()),
            (row.id, row.state_version + 1, receipt.id),
            (other.id, other.state_version, receipt.id),
        ]:
            assert (
                session.scalar(
                    text("SELECT json_trigger_retire(:id,:version,:receipt)"),
                    {"id": identity, "version": version, "receipt": proof},
                )
                is False
            )
        assert (
            session.scalar(
                text("SELECT json_trigger_retire(:id,:version,:receipt)"),
                {"id": row.id, "version": row.state_version, "receipt": receipt.id},
            )
            is True
        )
        assert (
            session.scalar(
                text("SELECT json_trigger_retire(:id,:version,:receipt)"),
                {"id": row.id, "version": row.state_version, "receipt": receipt.id},
            )
            is False
        )
    retired = repository.get(actors.owner, row.id)
    assert retired.state == "NEEDS_ATTENTION" and retired.state_version == row.state_version + 1
    assert retired.inputs == row.inputs and retired.scope_hash == row.scope_hash
    assert repository.get(actors.owner, other.id).state == "ACTIVE"


def test_worker_cannot_mutate_timer_inputs_or_directly_retire_it(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
) -> None:
    row = activate(repository, actors, create_timer(repository, actors))
    attempted_changes: list[dict[str, Any]] = [
        {"inputs": {"value": 100}},
        {
            "state": "NEEDS_ATTENTION",
            "state_version": row.state_version + 1,
            "next_due_at": None,
            "authorized_at": None,
            "error_code": "JSON_TRIGGER_PINS_UNAVAILABLE",
        },
    ]
    for changes in attempted_changes:
        with pytest.raises(DBAPIError) as error, transaction(scheduler_engine) as session:
            session.execute(update(JsonTrigger).where(JsonTrigger.id == row.id).values(**changes))
        assert getattr(error.value.orig, "sqlstate", None) == "42501"
    current = repository.get(actors.owner, row.id)
    assert current.state == "ACTIVE" and current.inputs == row.inputs


@pytest.mark.parametrize("tamper", ["inputs", "pins", "definition", "execution_hash", "attempts"])
def test_scheduler_sql_cannot_invent_a_run_outside_the_approved_timer(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
    admin_engine: Engine,
    kernel: ExecutionKernel,
    tamper: str,
) -> None:
    row = activate(repository, actors, create_timer(repository, actors))
    slot = force_due(admin_engine, row)
    with pytest.raises(DBAPIError), transaction(scheduler_engine) as session:
        current = session.scalar(select(JsonTrigger).where(JsonTrigger.id == row.id))
        assert current is not None
        published = session.scalar(
            select(WorkflowRevision).where(
                WorkflowRevision.workflow_id == actors.workflow, WorkflowRevision.revision == 1
            )
        )
        assert published is not None
        value = {
            name: copy.deepcopy(getattr(published, name))
            for name in [
                "workspace_id",
                "workflow_id",
                "revision",
                "definition",
                "definition_hash",
                "execution_hash",
                "pinned_dependencies",
            ]
        }
        if tamper == "pins":
            value["pinned_dependencies"][0]["implementation_digest"] = "0" * 64
        elif tamper == "definition":
            value["definition"]["description"] = "unapproved replacement"
        elif tamper == "execution_hash":
            value["execution_hash"] = "0" * 64
        candidate = WorkflowRevision(**value)
        prepared = prepare_run(actors.published, {"value": 4}, kernel, RunAdmissionLimits())
        if tamper == "inputs":
            prepared = replace(prepared, inputs={"value": 99})
        elif tamper == "attempts":
            prepared = replace(prepared, max_attempts=3)
        command = JsonTriggerCommand(
            id=uuid4(),
            workspace_id=actors.workspace,
            owner_user_id=actors.owner,
            trigger_id=row.id,
            kind="timer",
            idempotency_key=uuid4().hex,
            request_hash="e" * 64,
            trigger_version=current.state_version,
            scope_hash=current.scope_hash,
            scheduled_for=slot,
            run_id=uuid4(),
            state="ADMITTING",
            result={},
            created_at=datetime.now(UTC),
        )
        session.add(command)
        session.flush()
        admit_prepared_run(
            session,
            actors.owner,
            candidate,
            prepared,
            "json-trigger:" + command.id.hex,
            command.request_hash,
            run_id=command.run_id,
        )
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 0
        )
        assert (
            connection.scalar(
                select(func.count())
                .select_from(JsonTriggerCommand)
                .where(JsonTriggerCommand.trigger_id == row.id, JsonTriggerCommand.kind == "timer")
            )
            == 0
        )


def test_scheduler_has_no_webhook_draft_paused_or_reusable_secret_write_authority(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    scheduler_engine: Engine,
) -> None:
    webhook = activate(repository, actors, create_webhook(repository, actors).trigger)
    draft = create_timer(repository, actors)
    active = activate(repository, actors, create_timer(repository, actors))
    paused = activate(repository, actors, create_timer(repository, actors))
    paused = repository.transition(
        actors.owner, paused.id, "pause", paused.state_version, uuid4().hex
    )
    revoked = activate(repository, actors, create_timer(repository, actors))
    revoked = repository.transition(
        actors.owner, revoked.id, "revoke", revoked.state_version, uuid4().hex
    )
    ids = [webhook.id, draft.id, active.id, paused.id, revoked.id]
    with transaction(scheduler_engine) as session:
        assert list(session.scalars(select(JsonTrigger.id).where(JsonTrigger.id.in_(ids)))) == [
            active.id
        ]
        for column in ["token_hash", "inputs", "execution_hash", "owner_user_id"]:
            assert not session.scalar(
                text("SELECT has_column_privilege(current_user,'json_triggers',:column,'UPDATE')"),
                {"column": column},
            )
        assert not session.scalar(
            text("SELECT has_table_privilege(current_user,'auth_sessions','SELECT')")
        )
    with pytest.raises(DBAPIError), transaction(scheduler_engine) as session:
        session.execute(
            update(JsonTrigger).where(JsonTrigger.id == active.id).values(inputs={"value": 99})
        )


def test_archive_pauses_all_nonrevoked_triggers_and_restore_keeps_them_paused(
    repository: JsonTriggerRepository, actors: TriggerActors, runtime_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    active = activate(repository, actors, created.trigger)
    draft = create_timer(repository, actors)
    revoked = create_webhook(repository, actors).trigger
    revoked = repository.transition(actors.owner, revoked.id, "revoke", 1, uuid4().hex)
    workflows = WorkflowRepository(runtime_engine)
    archived = workflows.transition_lifecycle(
        actors.owner, actors.workflow, 1, True, uuid4().hex, "f" * 64
    )
    assert repository.get(actors.owner, active.id).state == "PAUSED"
    assert repository.get(actors.owner, draft.id).state == "PAUSED"
    assert repository.get(actors.owner, revoked.id).state == "REVOKED"
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(active.id, created.webhook_token, {"value": 1}, uuid4().hex)
    assert error.value.status == 401
    workflows.transition_lifecycle(
        actors.owner, actors.workflow, archived.lifecycle_version, False, uuid4().hex, "1" * 64
    )
    restored = repository.get(actors.owner, active.id)
    assert restored.state == "PAUSED" and restored.authorized_at is None
    assert restored.next_due_at is None


def test_deleting_workflow_disables_its_webhook_and_timer(
    repository: JsonTriggerRepository, actors: TriggerActors, runtime_engine: Engine
) -> None:
    created = create_webhook(repository, actors)
    assert created.webhook_token is not None
    webhook = activate(repository, actors, created.trigger)
    timer = activate(repository, actors, create_timer(repository, actors))
    workflows = WorkflowRepository(runtime_engine)
    workflow, _ = workflows.get(actors.owner, actors.workflow)
    workflows.delete(actors.owner, actors.workflow, workflow.lifecycle_version, workflow.updated_at)

    for trigger in (webhook, timer):
        stopped = repository.get(actors.owner, trigger.id)
        assert stopped.state == "PAUSED" and stopped.next_due_at is None
    with pytest.raises(JsonTriggerError) as error:
        repository.webhook(webhook.id, created.webhook_token, {"value": 1}, uuid4().hex)
    assert error.value.status == 401


def test_archive_wins_against_webhook_waiting_for_the_workspace_lock(
    repository: JsonTriggerRepository,
    actors: TriggerActors,
    admin_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = create_webhook(repository, actors)
    token = created.webhook_token
    assert token is not None
    row = activate(repository, actors, created.trigger)
    waiting = Event()
    lock = trigger_repository._lock_workspace

    def observed_lock(session: Any, workspace_id: UUID) -> None:
        waiting.set()
        lock(session, workspace_id)

    monkeypatch.setattr(trigger_repository, "_lock_workspace", observed_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction(
            admin_engine, user_id=actors.owner, workspace_id=actors.workspace
        ) as session:
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"),
                {"scope": str(actors.workspace)},
            )
            future = pool.submit(repository.webhook, row.id, token, {"value": 3}, uuid4().hex)
            assert waiting.wait(10), "Webhook did not reach the workspace admission lock"
            result = session.scalar(
                text("SELECT workflow_set_lifecycle(:workflow,1,true,:key,:hash)"),
                {"workflow": actors.workflow, "key": uuid4().hex, "hash": "2" * 64},
            )
            assert isinstance(result, dict) and result["status"] == "ok"
        with pytest.raises(JsonTriggerError) as error:
            future.result(timeout=15)
        assert error.value.status == 401
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count()).select_from(Run).where(Run.workspace_id == actors.workspace)
            )
            == 0
        )
