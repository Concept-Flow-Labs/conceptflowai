"""Deletion review hashes and local capability guards contain no external IO."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.artifacts.repository import (
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactRepository,
)
from conceptflowai.artifacts.service import ArtifactService
from conceptflowai.artifacts.storage import ObjectStorage
from conceptflowai.artifacts.worker import ArtifactWorker
from conceptflowai.config import ArtifactWorkerSettings, Settings
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.operations.repository import (
    POLICY_VERSION,
    OperationsInputError,
    WorkspaceDeletionPlan,
    _reviewed_scope,
    _timestamp,
)
from conceptflowai.workflows.service import command_hash


def plan() -> WorkspaceDeletionPlan:
    now = datetime(2026, 11, 19, tzinfo=UTC)
    return WorkspaceDeletionPlan(
        uuid4(),
        "ACTIVE",
        1,
        POLICY_VERSION,
        {"artifacts": 2},
        {"runs": 1},
        1,
        1,
        now + timedelta(minutes=15),
        now + timedelta(minutes=1),
        300,
        now,
        now + timedelta(minutes=15),
        "",
    )


def test_review_hash_excludes_moving_observation_deadline_and_private_label() -> None:
    original = plan()
    assert original.max_worker_deadline_at is not None
    later = replace(
        original,
        observed_at=original.observed_at + timedelta(seconds=20),
        outstanding_max_capability_expiry=original.outstanding_max_capability_expiry
        + timedelta(seconds=20),
        workspace_name="Private workspace label",
    )
    assert _reviewed_scope(original) == _reviewed_scope(later)
    assert "Private workspace label" not in repr(later)
    assert "workspace_name" not in _reviewed_scope(later)
    for changed in (
        replace(original, lifecycle_version=2),
        replace(original, artifact_pin_count=2),
        replace(original, uncertain_effects=2),
        replace(original, record_counts={"artifacts": 3}),
        replace(
            original, max_worker_deadline_at=original.max_worker_deadline_at + timedelta(seconds=10)
        ),
    ):
        assert command_hash(_reviewed_scope(changed)) != command_hash(_reviewed_scope(original))


@pytest.mark.parametrize("value", ["bad", "2026-11-19T12:00:00", True, 20, {}])
def test_projection_deadlines_must_be_aware_and_valid(value: Any) -> None:
    with pytest.raises(OperationsInputError):
        _timestamp(value)


def test_shared_authorization_lock_precedes_lifecycle_read() -> None:
    calls = []
    session = Mock()
    session.execute.side_effect = lambda *args, **kwargs: calls.append("lock")

    def read_state(*args: Any, **kwargs: Any) -> str:
        calls.append("state")
        return "DELETING"

    session.scalar.side_effect = read_state
    assert not workspace_active(session, uuid4(), lock=True)
    assert calls == ["lock", "state"]


def artifact() -> ArtifactRecord:
    now = datetime.now(UTC)
    return ArtifactRecord(
        uuid4(),
        uuid4(),
        uuid4(),
        "artifacts/fixture/file",
        "report.pdf",
        "application/pdf",
        42,
        "a" * 64,
        "READY",
        "version",
        "a" * 64,
        42,
        {},
        "policy",
        None,
        now + timedelta(minutes=15),
        now + timedelta(days=1),
        now,
        "key",
        "b" * 64,
        None,
        None,
        0,
    )


def test_download_signature_is_local_and_holds_authorization_until_complete() -> None:
    state = {"locked": False}
    record = artifact()
    repository = Mock(spec=ArtifactRepository)
    repository.get.return_value = record
    storage = Mock(spec=ObjectStorage)
    storage.check_ready.side_effect = lambda: (
        pytest.fail("Network readiness checked under SQL lock") if state["locked"] else None
    )

    def local(user: Any, identifier: Any, callback: Any) -> Any:
        state["locked"] = True
        try:
            return callback(record)
        finally:
            state["locked"] = False

    repository.authorized_local.side_effect = local

    def signed(*args: Any) -> str:
        assert state["locked"]
        return "https://storage.invalid/private-capability"

    storage.presign_download.side_effect = signed
    settings = cast(Settings, SimpleNamespace(artifact_download_ttl_seconds=60))
    assert ArtifactService(settings, repository, storage).download(uuid4(), record.id)[1] == 60
    assert not state["locked"]
    repository.authorized_local.side_effect = ArtifactNotFoundError
    storage.presign_download.reset_mock()
    with pytest.raises(ArtifactNotFoundError):
        ArtifactService(settings, repository, storage).download(uuid4(), record.id)
    storage.presign_download.assert_not_called()


@pytest.mark.parametrize("guards", [[True], [False, True], [False, False]])
def test_janitor_fence_is_independent_of_hidden_artifact_lookup(guards: list[bool]) -> None:
    jobs = Mock()
    jobs.expire_due.return_value = 0
    jobs.workspace_fenced.side_effect = guards
    jobs.find_by_key.return_value = None
    storage = Mock(spec=ObjectStorage)
    version = SimpleNamespace(
        key="artifacts/fixture/orphan",
        version_id="v1",
        last_modified=datetime.now(UTC) - timedelta(days=1),
    )
    storage.list_version_page.return_value = SimpleNamespace(
        versions=[version], next_cursor=None, anchor=None
    )
    settings = cast(ArtifactWorkerSettings, SimpleNamespace(artifact_orphan_grace_seconds=1000))
    result = ArtifactWorker(settings, jobs, storage).cleanup_once()
    assert result.deleted == (1 if guards == [False, False] else 0)
    if any(guards):
        storage.delete_version.assert_not_called()


def test_scanner_rechecks_fence_before_private_object_read() -> None:
    jobs = Mock()
    jobs.claim.return_value = SimpleNamespace(
        id=uuid4(), lease_token=uuid4(), object_version_id="v1"
    )
    jobs.claim_active.return_value = False
    storage = Mock(spec=ObjectStorage)
    settings = cast(
        ArtifactWorkerSettings,
        SimpleNamespace(artifact_lease_seconds=120, artifact_max_scan_attempts=3),
    )
    assert not ArtifactWorker(settings, jobs, storage).run_once()
    storage.read.assert_not_called()
