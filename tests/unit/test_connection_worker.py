"""Worker handoff and uncertain IO must never bypass source/scanner authority."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from conceptflowai.artifacts.storage import ObjectStorage, StorageError, StoredObject
from conceptflowai.config import ConnectionWorkerSettings
from conceptflowai.connections.broker import ImapReadBroker
from conceptflowai.connections.repository import (
    ConnectionJobs,
    ConnectionRecord,
    ImportClaim,
    ImportFileRecord,
    ImportJobRecord,
    SourceUploadIntent,
    _record,
)
from conceptflowai.connections.source_types import SourceError
from conceptflowai.connections.worker import ConnectionWorker, put_source
from tests.unit.test_connection_broker import DATA, NOW, harness
from tests.unit.test_connection_repository import _connection, _job


def upload() -> tuple[SourceUploadIntent, Any, Mock, Mock]:
    broker, transport, _, _ = harness()
    part = transport.read_item.return_value[0]
    receipt = part.receipt
    artifact_id = uuid4()
    file = ImportFileRecord(
        id=uuid4(),
        workspace_id=broker.authority.workspace_id,
        owner_user_id=broker.authority.actor_user_id,
        collection_id=broker.authority.collection_id,
        first_connection_id=broker.authority.connection_id,
        first_job_id=broker.authority.job_id,
        source_identity=receipt.source_identity,
        uidvalidity=7,
        uid=42,
        part="2",
        receipt_hash="a" * 64,
        artifact_id=artifact_id,
        object_key=f"artifacts/{broker.authority.workspace_id}/{artifact_id}",
        file_name="sales.csv",
        media_type=part.media_type,
        sha256=receipt.sha256,
        size_bytes=len(DATA),
        object_version_id=None,
        state="STAGING",
        input_item_id=None,
        error_code=None,
        created_at=NOW,
    )
    intent = SourceUploadIntent(
        file, broker.authority.job_id, broker.authority.lease_token, NOW + timedelta(seconds=60)
    )
    storage = Mock(spec=ObjectStorage)
    storage.put_source.return_value = StoredObject(
        file.object_key, "exact-v1", len(DATA), file.media_type, NOW
    )
    return intent, part, storage, Mock(return_value=intent)


def test_exact_upload_is_fenced_before_and_after_io() -> None:
    intent, part, storage, checkpoint = upload()
    assert put_source(storage, intent, part, checkpoint, clock=lambda: NOW) == "exact-v1"
    storage.put_source.assert_called_once_with(intent.file.object_key, DATA, part.media_type)
    assert checkpoint.call_count == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("object_key", "artifacts/foreign/key"),
        ("state", "ENROLLED"),
        ("sha256", "b" * 64),
        ("size_bytes", 1),
        ("object_version_id", "old-v1"),
        ("uidvalidity", 8),
        ("part", "3"),
        ("file_name", "other.csv"),
    ],
)
def test_changed_upload_receipt_never_dispatches_put(field: str, value: Any) -> None:
    intent, part, storage, checkpoint = upload()
    intent = replace(intent, file=replace(intent.file, **{field: value}))
    checkpoint.return_value = intent
    with pytest.raises(SourceError, match="SOURCE_RECEIPT_INVALID"):
        put_source(storage, intent, part, checkpoint, clock=lambda: NOW)
    storage.put_source.assert_not_called()


def test_revocation_during_put_discards_version_and_never_retries() -> None:
    intent, part, storage, checkpoint = upload()
    checkpoint.side_effect = [intent, None]
    with pytest.raises(SourceError, match="SOURCE_AUTHORIZATION_REVOKED"):
        put_source(storage, intent, part, checkpoint, clock=lambda: NOW)
    storage.put_source.assert_called_once()


def worker() -> tuple[ConnectionWorker, Mock, ImportClaim, Mock]:
    source, _, _, _ = harness()
    settings = ConnectionWorkerSettings(
        _env_file=None,
        connection_database_url="postgresql://fixture:fixture@localhost/fixture",
        connections_enabled=True,
        connection_providers=(source.policy,),
        object_store_endpoint="http://localhost:9000",
        object_store_bucket="private-fixture",
        OBJECT_STORE_CONNECTION_ACCESS_KEY="fixture",
        OBJECT_STORE_CONNECTION_SECRET_KEY="fixture",
    )
    connection = _connection(
        workspace_id=source.policy.workspace_id, owner_user_id=source.policy.owner_user_id
    )
    job = _job(connection, id=source.authority.job_id, cursor_before=None)
    claim = ImportClaim(
        _record(ImportJobRecord, job),
        _record(ConnectionRecord, connection),
        source.authority.lease_token,
        NOW + timedelta(seconds=60),
        False,
    )
    jobs = Mock(spec=ConnectionJobs)
    jobs.enqueue_due_poll.return_value = None
    jobs.claim_finalization.return_value = None
    jobs.claim.return_value = claim
    jobs.heartbeat.return_value = True
    jobs.mark_dispatched.return_value = jobs.begin_page.return_value = True
    jobs.begin_message.return_value = jobs.complete_message.return_value = (
        jobs.wait_for_scan.return_value
    ) = True
    jobs.checkpoint.return_value = source.authority
    following = {
        "source_identity": source.authority.source_identity,
        "uidvalidity": 7,
        "next_uid": 43,
        "scan_upper_uid": None,
    }
    jobs.record_page.return_value = SimpleNamespace(
        state="RUNNING", cursor_after=following, page_items=[{"uid": 42, "size_bytes": 123}]
    )
    jobs.record_bootstrap_cursor.return_value = SimpleNamespace(
        state="RUNNING", cursor_after=following, page_items=[]
    )
    broker = Mock(spec=ImapReadBroker)
    broker.capture_cursor.return_value = SimpleNamespace(**following)
    broker.read_item.return_value = ()
    return ConnectionWorker(settings, jobs, Mock(spec=ObjectStorage)), jobs, claim, broker


def test_ordinary_mail_without_supported_attachments_advances_after_durable_completion() -> None:
    app, jobs, claim, broker = worker()
    broker.read_item.side_effect = SourceError("SOURCE_NO_SUPPORTED_ATTACHMENTS")
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        app.once()
    jobs.complete_message.assert_called_once_with(claim.job.id, claim.lease_token, 42, ())
    jobs.wait_for_scan.assert_called_once()
    jobs.stage_file.assert_not_called()
    jobs.fail.assert_not_called()
    app.storage.put_source.assert_not_called()  # type: ignore[attr-defined]


def test_new_only_bootstrap_never_searches_or_reads_historical_mail() -> None:
    app, jobs, claim, broker = worker()
    claim = replace(claim, connection=replace(claim.connection, start_mode="new_only"))
    jobs.claim.return_value = claim
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        app.once()
    broker.capture_cursor.assert_called_once()
    broker.list_page.assert_not_called()
    broker.read_item.assert_not_called()
    jobs.wait_for_scan.assert_called_once()


@pytest.mark.parametrize("code", ["AUTH_REQUIRED", "RECONNECT_REQUIRED", "UIDVALIDITY_CHANGED"])
def test_auth_or_mailbox_epoch_failure_requires_new_reviewed_grant(code: str) -> None:
    app, jobs, claim, broker = worker()
    broker.read_item.side_effect = SourceError(code)
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        app.once()
    jobs.fail.assert_called_once_with(claim.job.id, claim.lease_token, code, needs_auth=True)
    jobs.complete_message.assert_not_called()
    jobs.wait_for_scan.assert_not_called()


def test_lost_durable_authority_stops_before_source_or_object_io() -> None:
    app, jobs, claim, broker = worker()
    jobs.checkpoint.return_value = None
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        app.once()
    broker.list_page.assert_not_called()
    broker.read_item.assert_not_called()
    jobs.fail.assert_called_once_with(
        claim.job.id, claim.lease_token, "SOURCE_AUTHORIZATION_REVOKED", needs_auth=False
    )


def test_uncertain_storage_write_never_binds_ready_or_advances_cursor() -> None:
    app, jobs, claim, broker = worker()
    intent, part, storage, _ = upload()
    broker.read_item.return_value = (part,)
    jobs.stage_file.return_value = intent.file
    jobs.upload_intent.return_value = replace(intent, expires_at=NOW + timedelta(seconds=60))
    with (
        patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker),
        patch("conceptflowai.connections.worker.put_source", side_effect=StorageError()),
    ):
        app.once()
    jobs.fail.assert_called_once_with(claim.job.id, claim.lease_token, "SOURCE_STORAGE_UNCERTAIN")
    jobs.bind_uploaded.assert_not_called()
    jobs.complete_message.assert_not_called()
    jobs.wait_for_scan.assert_not_called()


def test_finalization_has_no_source_or_storage_io() -> None:
    app, jobs, claim, broker = worker()
    jobs.claim_finalization.return_value = claim
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        app.once()
    jobs.finalize.assert_called_once_with(claim.job.id, claim.lease_token)
    jobs.claim.assert_not_called()
    broker.list_page.assert_not_called()
    broker.read_item.assert_not_called()
