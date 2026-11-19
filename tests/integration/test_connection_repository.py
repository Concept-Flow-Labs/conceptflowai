"""Isolated PostgreSQL source authority; synthetic receipts and scanner bytes only."""

import hashlib
import os
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactJobs
from conceptflowai.artifacts.scan import scan_csv
from conceptflowai.connections.models import (
    ConnectionRequestWindow,
    ConnectionWorkspaceCapacity,
    SourceImportJob,
)
from conceptflowai.connections.repository import (
    ConnectionCapacityError,
    ConnectionConflictError,
    ConnectionIdempotencyConflict,
    ConnectionJobs,
    ConnectionNotFoundError,
    ConnectionRecord,
    ConnectionSpec,
    ConnectionsRepository,
    ImportClaim,
    ImportFileRecord,
    ImportFileSpec,
    ImportLimits,
    PolicyPin,
)
from conceptflowai.connections.source_types import SourceCursor, SourceItem, SourcePage
from conceptflowai.db import create_database_engine
from conceptflowai.scheduling.models import InputItem
from conceptflowai.scheduling.repository import CollectionSpec, SchedulingRepository
from conceptflowai.tenancy.models import Membership, User
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_tenancy import provision_personal

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("CONNECTION_DATABASE_URL")
        or re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None,
        reason="Use the isolated integration harness with its private connection worker URL.",
    ),
]
DATA = b"region,revenue\nWest,1.25\n"
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.fixture(scope="module")
def source_database() -> Iterator[IdentityDatabase]:
    # Keep retained immutable receipts away from other modules' janitor fixtures.
    with disposable_identity_database() as database:
        yield database


def _engine(variable: str, database: IdentityDatabase) -> Engine:
    configured = os.environ.get(variable)
    if not configured:
        pytest.fail("The isolated source test environment is incomplete")
    return create_database_engine(
        make_url(configured)
        .set(database=database.runtime_engine.url.database)
        .render_as_string(hide_password=False)
    )


@pytest.fixture(scope="module")
def connection_engine(source_database: IdentityDatabase) -> Iterator[Engine]:
    engine = _engine("CONNECTION_DATABASE_URL", source_database)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def source_scanner_engine(source_database: IdentityDatabase) -> Iterator[Engine]:
    engine = _engine("ARTIFACT_DATABASE_URL", source_database)
    try:
        yield engine
    finally:
        engine.dispose()


@dataclass(frozen=True)
class SourceFixture:
    owner: UUID
    workspace: UUID
    outsider: UUID
    other_workspace: UUID
    repository: ConnectionsRepository
    collection_id: UUID
    policy: PolicyPin
    connection: ConnectionRecord


def setup_source(
    database: IdentityDatabase,
    *,
    start_mode: Literal["new_only", "existing"] = "existing",
    daily_limit: int = 5000,
    max_bytes: int = 26_214_400,
) -> SourceFixture:
    owner, workspace, outsider, other = (uuid4() for _ in range(4))
    provision_personal(database.runtime_engine, owner, workspace, owner.hex)
    provision_personal(database.runtime_engine, outsider, other, outsider.hex)
    collection = SchedulingRepository(database.runtime_engine).create_collection(
        owner,
        workspace,
        CollectionSpec("Source fixture", required_columns=("region", "revenue")),
        uuid4().hex,
        "b" * 64,
    )
    policy = PolicyPin(
        "fixture-" + uuid4().hex,
        "a" * 64,
        hashlib.sha256(uuid4().bytes).hexdigest(),
        1,
        daily_request_limit=daily_limit,
        max_import_bytes=max_bytes,
    )
    repository = ConnectionsRepository(database.runtime_engine)
    connection = repository.create(
        owner,
        workspace,
        ConnectionSpec(
            "Synthetic readonly account",
            collection.id,
            collection.policy_version,
            collection.policy_hash,
            policy,
            start_mode=start_mode,
        ),
        uuid4().hex,
        "c" * 64,
    )
    connection = repository.activate(
        owner, connection.id, connection.state_version, connection.scope_hash, policy
    )
    return SourceFixture(
        owner, workspace, outsider, other, repository, collection.id, policy, connection
    )


def queue(
    fixture: SourceFixture, *, key: str | None = None, limits: ImportLimits | None = None
) -> UUID:
    return fixture.repository.queue_import(
        fixture.owner,
        fixture.connection.id,
        fixture.connection.state_version,
        key or uuid4().hex,
        "d" * 64,
        limits=limits or ImportLimits(),
    ).id


def claim(jobs: ConnectionJobs, fixture: SourceFixture) -> ImportClaim:
    result = jobs.claim(fixture.policy, "synthetic-source-test")
    assert result is not None
    return result


def stage(jobs: ConnectionJobs, claimed: ImportClaim) -> ImportFileRecord:
    job, token, identity = claimed.job, claimed.lease_token, claimed.connection.source_identity
    assert jobs.mark_dispatched(job.id, token)
    assert jobs.begin_page(job.id, token)
    authority = jobs.checkpoint(job.id, token)
    assert authority is not None and authority.page_available
    recorded = jobs.record_page(
        job.id,
        token,
        SourcePage((SourceItem(identity, 11, 1, 1000),), SourceCursor(identity, 11, 2), 1),
    )
    assert recorded is not None and recorded.state == "RUNNING"
    assert jobs.begin_message(job.id, token, 1)
    file = jobs.stage_file(
        job.id,
        token,
        ImportFileSpec(identity, 11, 1, "2", "sales.csv", "text/csv", DIGEST, len(DATA)),
    )
    assert file is not None
    if file.state == "STAGING":
        assert jobs.upload_intent(job.id, token, file.id) is not None
        assert jobs.bind_uploaded(job.id, token, file.id, "native-" + uuid4().hex)
    assert jobs.complete_message(job.id, token, 1, ("2",))
    assert jobs.wait_for_scan(job.id, token)
    return file


def scan_ready(database: IdentityDatabase, scanner: Engine, file: ImportFileRecord) -> None:
    lease = uuid4()
    # Install only the scanner claim for this exact synthetic file, avoiding
    # other tests' queues. No guard is disabled; completion uses the real role.
    with database.admin_engine.begin() as connection:
        connection.execute(
            update(Artifact)
            .where(Artifact.id == file.artifact_id)
            .values(
                state="SCANNING",
                attempts=1,
                lease_token=lease,
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
        )
    result = scan_csv(DATA, expected_size=len(DATA), expected_sha256=DIGEST)
    assert ArtifactJobs(scanner).finish(
        file.artifact_id,
        lease,
        preview=result.preview,
        sha256=result.sha256,
        size_bytes=result.size_bytes,
        scan_policy=result.policy,
    )


def finish(jobs: ConnectionJobs, fixture: SourceFixture) -> UUID:
    final = jobs.claim_finalization(fixture.policy, "synthetic-finalizer")
    assert final is not None
    result = jobs.finalize(final.job.id, final.lease_token)
    assert result is not None and result.state == "SUCCEEDED"
    files = fixture.repository.list_files(fixture.owner, final.job.id)
    assert len(files) == 1 and files[0].input_item_id is not None
    return files[0].input_item_id


def test_owner_scope_exact_review_and_irrevocable_grant(source_database: IdentityDatabase) -> None:
    fixture = setup_source(source_database)
    repo, row = fixture.repository, fixture.connection
    with pytest.raises(ConnectionNotFoundError):
        repo.get(fixture.outsider, row.id)
    with pytest.raises(ConnectionConflictError):
        repo.activate(fixture.owner, row.id, row.state_version, "0" * 64, fixture.policy)
    paused = repo.pause(fixture.owner, row.id, row.state_version)
    assert paused.revocation_generation == row.revocation_generation + 1
    resumed = repo.activate(
        fixture.owner, row.id, paused.state_version, paused.scope_hash, fixture.policy
    )
    assert resumed.expires_at == row.expires_at
    revoked = repo.revoke(fixture.owner, row.id, resumed.state_version)
    with pytest.raises(ConnectionConflictError):
        repo.activate(
            fixture.owner, row.id, revoked.state_version, revoked.scope_hash, fixture.policy
        )


def test_worker_has_no_identity_email_session_workflow_or_broad_artifact_read(
    connection_engine: Engine,
) -> None:
    with connection_engine.connect() as connection:
        for table in (
            "users",
            "auth_sessions",
            "workflow_drafts",
            "workflow_revisions",
            "workflows",
        ):
            assert not connection.scalar(
                text("SELECT has_table_privilege(current_user,:table,'SELECT')"), {"table": table}
            )
        assert not connection.scalar(
            text("SELECT has_column_privilege(current_user,'users','email','SELECT')")
        )
        assert not connection.scalar(
            text("SELECT has_column_privilege(current_user,'artifacts','preview','SELECT')")
        )
        assert not connection.scalar(
            text("SELECT has_schema_privilege(current_user,'public','CREATE')")
        )
    with pytest.raises(DBAPIError), connection_engine.begin() as connection:
        connection.execute(text("SELECT email FROM users"))


def test_one_active_job_is_durable_idempotent_and_capacity_is_shared(
    source_database: IdentityDatabase,
) -> None:
    fixture = setup_source(source_database)
    first = queue(fixture, key="same-import")
    assert queue(fixture, key="same-import") == first
    with pytest.raises(ConnectionCapacityError):
        queue(fixture)
    with pytest.raises(ConnectionIdempotencyConflict):
        fixture.repository.queue_import(
            fixture.owner,
            fixture.connection.id,
            fixture.connection.state_version,
            "same-import",
            "e" * 64,
        )
    with source_database.admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(ConnectionWorkspaceCapacity.active_imports).where(
                    ConnectionWorkspaceCapacity.workspace_id == fixture.workspace
                )
            )
            == 1
        )


def test_simultaneous_imports_share_one_workspace_slot(source_database: IdentityDatabase) -> None:
    fixture = setup_source(source_database)

    def submit(_: int) -> UUID | None:
        try:
            return queue(fixture)
        except ConnectionCapacityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(submit, range(2)))
    assert sum(value is not None for value in outcomes) == 1


def test_complete_import_waits_for_scanner_then_pins_exact_source_receipt(
    source_database: IdentityDatabase, connection_engine: Engine, source_scanner_engine: Engine
) -> None:
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, fixture)
    file = stage(jobs, claimed)
    waiting = fixture.repository.get_job(fixture.owner, claimed.job.id)
    assert waiting.state == "WAITING_SCAN"
    assert jobs.claim_finalization(fixture.policy, "early") is None
    with source_database.admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(ConnectionWorkspaceCapacity.active_imports).where(
                    ConnectionWorkspaceCapacity.workspace_id == fixture.workspace
                )
            )
            == 1
        )
        assert (
            connection.scalar(
                select(SourceImportJob.lease_token).where(SourceImportJob.id == waiting.id)
            )
            is None
        )
    scan_ready(source_database, source_scanner_engine, file)
    item_id = finish(jobs, fixture)
    with source_database.admin_engine.connect() as connection:
        row = connection.execute(select(InputItem).where(InputItem.id == item_id)).mappings().one()
        assert row["artifact_sha256"] == DIGEST and row["artifact_size_bytes"] == len(DATA)
        assert row["columns"] == ["region", "revenue"] and row["row_count"] == 1
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert current.cursor == {
        "source_identity": fixture.policy.source_identity,
        "uidvalidity": 11,
        "next_uid": 2,
        "scan_upper_uid": None,
    }


def test_replacement_grant_reuses_artifact_and_existing_input_receipt(
    source_database: IdentityDatabase, connection_engine: Engine, source_scanner_engine: Engine
) -> None:
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    file = stage(jobs, claim(jobs, fixture))
    scan_ready(source_database, source_scanner_engine, file)
    previous_item = finish(jobs, fixture)
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    revoked = fixture.repository.revoke(fixture.owner, current.id, current.state_version)
    collection = SchedulingRepository(source_database.runtime_engine).get_collection(
        fixture.owner, fixture.collection_id
    )
    replacement = fixture.repository.create(
        fixture.owner,
        fixture.workspace,
        ConnectionSpec(
            "Replacement",
            collection.id,
            collection.policy_version,
            collection.policy_hash,
            fixture.policy,
            start_mode="existing",
            replaces_connection_id=revoked.id,
        ),
        uuid4().hex,
        "f" * 64,
    )
    replacement = fixture.repository.activate(
        fixture.owner,
        replacement.id,
        replacement.state_version,
        replacement.scope_hash,
        fixture.policy,
    )
    next_fixture = SourceFixture(
        fixture.owner,
        fixture.workspace,
        fixture.outsider,
        fixture.other_workspace,
        fixture.repository,
        fixture.collection_id,
        fixture.policy,
        replacement,
    )
    queue(next_fixture)
    reused = stage(jobs, claim(jobs, next_fixture))
    assert reused.id == file.id and reused.artifact_id == file.artifact_id
    assert reused.first_connection_id == fixture.connection.id
    assert finish(jobs, next_fixture) == previous_item
    with source_database.admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(func.count())
                .select_from(InputItem)
                .where(InputItem.collection_id == fixture.collection_id)
            )
            == 1
        )


@pytest.mark.parametrize("cause", ["deactivate", "role-change"])
def test_identity_revocation_is_permanent_even_after_account_or_role_restoration(
    source_database: IdentityDatabase, connection_engine: Engine, cause: str
) -> None:
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, fixture)
    assert jobs.checkpoint(claimed.job.id, claimed.lease_token) is not None
    with source_database.admin_engine.begin() as connection:
        if cause == "deactivate":
            connection.execute(update(User).where(User.id == fixture.owner).values(active=False))
            connection.execute(update(User).where(User.id == fixture.owner).values(active=True))
        else:
            connection.execute(
                update(Membership)
                .where(
                    Membership.workspace_id == fixture.workspace,
                    Membership.user_id == fixture.owner,
                )
                .values(role="viewer")
            )
            connection.execute(
                update(Membership)
                .where(
                    Membership.workspace_id == fixture.workspace,
                    Membership.user_id == fixture.owner,
                )
                .values(role="owner")
            )
    assert jobs.checkpoint(claimed.job.id, claimed.lease_token) is None
    current = fixture.repository.get(fixture.owner, fixture.connection.id)
    assert (
        current.state == "REVOKED"
        and current.revocation_generation > fixture.connection.revocation_generation
    )


def test_dispatched_expired_lease_never_retries_and_keeps_unknown_charge(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, fixture)
    assert jobs.mark_dispatched(claimed.job.id, claimed.lease_token)
    source_clock(claimed.lease_expires_at + timedelta(seconds=1))
    assert jobs.reap() >= 1
    assert jobs.claim(fixture.policy, "must-not-retry") is None
    result = fixture.repository.get_job(fixture.owner, claimed.job.id)
    assert result.state == "NEEDS_ATTENTION" and result.reservation_state == "CHARGED"
    with source_database.admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(ConnectionRequestWindow.charged_unknown_requests).where(
                    ConnectionRequestWindow.workspace_id == fixture.workspace,
                    ConnectionRequestWindow.policy_id == fixture.policy.policy_id,
                )
            )
            == claimed.job.request_allowance
        )


def test_cancelled_undispatched_claim_releases_reservation_and_fences_old_token(
    source_database: IdentityDatabase, connection_engine: Engine
) -> None:
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, fixture)
    cancelled = fixture.repository.cancel_import(
        fixture.owner, claimed.job.id, claimed.job.state_version
    )
    assert cancelled.state == "CANCELLED" and cancelled.reservation_state == "RELEASED"
    assert not jobs.mark_dispatched(claimed.job.id, claimed.lease_token)
    assert jobs.checkpoint(claimed.job.id, claimed.lease_token) is None


@pytest.fixture
def source_clock(source_database: IdentityDatabase) -> Iterator[Callable[[datetime], None]]:
    with source_database.admin_engine.connect() as connection:
        original = connection.scalar(
            text("SELECT pg_get_functiondef('public.connection_clock()'::regprocedure)")
        )
    assert isinstance(original, str)

    def set_clock(value: datetime) -> None:
        assert value.utcoffset() is not None
        with source_database.admin_engine.begin() as connection:
            literal = connection.scalar(
                text("SELECT quote_literal(CAST(:value AS timestamptz))"), {"value": value}
            )
            assert isinstance(literal, str)
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION public.connection_clock() RETURNS timestamptz "
                    "LANGUAGE sql VOLATILE SET search_path=pg_catalog AS $$ SELECT "
                    + literal
                    + "::timestamptz $$"
                )
            )

    try:
        yield set_clock
    finally:
        with source_database.admin_engine.begin() as connection:
            connection.execute(text(original))


def _finish_empty(jobs: ConnectionJobs, fixture: SourceFixture) -> None:
    claimed = claim(jobs, fixture)
    job_id, token = claimed.job.id, claimed.lease_token
    assert jobs.mark_dispatched(job_id, token) and jobs.begin_page(job_id, token)
    assert jobs.record_page(
        job_id, token, SourcePage((), SourceCursor(fixture.policy.source_identity, 11, 1), 0)
    )
    assert jobs.wait_for_scan(job_id, token)
    final = jobs.claim_finalization(fixture.policy, "empty-finalizer")
    assert final is not None
    result = jobs.finalize(final.job.id, final.lease_token)
    assert result is not None and result.state == "SUCCEEDED"


def test_first_dispatch_moves_reserved_budget_to_the_actual_utc_day(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    before = datetime.now(UTC).replace(hour=23, minute=59, second=59, microsecond=0)
    source_clock(before)
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, fixture)
    source_clock(before + timedelta(seconds=2))
    assert jobs.mark_dispatched(claimed.job.id, claimed.lease_token)
    result = fixture.repository.get_job(fixture.owner, claimed.job.id)
    assert result.request_day == (before + timedelta(days=1)).date()
    assert result.reservation_state == "CHARGED"
    with source_database.admin_engine.connect() as connection:
        windows = list(
            connection.execute(
                select(ConnectionRequestWindow).where(
                    ConnectionRequestWindow.workspace_id == fixture.workspace,
                    ConnectionRequestWindow.policy_id == fixture.policy.policy_id,
                )
            ).mappings()
        )
    assert len(windows) == 2
    assert all(window["reserved_requests"] == 0 for window in windows)
    assert (
        sum(window["charged_unknown_requests"] for window in windows)
        == claimed.job.request_allowance
    )


def test_midnight_full_new_day_blocks_dispatch_and_releases_only_the_old_reservation(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
) -> None:
    before = datetime.now(UTC).replace(hour=23, minute=59, second=59, microsecond=0)
    source_clock(before)
    fixture = setup_source(source_database)
    limits = ImportLimits(max_active_imports=5)
    queue(fixture, limits=limits)
    jobs = ConnectionJobs(connection_engine, limits)
    pending = claim(jobs, fixture)
    source_clock(before + timedelta(seconds=2))
    collection = SchedulingRepository(source_database.runtime_engine).get_collection(
        fixture.owner, fixture.collection_id
    )
    parallel = fixture.repository.create(
        fixture.owner,
        fixture.workspace,
        ConnectionSpec(
            "Concurrent same-policy fixture",
            collection.id,
            collection.policy_version,
            collection.policy_hash,
            fixture.policy,
            start_mode="existing",
        ),
        uuid4().hex,
        "e" * 64,
    )
    parallel = fixture.repository.activate(
        fixture.owner, parallel.id, parallel.state_version, parallel.scope_hash, fixture.policy
    )
    other = SourceFixture(
        fixture.owner,
        fixture.workspace,
        fixture.outsider,
        fixture.other_workspace,
        fixture.repository,
        fixture.collection_id,
        fixture.policy,
        parallel,
    )
    # Spend valid complete jobs rather than fabricating a quota counter or
    # weakening the SQL ledger guard. Twenty 240-request bundles use 4800/5000.
    for _ in range(20):
        queue(other, limits=limits)
        _finish_empty(jobs, other)
    assert not jobs.mark_dispatched(pending.job.id, pending.lease_token)
    result = fixture.repository.get_job(fixture.owner, pending.job.id)
    assert result.state == "FAILED" and result.error_code == "SOURCE_REQUEST_QUOTA_EXCEEDED"
    assert result.dispatched_at is None and result.reservation_state == "RELEASED"
    with source_database.admin_engine.connect() as connection:
        windows = list(
            connection.execute(
                select(ConnectionRequestWindow).where(
                    ConnectionRequestWindow.workspace_id == fixture.workspace,
                    ConnectionRequestWindow.policy_id == fixture.policy.policy_id,
                )
            ).mappings()
        )
    assert sum(window["reserved_requests"] for window in windows) == 0
    assert sum(window["charged_unknown_requests"] for window in windows) == 4800


@pytest.mark.parametrize("boundary", ["checkpoint", "owner-pause"])
def test_identity_revocation_barrier_has_a_bounded_sql_lock_wait(
    source_database: IdentityDatabase, connection_engine: Engine, boundary: str
) -> None:
    fixture = setup_source(source_database)
    queue(fixture)
    jobs = ConnectionJobs(connection_engine)
    claimed = claim(jobs, fixture)
    blocker = source_database.admin_engine.connect()
    held = blocker.begin()
    try:
        blocker.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended('connection-identity-authority-v1',0))"
            )
        )
        started = monotonic()
        with pytest.raises(DBAPIError) as failure:
            if boundary == "checkpoint":
                jobs.checkpoint(claimed.job.id, claimed.lease_token)
            else:
                fixture.repository.pause(
                    fixture.owner, fixture.connection.id, fixture.connection.state_version
                )
        assert getattr(failure.value.orig, "sqlstate", None) == "55P03"
        assert 1.5 <= monotonic() - started < 10
    finally:
        held.rollback()
        blocker.close()
    # SET LOCAL cannot leak these waits to the next pooled borrower.
    engine = connection_engine if boundary == "checkpoint" else source_database.runtime_engine
    with engine.connect() as connection:
        assert connection.scalar(text("SHOW lock_timeout")) == "0"
        assert connection.scalar(text("SHOW statement_timeout")) == "0"
