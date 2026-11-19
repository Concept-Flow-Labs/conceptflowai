"""PostgreSQL inbox privacy, dedupe, lifecycle and persisted read-state gates."""

from uuid import uuid4

import pytest
from sqlalchemy import Engine, select

from conceptflowai.db import transaction
from conceptflowai.operations.models import NotificationRead
from conceptflowai.operations.notifications import NotificationError, NotificationsRepository
from conceptflowai.operations.repository import OperationsRepository
from conceptflowai.runtime.repository import RunRepository, RuntimeJobs
from tests.integration.test_runtime_repository import Actors, accept
from tests.integration.test_runtime_repository import actors as actors
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine

pytestmark = pytest.mark.integration


def fail_run(runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors) -> None:
    accepted = accept(RunRepository(runtime_engine), actors)
    jobs = RuntimeJobs(runtime_worker_engine)
    claim = jobs.claim("notification-fixture")
    assert claim is not None and claim.run.id == accepted.id
    assert jobs.fail(claim.step.id, claim.lease_token, "INPUT_INVALID")


def test_failed_run_notice_is_private_stable_and_read_receipt_is_idempotent(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    fail_run(runtime_engine, runtime_worker_engine, actors)
    repository = NotificationsRepository(runtime_engine)
    rows = repository.list(actors.owner, actors.workspace)
    assert len(rows) == 1 and rows[0].category == "run" and rows[0].read_at is None
    assert rows[0].error_code == "INPUT_INVALID" and rows[0].target.startswith("/app/runs/")
    assert repository.list(actors.owner, actors.workspace) == rows
    assert repository.mark_read(actors.owner, actors.workspace, (rows[0].event_key,)) == 1
    read = repository.list(actors.owner, actors.workspace)
    assert read[0].read_at is not None
    assert repository.mark_read(actors.owner, actors.workspace, (rows[0].event_key,)) == 1
    assert repository.list(actors.owner, actors.workspace)[0].read_at == read[0].read_at


def test_foreign_or_nonexistent_event_cannot_create_a_read_receipt(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    fail_run(runtime_engine, runtime_worker_engine, actors)
    repository = NotificationsRepository(runtime_engine)
    row = repository.list(actors.owner, actors.workspace)[0]
    for actor, workspace, key in [
        (actors.outsider, actors.other_workspace, row.event_key),
        (actors.owner, actors.workspace, "f" * 64),
    ]:
        with pytest.raises(NotificationError) as error:
            repository.mark_read(actor, workspace, (key,))
        assert error.value.status == 404
    with transaction(runtime_engine, actors.outsider, actors.other_workspace) as session:
        assert list(session.scalars(select(NotificationRead))) == []


def test_fenced_workspace_hides_inbox_and_prevents_read_mutation(
    runtime_engine: Engine, runtime_worker_engine: Engine, actors: Actors
) -> None:
    fail_run(runtime_engine, runtime_worker_engine, actors)
    repository = NotificationsRepository(runtime_engine)
    row = repository.list(actors.owner, actors.workspace)[0]
    operations = OperationsRepository(runtime_engine)
    plan = operations.plan(actors.owner, actors.workspace)
    operations.request(
        actors.owner,
        actors.workspace,
        plan.lifecycle_version,
        plan.plan_hash,
        uuid4().hex,
        "a" * 64,
    )
    with pytest.raises(NotificationError) as error:
        repository.list(actors.owner, actors.workspace)
    assert error.value.status == 404
    with pytest.raises(NotificationError):
        repository.mark_read(actors.owner, actors.workspace, (row.event_key,))
