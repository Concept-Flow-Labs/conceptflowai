from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.config import OperationsWorkerSettings
from conceptflowai.operations.erasure_journal import (
    ErasureEvent,
    FileErasureJournal,
    JournalReceipt,
    JournalWatermark,
)
from conceptflowai.operations.operator import WorkspacePurgeOperator, main, verified_receipt
from conceptflowai.operations.purge import PurgeClaim, PurgeError, PurgePlan, PurgeRepository
from conceptflowai.operations.purge_storage import (
    ObjectPurgePlan,
    PurgeStorageError,
    WorkspacePurgeStorage,
)


def fixture() -> tuple[WorkspacePurgeOperator, Mock, Mock, Mock, PurgePlan]:
    now = datetime(2026, 11, 19, tzinfo=UTC)
    plan = PurgePlan(
        uuid4(),
        uuid4(),
        uuid4(),
        "FENCED",
        "AWAITING_OPERATOR",
        1,
        now,
        now,
        {"artifacts": 1},
        0,
        0,
        True,
        (),
        "a" * 64,
    )
    repository, storage, journal = (
        Mock(spec=PurgeRepository),
        Mock(spec=WorkspacePurgeStorage),
        Mock(spec=FileErasureJournal),
    )
    repository.plan.return_value = plan
    claim = PurgeClaim(
        plan.id,
        plan.workspace_id,
        plan.generation,
        uuid4(),
        now + timedelta(seconds=60),
        "OBJECTS",
        "PURGING",
        2,
    )
    repository.claim.return_value = repository.heartbeat.return_value = claim
    repository.objects_verified_empty.return_value = replace(claim, phase="CONTENT")
    repository.delete_content.return_value = replace(claim, phase="VERIFY")
    repository.complete.return_value = replace(
        claim, phase="COMPLETE", state="COMPLETED", lease_token=None, lease_expires_at=None
    )
    storage.snapshot.return_value = ObjectPurgePlan(plan.workspace_id, "b" * 64, (), "c" * 64)
    journal.verified.return_value = (
        JournalReceipt(
            ErasureEvent(plan.workspace_id, plan.id, plan.generation, plan.requested_at),
            JournalWatermark(1, "d" * 64),
            "d" * 64,
            "fixture-key",
        ),
    )
    return WorkspacePurgeOperator(repository, storage), repository, storage, journal, plan


def test_exact_review_drain_and_verified_journal_precede_all_deletes() -> None:
    operator, repository, storage, journal, plan = fixture()
    reviewed = operator.review(plan.id, plan.generation)
    for expected, storage_drained, provider_drained in [
        ("f" * 64, True, True),
        (reviewed.review_hash, False, True),
        (reviewed.review_hash, True, False),
    ]:
        with pytest.raises(PurgeError):
            operator.purge(
                reviewed,
                expected,
                journal,
                JournalWatermark(1, "d" * 64),
                storage_writers_drained=storage_drained,
                provider_calls_drained=provider_drained,
            )
    repository.claim.assert_not_called()
    storage.delete.assert_not_called()
    completed = operator.purge(
        reviewed,
        reviewed.review_hash,
        journal,
        JournalWatermark(1, "d" * 64),
        storage_writers_drained=True,
        provider_calls_drained=True,
    )
    assert completed.state == "COMPLETED"
    storage.delete.assert_called_once()
    assert [call[0] for call in repository.mock_calls if call[0] != "plan"] == [
        "claim",
        "objects_verified_empty",
        "delete_content",
        "complete",
    ]


def test_journal_record_for_another_generation_is_not_erasure_authority() -> None:
    _, _, _, journal, plan = fixture()
    journal.verified.return_value = (
        replace(
            journal.verified.return_value[0],
            event=ErasureEvent(plan.workspace_id, plan.id, uuid4(), plan.requested_at),
        ),
    )
    with pytest.raises(PurgeError, match="PURGE_ERASURE_EVENT_MISSING"):
        verified_receipt(journal, JournalWatermark(1, "d" * 64), plan)


def test_uncertain_storage_delete_preserves_attention_without_metadata_removal() -> None:
    operator, repository, storage, journal, plan = fixture()
    reviewed = operator.review(plan.id, plan.generation)
    storage.delete.side_effect = PurgeStorageError("PURGE_STORAGE_UNCERTAIN")
    with pytest.raises(PurgeStorageError):
        operator.purge(
            reviewed,
            reviewed.review_hash,
            journal,
            JournalWatermark(1, "d" * 64),
            storage_writers_drained=True,
            provider_calls_drained=True,
        )
    storage.delete.assert_called_once()
    repository.delete_content.assert_not_called()
    repository.complete.assert_not_called()
    repository.abandon.assert_called_once()


def test_late_storage_content_prevents_completed_tombstone() -> None:
    operator, repository, storage, journal, plan = fixture()
    reviewed = operator.review(plan.id, plan.generation)
    storage.snapshot.side_effect = [reviewed.objects, Mock(versions=("late",))]
    with pytest.raises(PurgeError, match="PURGE_OBJECTS_REMAIN"):
        operator.purge(
            reviewed,
            reviewed.review_hash,
            journal,
            JournalWatermark(1, "d" * 64),
            storage_writers_drained=True,
            provider_calls_drained=True,
        )
    repository.delete_content.assert_called_once()
    repository.complete.assert_not_called()
    repository.abandon.assert_called_once()


def settings(**updates: object) -> OperationsWorkerSettings:
    return OperationsWorkerSettings.model_validate(
        {
            "operations_database_url": "postgresql://conceptflowai_purge_operator:private-fixture-secret@localhost/fixture",
            **updates,
        }
    )


@pytest.mark.parametrize(
    "url",
    [
        "mysql://conceptflowai_purge_operator:fixture@localhost/fixture",
        "postgresql://conceptflowai_app:fixture@localhost/fixture",
        "postgresql://conceptflowai_purge_operator:fixture@remote.invalid/fixture",
    ],
)
def test_operator_requires_separate_restricted_local_principal(url: str) -> None:
    with pytest.raises(ValidationError):
        settings(operations_database_url=url)
    assert "private-fixture-secret" not in repr(settings())


def test_disabled_operator_stops_before_database_or_journal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import conceptflowai.operations.operator as module

    monkeypatch.setattr(module, "OperationsWorkerSettings", settings)
    database = Mock()
    monkeypatch.setattr(module, "create_database_engine", database)
    assert (
        main(
            [
                "record-erasure",
                "--job-id",
                str(uuid4()),
                "--generation",
                str(uuid4()),
                "--expected-sequence",
                "0",
                "--expected-head",
                "0" * 64,
            ]
        )
        == 1
    )
    database.assert_not_called()
    assert capsys.readouterr().err.strip() == "PURGE_OPERATOR_DISABLED"


def test_record_erasure_writes_only_external_journal_before_any_physical_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    import conceptflowai.operations.operator as module

    _, repository, _, _, plan = fixture()
    directory = tmp_path.resolve() / "journal"
    directory.mkdir(mode=0o700)
    key = tmp_path.resolve() / "key"
    key.write_bytes(b"x" * 32)
    key.chmod(0o600)
    configuration = settings(
        operations_purge_enabled=True,
        erasure_journal_directory=directory,
        erasure_journal_key_path=key,
    )
    monkeypatch.setattr(module, "OperationsWorkerSettings", lambda: configuration)
    monkeypatch.setattr(module, "create_database_engine", Mock())
    monkeypatch.setattr(module, "PurgeRepository", lambda _: repository)
    storage = Mock()
    monkeypatch.setattr(module, "storage_from_settings", storage)
    assert (
        main(
            [
                "record-erasure",
                "--job-id",
                str(plan.id),
                "--generation",
                str(plan.generation),
                "--expected-sequence",
                "0",
                "--expected-head",
                "0" * 64,
            ]
        )
        == 0
    )
    body = json.loads(capsys.readouterr().out)
    assert body["watermark"]["sequence"] == 1 and body["physical_deletion_started"] is False
    assert body["retain_independently_before_purge"] is True
    storage.assert_not_called()
    repository.claim.assert_not_called()
