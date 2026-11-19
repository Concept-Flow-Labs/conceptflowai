"""Pure source authority/budget/cursor checks; no account or database access."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine, Table, UniqueConstraint

from conceptflowai.artifacts.models import Artifact
from conceptflowai.connections import repository as module
from conceptflowai.connections.models import (
    ConnectionRequestWindow,
    ConnectionWorkspaceCapacity,
    SourceConnection,
    SourceImportFile,
    SourceImportJob,
    SourceImportJobFile,
)
from conceptflowai.connections.repository import (
    ConnectionInputError,
    ConnectionJobs,
    ImportFileSpec,
    ImportLimits,
    PolicyPin,
)
from conceptflowai.connections.source_types import SourceCursor, SourceItem, SourcePage
from conceptflowai.workflows.documents import canonical_hash

NOW = datetime(2026, 11, 19, 12, tzinfo=UTC)
IDENTITY = "a" * 64


def _connection(**updates: Any) -> SourceConnection:
    values = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "owner_user_id": uuid4(),
        "name": "Private source label",
        "provider": "imap",
        **asdict(PolicyPin("operator-imap", "b" * 64, IDENTITY, 1)),
        "collection_id": uuid4(),
        "collection_policy_version": 1,
        "collection_policy_hash": "c" * 64,
        "authorized_role": "builder",
        "start_mode": "existing",
        "state": "ACTIVE",
        "state_version": 2,
        "revocation_generation": 1,
        "expires_at": NOW + timedelta(days=30),
        "authorized_at": NOW,
        "replaces_connection_id": None,
        "cursor": None,
        "error_code": None,
        "idempotency_key": "create",
        "request_hash": "d" * 64,
        "created_at": NOW,
        "updated_at": NOW,
        "scope_hash": "0" * 64,
        **updates,
    }
    row = SourceConnection(**values)
    row.scope_hash = canonical_hash(module._scope(row))
    return row


def _job(connection: SourceConnection, **updates: Any) -> SourceImportJob:
    return SourceImportJob(
        **{
            "id": uuid4(),
            "workspace_id": connection.workspace_id,
            "owner_user_id": connection.owner_user_id,
            "connection_id": connection.id,
            "connection_version": connection.state_version,
            "revocation_generation": connection.revocation_generation,
            "scope_hash": connection.scope_hash,
            "state": "RUNNING",
            "state_version": 2,
            "retry_of_job_id": None,
            "attempts": 1,
            "request_allowance": 240,
            "max_active_imports": 1,
            "capacity_held": True,
            "request_day": NOW.date(),
            "reservation_state": "CHARGED",
            "dispatched_at": NOW,
            "cursor_before": connection.cursor,
            "cursor_after": None,
            "page_items": None,
            "page_started": False,
            "started_uids": [],
            "completed_uids": [],
            "inflight_uid": None,
            "file_count": 0,
            "total_bytes": 0,
            "error_code": None,
            "lease_token": uuid4(),
            "lease_expires_at": NOW + timedelta(seconds=60),
            "lease_epoch": 1,
            "worker_id": "test",
            "expires_at": NOW + timedelta(minutes=15),
            "idempotency_key": "import",
            "request_hash": "e" * 64,
            "created_at": NOW,
            "updated_at": NOW,
            "finished_at": None,
            **updates,
        }
    )


class _Session:
    files: list[SourceImportFile]

    def __init__(self) -> None:
        self.files = []
        self.canonical: SourceImportFile | None = None
        self.added: list[object] = []
        self.links: dict[tuple[Any, Any], SourceImportJobFile] = {}

    def flush(self) -> None:
        pass

    def scalars(self, _: Any) -> list[SourceImportFile]:
        return self.files

    def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if "count(" in str(statement):
            return len(self.files)
        return self.canonical

    def get(self, kind: Any, key: tuple[Any, Any]) -> SourceImportJobFile | None:
        return self.links.get(key)

    def add(self, value: object) -> None:
        self.added.append(value)
        if isinstance(value, SourceImportJobFile):
            self.links[(value.job_id, value.file_id)] = value
        elif isinstance(value, SourceImportFile):
            self.canonical = value


@pytest.fixture
def job_context(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ConnectionJobs, SourceConnection, SourceImportJob, _Session]:
    connection = _connection()
    job = _job(connection)
    session = _Session()

    @contextmanager
    def transaction(_: Any) -> Iterator[Any]:
        yield session

    monkeypatch.setattr(ConnectionJobs, "_transaction", transaction)
    monkeypatch.setattr(ConnectionJobs, "_locked", staticmethod(lambda *args: (connection, job)))
    monkeypatch.setattr(module, "_now", lambda _: NOW)
    monkeypatch.setattr(module, "_job_authorized", lambda *args: True)
    capacity = ConnectionWorkspaceCapacity(workspace_id=connection.workspace_id, active_imports=1)
    monkeypatch.setattr(module, "_capacity", lambda *args: capacity)
    return ConnectionJobs(cast(Engine, object())), connection, job, session


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("policy_id", "https://user:private@host"),
        ("policy_id", "../operator"),
        ("policy_hash", "x" * 64),
        ("source_identity", "private account address"),
        ("credential_version", 0),
        ("credential_version", True),
        ("daily_request_limit", 0),
        ("daily_request_limit", 10001),
        ("max_messages_per_import", 6),
        ("max_messages_per_import", True),
        ("max_import_bytes", 26_214_401),
        ("max_import_bytes", -1),
        ("grant_max_days", 91),
        ("requests_per_operation", 41),
    ],
)
def test_policy_pin_has_strict_bounded_metadata(field: str, value: Any) -> None:
    values = asdict(PolicyPin("operator", "b" * 64, IDENTITY, 1))
    values[field] = value
    with pytest.raises(ConnectionInputError) as failure:
        PolicyPin(**values)
    assert str(failure.value) == "CONNECTION_INPUT_INVALID"


def test_default_policy_captures_conservative_bundle_and_5000_daily_ceiling() -> None:
    pin = PolicyPin("operator", "b" * 64, IDENTITY, 1)
    assert pin.request_allowance == 240
    assert pin.daily_request_limit == 5000
    assert replace(pin, max_messages_per_import=1).request_allowance == 80


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_active_imports", 0),
        ("max_active_imports", 6),
        ("max_active_imports", True),
        ("max_connections", 101),
        ("max_items_per_collection", 1001),
        ("job_timeout_seconds", 59),
        ("job_timeout_seconds", 3601),
        ("upload_ttl_seconds", 29),
        ("upload_ttl_seconds", 901),
        ("artifact_retention_seconds", 899),
        ("artifact_retention_seconds", 30 * 86400 + 1),
    ],
)
def test_import_limits_are_bounded(field: str, value: Any) -> None:
    with pytest.raises(ConnectionInputError):
        ImportLimits(**{field: value})


def test_scope_binds_reviewed_start_mode_identity_collection_expiry_and_lineage() -> None:
    connection = _connection()
    original = module._scope(connection)
    for field, value in {
        "start_mode": "new_only",
        "source_identity": "f" * 64,
        "collection_policy_hash": "e" * 64,
        "credential_version": 2,
        "authorized_role": "admin",
        "max_import_bytes": 100,
        "expires_at": NOW + timedelta(days=1),
        "replaces_connection_id": uuid4(),
    }.items():
        old = getattr(connection, field)
        setattr(connection, field, value)
        assert module._scope(connection) != original
        setattr(connection, field, old)
    connection.cursor = asdict(SourceCursor(IDENTITY, 11, 99))
    connection.state_version += 1
    connection.revocation_generation += 1
    assert module._scope(connection) == original


def test_durable_page_budget_cannot_be_reset_by_reconstructing_a_broker(job_context: Any) -> None:
    jobs, _, job, _ = job_context
    assert jobs.begin_page(job.id, job.lease_token) is True
    assert jobs.begin_page(job.id, job.lease_token) is False
    assert job.page_started is True


def test_fifo_page_truncation_preserves_unread_snapshot_cursor(job_context: Any) -> None:
    jobs, connection, job, _ = job_context
    connection.max_import_bytes = 10
    job.page_started = True
    page = SourcePage(
        (SourceItem(IDENTITY, 11, 5, 6), SourceItem(IDENTITY, 11, 9, 6)),
        SourceCursor(IDENTITY, 11, 10, 100),
        100,
    )
    record = jobs.record_page(job.id, job.lease_token, page)
    assert record is not None
    assert record.page_items == [{"uid": 5, "size_bytes": 6}]
    assert record.cursor_after == asdict(SourceCursor(IDENTITY, 11, 6, 100))
    assert connection.cursor is None


def test_oversized_first_message_stops_without_silent_skip(job_context: Any) -> None:
    jobs, connection, job, _ = job_context
    connection.max_import_bytes = 10
    job.page_started = True
    page = SourcePage((SourceItem(IDENTITY, 11, 5, 11),), SourceCursor(IDENTITY, 11, 6), 5)
    record = jobs.record_page(job.id, job.lease_token, page)
    assert record is not None and record.state == "NEEDS_ATTENTION"
    assert record.error_code == "SOURCE_MESSAGE_LIMIT"
    assert record.cursor_after is None and connection.cursor is None
    assert record.reservation_state == "CHARGED"
    assert job.capacity_held is False


def test_bootstrap_stores_only_explicit_new_mail_watermark(job_context: Any) -> None:
    jobs, connection, job, _ = job_context
    connection.start_mode = "new_only"
    job.page_started = True
    record = jobs.record_bootstrap_cursor(job.id, job.lease_token, SourceCursor(IDENTITY, 11, 99))
    assert record is not None and record.page_items == []
    assert record.cursor_after == asdict(SourceCursor(IDENTITY, 11, 99))
    assert jobs.begin_message(job.id, job.lease_token, 1) is False
    assert connection.cursor is None


def test_message_reservations_are_durable_fifo_and_single_use(job_context: Any) -> None:
    jobs, _, job, _ = job_context
    job.page_items = [{"uid": 2, "size_bytes": 100}, {"uid": 4, "size_bytes": 100}]
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 5))
    assert jobs.begin_message(job.id, job.lease_token, 4) is False
    assert jobs.begin_message(job.id, job.lease_token, 2) is True
    assert jobs.begin_message(job.id, job.lease_token, 2) is False
    assert jobs.begin_message(job.id, job.lease_token, 4) is False
    assert jobs.complete_message(job.id, job.lease_token, 2, ()) is True
    assert jobs.begin_message(job.id, job.lease_token, 2) is False
    assert jobs.begin_message(job.id, job.lease_token, 4) is True
    assert jobs.complete_message(job.id, job.lease_token, 4, ()) is True
    assert jobs.wait_for_scan(job.id, job.lease_token) is True
    assert job.state == "WAITING_SCAN" and job.lease_token is None
    assert job.capacity_held is True


def test_incomplete_page_never_releases_scan_wait_or_cursor(job_context: Any) -> None:
    jobs, connection, job, _ = job_context
    job.page_items = [{"uid": 2, "size_bytes": 100}]
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 3))
    assert jobs.wait_for_scan(job.id, job.lease_token) is False
    assert connection.cursor is None


@pytest.mark.parametrize("uid", [True, 0, -1, 4_294_967_296, "1"])
def test_message_uid_is_not_coerced(job_context: Any, uid: Any) -> None:
    jobs, _, job, _ = job_context
    with pytest.raises(ConnectionInputError):
        jobs.begin_message(job.id, job.lease_token, uid)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("uid", True),
        ("uid", 0),
        ("uidvalidity", 4_294_967_296),
        ("source_identity", "private account"),
        ("part", "0"),
        ("part", "101"),
        ("part", "1."),
        ("part", ".1"),
        ("part", "1.1.1.1.1.1.1.1.1"),
        ("file_name", "../sales.csv"),
        ("file_name", "C:sales.csv"),
        ("file_name", "sales.csv\n"),
        ("media_type", "text/html"),
        ("sha256", "private-key-material"),
        ("size_bytes", True),
        ("size_bytes", 0),
    ],
)
def test_receipts_are_bounded_typed_metadata(field: str, value: Any) -> None:
    spec = ImportFileSpec(IDENTITY, 11, 1, "2", "sales.csv", "text/csv", "f" * 64, 100)
    with pytest.raises(ConnectionInputError, match="SOURCE_RECEIPT_INVALID"):
        module._validate_file(replace(spec, **{field: value}))


def test_full_unsigned_uid_range_and_bounded_mime_sections_are_retained() -> None:
    spec = ImportFileSpec(
        IDENTITY,
        4_294_967_295,
        4_294_967_295,
        "100.100",
        "sales.csv",
        "text/csv",
        "f" * 64,
        100,
    )
    module._validate_file(spec)
    assert str(SourceImportFile.__table__.c.uid.type) == "BIGINT"
    assert str(SourceImportFile.__table__.c.uidvalidity.type) == "BIGINT"
    assert str(SourceImportJob.__table__.c.inflight_uid.type) == "BIGINT"


def test_source_schema_has_no_credential_body_or_provider_endpoint_fields() -> None:
    for table in (
        SourceConnection.__table__,
        SourceImportJob.__table__,
        SourceImportFile.__table__,
    ):
        assert not (
            {"password", "token", "credential", "body", "data", "host", "url"} & set(table.c.keys())
        )
    table = cast(Table, SourceImportFile.__table__)
    artifact_fk = next(fk for fk in table.foreign_keys if fk.target_fullname == "artifacts.id")
    assert artifact_fk.deferrable and artifact_fk.initially == "DEFERRED"
    receipt = next(
        constraint
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_source_import_files_receipt"
    )
    assert [column.name for column in receipt.columns] == [
        "workspace_id",
        "owner_user_id",
        "collection_id",
        "source_identity",
        "uidvalidity",
        "uid",
        "part",
    ]


def test_dispatch_rebases_reserved_allowance_before_midnight_io(
    job_context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs, connection, job, _ = job_context
    previous_day = (NOW - timedelta(days=1)).date()
    old = ConnectionRequestWindow(
        workspace_id=connection.workspace_id,
        policy_id=connection.policy_id,
        day=previous_day,
        daily_limit=5000,
        reserved_requests=240,
        charged_unknown_requests=0,
    )
    current = ConnectionRequestWindow(
        workspace_id=connection.workspace_id,
        policy_id=connection.policy_id,
        day=NOW.date(),
        daily_limit=5000,
        reserved_requests=0,
        charged_unknown_requests=0,
    )
    job.request_day, job.reservation_state, job.dispatched_at = previous_day, "RESERVED", None
    monkeypatch.setattr(
        module,
        "_request_window",
        lambda session, connection, day, **kwargs: old if day == previous_day else current,
    )
    assert jobs.mark_dispatched(job.id, job.lease_token) is True
    assert old.reserved_requests == 0
    assert current.reserved_requests == 0 and current.charged_unknown_requests == 240
    assert job.request_day == NOW.date() and job.reservation_state == "CHARGED"
    assert job.dispatched_at == NOW


def test_midnight_quota_block_releases_never_dispatched_reservation(
    job_context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs, connection, job, _ = job_context
    previous_day = (NOW - timedelta(days=1)).date()
    old = ConnectionRequestWindow(
        workspace_id=connection.workspace_id,
        policy_id=connection.policy_id,
        day=previous_day,
        daily_limit=5000,
        reserved_requests=240,
        charged_unknown_requests=0,
    )
    current = ConnectionRequestWindow(
        workspace_id=connection.workspace_id,
        policy_id=connection.policy_id,
        day=NOW.date(),
        daily_limit=5000,
        reserved_requests=0,
        charged_unknown_requests=4800,
    )
    job.request_day, job.reservation_state, job.dispatched_at = previous_day, "RESERVED", None
    monkeypatch.setattr(
        module,
        "_request_window",
        lambda session, connection, day, **kwargs: old if day == previous_day else current,
    )
    assert jobs.mark_dispatched(job.id, job.lease_token) is False
    assert old.reserved_requests == 0 and current.charged_unknown_requests == 4800
    assert job.reservation_state == "RELEASED" and job.dispatched_at is None
    assert job.state == "FAILED" and job.capacity_held is False


def _canonical_file(connection: SourceConnection, spec: ImportFileSpec) -> SourceImportFile:
    return SourceImportFile(
        id=uuid4(),
        workspace_id=connection.workspace_id,
        owner_user_id=connection.owner_user_id,
        collection_id=connection.collection_id,
        first_connection_id=uuid4(),
        first_job_id=uuid4(),
        source_identity=spec.source_identity,
        uidvalidity=spec.uidvalidity,
        uid=spec.uid,
        part=spec.part,
        receipt_hash=canonical_hash(asdict(spec)),
        artifact_id=uuid4(),
        artifact_ref_id=None,
        file_name=spec.file_name,
        media_type=spec.media_type,
        sha256=spec.sha256,
        size_bytes=spec.size_bytes,
        object_version_id="old-native-version",
        state="ENROLLED",
        input_item_id=uuid4(),
        error_code=None,
        created_at=NOW - timedelta(days=1),
    )


def test_reconnect_reuses_exact_receipt_without_duplicate_enrollment_and_counts_job_bytes(
    job_context: Any,
) -> None:
    jobs, connection, job, session = job_context
    spec = ImportFileSpec(IDENTITY, 11, 1, "2", "sales.csv", "text/csv", "f" * 64, 100)
    previous = _canonical_file(connection, spec)
    session.canonical = previous
    job.inflight_uid = 1
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 2))
    record = jobs.stage_file(job.id, job.lease_token, spec)
    assert record is not None
    assert record.id == previous.id and record.input_item_id == previous.input_item_id
    assert record.first_connection_id != connection.id
    assert job.file_count == 1 and job.total_bytes == 100
    assert not any(isinstance(value, Artifact) for value in session.added)
    # A repeated local call does not double-count or duplicate the association.
    assert jobs.stage_file(job.id, job.lease_token, spec) == record
    assert job.file_count == 1 and job.total_bytes == 100


def test_same_logical_receipt_with_different_content_is_not_overwritten(job_context: Any) -> None:
    jobs, connection, job, session = job_context
    spec = ImportFileSpec(IDENTITY, 11, 1, "2", "sales.csv", "text/csv", "f" * 64, 100)
    previous = _canonical_file(connection, spec)
    session.canonical = previous
    job.inflight_uid = 1
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 2))
    with pytest.raises(ConnectionInputError, match="SOURCE_RECEIPT_CONFLICT"):
        jobs.stage_file(job.id, job.lease_token, replace(spec, sha256="e" * 64))
    assert previous.sha256 == "f" * 64
    assert job.total_bytes == 0 and session.added == []


def test_reused_receipt_still_obeys_remaining_import_byte_cap(job_context: Any) -> None:
    jobs, connection, job, session = job_context
    spec = ImportFileSpec(IDENTITY, 11, 1, "2", "sales.csv", "text/csv", "f" * 64, 100)
    session.canonical = _canonical_file(connection, spec)
    connection.max_import_bytes = 150
    job.total_bytes, job.inflight_uid = 100, 1
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 2))
    with pytest.raises(ConnectionInputError, match="SOURCE_ATTACHMENT_LIMIT"):
        jobs.stage_file(job.id, job.lease_token, spec)
    assert job.total_bytes == 100


def test_new_file_creates_exact_private_upload_after_source_receipt_and_link(
    job_context: Any,
) -> None:
    jobs, connection, job, session = job_context
    spec = ImportFileSpec(IDENTITY, 11, 1, "2", "sales.csv", "text/csv", "f" * 64, 100)
    job.inflight_uid = 1
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 2))
    record = jobs.stage_file(job.id, job.lease_token, spec)
    assert record is not None
    assert [type(value) for value in session.added] == [
        SourceImportFile,
        SourceImportJobFile,
        Artifact,
    ]
    artifact = session.added[-1]
    assert isinstance(artifact, Artifact)
    assert artifact.id == record.artifact_id
    assert artifact.object_key == f"artifacts/{connection.workspace_id}/{artifact.id}"
    assert artifact.origin == "UPLOAD" and artifact.profile == "csv-upload-v1"
    assert artifact.state == "UPLOADING" and artifact.object_version_id is None
    assert (
        artifact.expected_sha256 == spec.sha256 and artifact.expected_size_bytes == spec.size_bytes
    )
    assert artifact.upload_expires_at <= job.expires_at
    assert artifact.idempotency_key == "source:" + str(record.id)


def test_checkpoint_mints_only_the_persisted_operation_and_remaining_byte_bound(
    job_context: Any,
) -> None:
    jobs, connection, job, _ = job_context
    authority = jobs.checkpoint(job.id, job.lease_token)
    assert (
        authority is not None and authority.page_available is False and authority.max_messages == 0
    )
    assert jobs.begin_page(job.id, job.lease_token)
    authority = jobs.checkpoint(job.id, job.lease_token)
    assert authority is not None and authority.page_available and authority.inflight_uid is None
    assert authority.max_messages == connection.max_messages_per_import
    jobs.record_page(
        job.id,
        job.lease_token,
        SourcePage((SourceItem(IDENTITY, 11, 1, 1000),), SourceCursor(IDENTITY, 11, 2), 1),
    )
    authority = jobs.checkpoint(job.id, job.lease_token)
    assert authority is not None and not authority.page_available and authority.max_messages == 0
    assert jobs.begin_message(job.id, job.lease_token, 1)
    job.total_bytes = 100
    authority = jobs.checkpoint(job.id, job.lease_token)
    assert authority is not None
    assert (authority.inflight_uid, authority.uidvalidity, authority.max_messages) == (1, 11, 1)
    assert authority.max_bytes == connection.max_import_bytes - 100
    assert not authority.page_available


def test_bootstrap_authority_cannot_be_used_for_a_message(job_context: Any) -> None:
    jobs, connection, job, _ = job_context
    connection.start_mode = "new_only"
    assert jobs.begin_page(job.id, job.lease_token)
    authority = jobs.checkpoint(job.id, job.lease_token)
    assert authority is not None and authority.mode == "bootstrap"
    assert authority.max_messages == 0 and authority.inflight_uid is None
    assert authority.page_available


def test_upload_intent_caps_authority_by_original_upload_window(
    job_context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs, connection, job, session = job_context
    spec = ImportFileSpec(IDENTITY, 11, 1, "2", "sales.csv", "text/csv", "f" * 64, 100)
    job.inflight_uid = 1
    job.cursor_after = asdict(SourceCursor(IDENTITY, 11, 2))
    record = jobs.stage_file(job.id, job.lease_token, spec)
    assert record is not None
    file = session.canonical
    assert file is not None
    artifact = next(value for value in session.added if isinstance(value, Artifact))
    artifact.upload_expires_at = NOW + timedelta(seconds=5)
    monkeypatch.setattr(module, "_file_for_job", lambda *args: file)
    monkeypatch.setattr(module, "_artifact_metadata", lambda *args: artifact)
    intent = jobs.upload_intent(job.id, job.lease_token, file.id)
    assert intent is not None and intent.file == record
    assert intent.expires_at == NOW + timedelta(seconds=5)
    assert str(job.lease_token) not in repr(intent)
    artifact.upload_expires_at = NOW - timedelta(seconds=1)
    assert jobs.upload_intent(job.id, job.lease_token, file.id) is None


def test_connection_transactions_use_local_bounded_sql_waits() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    class Session:
        def execute(self, statement: Any, values: dict[str, str]) -> None:
            calls.append((str(statement), values))

    module._bound_transaction(cast(Any, Session()))
    assert len(calls) == 1
    query, values = calls[0]
    assert values == {"lock_timeout": "2s", "statement_timeout": "5s"}
    assert "set_config('lock_timeout',:lock_timeout,true)" in query
    assert "set_config('statement_timeout',:statement_timeout,true)" in query
