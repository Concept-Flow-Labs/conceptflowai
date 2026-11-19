"""Real role-bound recurring source admission, with no provider network IO."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.connections.models import SourceConnection, SourceImportJob, SourcePollOccurrence
from conceptflowai.connections.repository import ConnectionJobs, ConnectionSpec
from conceptflowai.connections.source_types import SourceCursor
from conceptflowai.db import transaction
from conceptflowai.tenancy.models import User
from tests.integration.conftest import IdentityDatabase, migration_config
from tests.integration.test_connection_repository import (
    SourceFixture,
    claim,
    queue,
    setup_source,
)
from tests.integration.test_connection_repository import (
    connection_engine as connection_engine,
)
from tests.integration.test_connection_repository import (
    pytestmark as pytestmark,
)
from tests.integration.test_connection_repository import (
    source_clock as source_clock,
)
from tests.integration.test_connection_repository import (
    source_database as source_database,
)

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)


def recurring(
    database: IdentityDatabase, *, minutes: int = 120, daily_limit: int = 5000
) -> SourceFixture:
    base = setup_source(database, daily_limit=daily_limit)
    connection = base.repository.create(
        base.owner,
        base.workspace,
        ConnectionSpec(
            "Reviewed recurring fixture",
            base.collection_id,
            1,
            base.connection.collection_policy_hash,
            base.policy,
            start_mode="new_only",
            poll_every_minutes=minutes,
        ),
        uuid4().hex,
        "f" * 64,
    )
    connection = base.repository.activate(
        base.owner, connection.id, connection.state_version, connection.scope_hash, base.policy
    )
    return replace(base, connection=connection)


def finish_bootstrap(jobs: ConnectionJobs, fixture: SourceFixture) -> None:
    claimed = claim(jobs, fixture)
    job, token = claimed.job, claimed.lease_token
    assert jobs.mark_dispatched(job.id, token) and jobs.begin_page(job.id, token)
    assert jobs.record_bootstrap_cursor(
        job.id, token, SourceCursor(fixture.policy.source_identity, 7, 42)
    )
    assert jobs.wait_for_scan(job.id, token)
    final = jobs.claim_finalization(fixture.policy, "synthetic-poll-finalizer")
    assert final is not None
    result = jobs.finalize(final.job.id, final.lease_token)
    assert result is not None and result.state == "SUCCEEDED"


def test_poll_activation_bootstrap_receipt_and_next_elapsed_slot(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    assert fixture.connection.next_poll_at == NOW
    jobs = ConnectionJobs(connection_engine)
    occurrence = jobs.enqueue_due_poll(fixture.policy)
    assert (
        occurrence is not None and occurrence.state == "ACCEPTED" and occurrence.skipped_count == 0
    )
    finish_bootstrap(jobs, fixture)
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert current.state == "ACTIVE" and current.next_poll_at == NOW + timedelta(hours=2)
    with source_database.admin_engine.connect() as db:
        cursor = db.scalar(select(SourceConnection.cursor).where(SourceConnection.id == current.id))
    assert cursor is not None and cursor["next_uid"] == 42 and cursor["uidvalidity"] == 7
    assert jobs.enqueue_due_poll(fixture.policy) is None
    assert fixture.repository.list_poll_occurrences(fixture.owner, current.id)[0] == occurrence
    assert (
        fixture.repository.list_jobs(fixture.owner, current.id)[0].poll_occurrence_id
        == occurrence.id
    )


def test_two_pollers_admit_one_exact_slot_and_coalesce_missed_intervals(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    source_clock(NOW + timedelta(days=2, minutes=1))
    jobs = ConnectionJobs(connection_engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: jobs.enqueue_due_poll(fixture.policy), range(2)))
    admitted = [result for result in results if result is not None]
    assert len(admitted) == 1 and admitted[0].skipped_count == 24
    assert admitted[0].scheduled_for == NOW + timedelta(days=2)
    assert fixture.repository.get(
        fixture.owner, fixture.connection.id
    ).next_poll_at == NOW + timedelta(days=2, hours=2)
    assert len(fixture.repository.list_jobs(fixture.owner, fixture.connection.id)) == 1


def test_manual_overlap_is_a_durable_skip_without_cursor_or_duplicate_job(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    original = queue(fixture)
    result = ConnectionJobs(connection_engine).enqueue_due_poll(fixture.policy)
    assert (
        result is not None
        and result.state == "SKIPPED"
        and result.error_code == "SOURCE_POLL_OVERLAP"
    )
    assert result.job_id is None
    assert [
        job.id for job in fixture.repository.list_jobs(fixture.owner, fixture.connection.id)
    ] == [original]
    assert fixture.repository.get(
        fixture.owner, fixture.connection.id
    ).next_poll_at == NOW + timedelta(hours=2)


def test_unknown_dispatch_stops_polls_until_exact_owner_review(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    jobs = ConnectionJobs(connection_engine)
    assert jobs.enqueue_due_poll(fixture.policy) is not None
    dispatched = claim(jobs, fixture)
    assert jobs.mark_dispatched(dispatched.job.id, dispatched.lease_token)
    jobs.fail(dispatched.job.id, dispatched.lease_token, "SOURCE_STORAGE_UNCERTAIN")
    paused = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert paused.state == "PAUSED" and paused.next_poll_at is None
    assert paused.revocation_generation == fixture.connection.revocation_generation + 1
    source_clock(NOW + timedelta(hours=6))
    assert jobs.enqueue_due_poll(fixture.policy) is None
    resumed = fixture.repository.activate(
        fixture.owner, paused.id, paused.state_version, paused.scope_hash, fixture.policy
    )
    assert resumed.next_poll_at == NOW + timedelta(hours=6)
    assert (
        resumed.expires_at == fixture.connection.expires_at
        and resumed.scope_hash == paused.scope_hash
    )
    assert jobs.enqueue_due_poll(fixture.policy) is not None


def test_expired_dispatched_lease_requires_attention_without_automatic_retry(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    jobs = ConnectionJobs(connection_engine)
    assert jobs.enqueue_due_poll(fixture.policy) is not None
    dispatched = claim(jobs, fixture)
    assert jobs.mark_dispatched(dispatched.job.id, dispatched.lease_token)
    source_clock(dispatched.lease_expires_at + timedelta(seconds=1))
    assert jobs.reap() >= 1
    paused = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert paused.state == "PAUSED" and paused.next_poll_at is None
    assert fixture.repository.get_job(fixture.owner, dispatched.job.id).state == "NEEDS_ATTENTION"
    assert jobs.enqueue_due_poll(fixture.policy) is None


def test_permanent_identity_revocation_clears_poll_watermark(
    source_database: IdentityDatabase,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    with source_database.admin_engine.begin() as db:
        db.execute(update(User).where(User.id == fixture.owner).values(active=False))
    with source_database.admin_engine.connect() as db:
        revoked = db.execute(
            select(
                SourceConnection.state,
                SourceConnection.next_poll_at,
                SourceConnection.revocation_generation,
            ).where(SourceConnection.id == fixture.connection.id)
        ).one()
    assert revoked.state == "REVOKED" and revoked.next_poll_at is None
    assert revoked.revocation_generation == fixture.connection.revocation_generation + 1
    with source_database.admin_engine.begin() as db:
        db.execute(update(User).where(User.id == fixture.owner).values(active=True))
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert current.state == "REVOKED" and current.next_poll_at is None


def test_owner_cannot_rewrite_poll_cursor_or_inject_a_recurring_job_id(
    source_database: IdentityDatabase,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    with (
        pytest.raises(DBAPIError) as changed,
        transaction(source_database.runtime_engine, fixture.owner, fixture.workspace) as session,
    ):
        session.execute(
            update(SourceConnection)
            .where(SourceConnection.id == fixture.connection.id)
            .values(next_poll_at=NOW + timedelta(days=7))
        )
    assert getattr(changed.value.orig, "sqlstate", None) == "42501"
    identifier = queue(fixture)
    with (
        pytest.raises(DBAPIError) as changed,
        transaction(source_database.runtime_engine, fixture.owner, fixture.workspace) as session,
    ):
        session.execute(
            update(SourceImportJob)
            .where(SourceImportJob.id == identifier)
            .values(poll_occurrence_id=uuid4())
        )
    assert getattr(changed.value.orig, "sqlstate", None) == "42501"


def test_poll_history_is_owner_scoped_and_schema_revision_is_execute_only(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    from conceptflowai.connections.repository import ConnectionNotFoundError

    source_clock(NOW)
    fixture = recurring(source_database)
    assert ConnectionJobs(connection_engine).enqueue_due_poll(fixture.policy) is not None
    with pytest.raises(ConnectionNotFoundError):
        fixture.repository.list_poll_occurrences(fixture.outsider, fixture.connection.id)
    with transaction(source_database.runtime_engine, fixture.owner, fixture.workspace) as session:
        assert (
            session.scalar(text("SELECT public.conceptflowai_schema_revision()"))
            == ScriptDirectory.from_config(migration_config()).get_current_head()
        )
    with connection_engine.connect() as db:
        assert (
            db.scalar(
                text(
                    "SELECT has_function_privilege(current_user,"
                    "'public.conceptflowai_schema_revision()','EXECUTE')"
                )
            )
            is False
        )
    with source_database.admin_engine.connect() as db:
        assert (
            db.scalar(
                select(SourcePollOccurrence.id).where(
                    SourcePollOccurrence.connection_id == fixture.connection.id
                )
            )
            is not None
        )


def test_manual_dispatch_spends_shared_daily_quota_before_recurring_admission(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database, minutes=1440, daily_limit=240)
    manual = next(
        row
        for row in fixture.repository.list(fixture.owner, fixture.workspace)
        if row.poll_every_minutes is None
    )
    queue(replace(fixture, connection=manual))
    jobs = ConnectionJobs(connection_engine)
    dispatched = claim(jobs, fixture)
    assert jobs.mark_dispatched(dispatched.job.id, dispatched.lease_token)
    jobs.fail(dispatched.job.id, dispatched.lease_token, "SOURCE_UNKNOWN")
    result = jobs.enqueue_due_poll(fixture.policy)
    assert result is not None and result.state == "SKIPPED"
    assert result.error_code == "SOURCE_REQUEST_QUOTA_EXCEEDED" and result.job_id is None
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert current.state == "ACTIVE" and current.next_poll_at == NOW + timedelta(days=1)
    assert fixture.repository.list_jobs(fixture.owner, fixture.connection.id) == []


def test_other_connection_pending_import_uses_same_workspace_capacity(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    manual = next(
        row
        for row in fixture.repository.list(fixture.owner, fixture.workspace)
        if row.poll_every_minutes is None
    )
    queue(replace(fixture, connection=manual))
    result = ConnectionJobs(connection_engine).enqueue_due_poll(fixture.policy)
    assert result is not None and result.state == "SKIPPED"
    assert result.error_code == "SOURCE_WORKSPACE_CAPACITY" and result.job_id is None


def test_worker_cannot_commit_slot_receipt_without_atomic_next_watermark(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    current = fixture.connection
    with pytest.raises(DBAPIError) as rejected, transaction(connection_engine) as session:
        session.add(
            SourcePollOccurrence(
                id=uuid4(),
                workspace_id=fixture.workspace,
                owner_user_id=fixture.owner,
                connection_id=current.id,
                connection_version=current.state_version,
                revocation_generation=current.revocation_generation,
                scope_hash=current.scope_hash,
                due_from=NOW,
                scheduled_for=NOW,
                state="SKIPPED",
                skipped_count=0,
                error_code="SOURCE_REQUEST_QUOTA_EXCEEDED",
                job_id=None,
                created_at=NOW,
            )
        )
    assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
    assert fixture.repository.list_poll_occurrences(fixture.owner, current.id) == []


def test_cancelling_dispatched_poll_fences_inflight_read_and_pauses_automatic_repetition(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    fixture = recurring(source_database)
    jobs = ConnectionJobs(connection_engine)
    assert jobs.enqueue_due_poll(fixture.policy) is not None
    dispatched = claim(jobs, fixture)
    assert jobs.mark_dispatched(dispatched.job.id, dispatched.lease_token)
    cancelled = fixture.repository.cancel_import(
        fixture.owner, dispatched.job.id, dispatched.job.state_version
    )
    assert cancelled.state == "CANCELLED" and cancelled.reservation_state == "CHARGED"
    assert jobs.checkpoint(dispatched.job.id, dispatched.lease_token) is None
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert current.state == "PAUSED" and current.next_poll_at is None
    source_clock(NOW + timedelta(hours=12))
    assert jobs.enqueue_due_poll(fixture.policy) is None
    with source_database.admin_engine.connect() as db:
        assert (
            db.scalar(select(SourceConnection.cursor).where(SourceConnection.id == current.id))
            is None
        )


def test_reaper_filters_healthy_jobs_before_bounded_candidate_limit(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    source_clock(NOW)
    healthy = [setup_source(source_database), setup_source(source_database)]
    identifiers = [queue(fixture) for fixture in healthy]
    source_clock(NOW + timedelta(seconds=1))
    expired = setup_source(source_database)
    queue(expired)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, expired)
    assert jobs.mark_dispatched(claimed.job.id, claimed.lease_token)
    source_clock(claimed.lease_expires_at + timedelta(seconds=1))
    assert jobs.reap(limit=2) >= 1
    assert expired.repository.get_job(expired.owner, claimed.job.id).state == "NEEDS_ATTENTION"
    assert all(
        fixture.repository.get_job(fixture.owner, identifier).state == "QUEUED"
        for fixture, identifier in zip(healthy, identifiers, strict=True)
    )
