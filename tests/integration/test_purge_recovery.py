"""Lost exact-version DELETE response preserves metadata until explicit recovery."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import Engine, select

from conceptflowai.artifacts.storage import StorageError
from conceptflowai.operations.erasure_journal import (
    ErasureEvent,
    FileErasureJournal,
    JournalWatermark,
)
from conceptflowai.operations.operator import WorkspacePurgeOperator
from conceptflowai.operations.purge import PurgeRepository
from conceptflowai.operations.purge_storage import WorkspacePurgeStorage
from conceptflowai.tenancy.models import Workspace
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_runtime_repository import Actors
from tests.integration.test_workspace_purge import (
    _fenced,
    _time,
)
from tests.integration.test_workspace_purge import (
    actors as actors,
)
from tests.integration.test_workspace_purge import (
    admin_engine as admin_engine,
)
from tests.integration.test_workspace_purge import (
    controlled_clock as controlled_clock,
)
from tests.integration.test_workspace_purge import (
    purge_database as purge_database,
)
from tests.integration.test_workspace_purge import (
    purge_engine as purge_engine,
)
from tests.integration.test_workspace_purge import (
    pytestmark as pytestmark,
)
from tests.integration.test_workspace_purge import (
    runtime_engine as runtime_engine,
)


def test_partial_version_delete_unknown_response_requires_new_review_before_metadata_purge(
    runtime_engine: Engine,
    admin_engine: Engine,
    purge_engine: Engine,
    actors: Actors,
    objects: ObjectFixture,
    tmp_path: Path,
) -> None:
    repository = PurgeRepository(purge_engine)
    plan, _ = _fenced(runtime_engine, repository, actors)
    _time(admin_engine, plan.not_before)
    prefix = f"artifacts/{actors.workspace}/"
    key, foreign = prefix + "synthetic-orphan", f"artifacts/{actors.other_workspace}/keep"
    for content in (b"old", b"new"):
        objects.admin.put_object(Bucket=objects.bucket, Key=key, Body=content)
    objects.admin.delete_object(Bucket=objects.bucket, Key=key)
    keep = objects.admin.put_object(Bucket=objects.bucket, Key=foreign, Body=b"foreign-retained")[
        "VersionId"
    ]
    directory = tmp_path.resolve() / "external-journal"
    directory.mkdir(mode=0o700)
    key_path = tmp_path.resolve() / "synthetic-key"
    key_path.write_bytes(bytes(range(32)))
    key_path.chmod(0o600)
    journal = FileErasureJournal(directory, key_path, "synthetic-purge-recovery")
    entry = journal.append(
        ErasureEvent(plan.workspace_id, plan.id, plan.generation, plan.requested_at),
        JournalWatermark(),
    )
    store = WorkspacePurgeStorage(objects.worker)
    operator = WorkspacePurgeOperator(repository, store)
    reviewed = operator.review(plan.id, plan.generation)
    original_client = objects.worker._client
    proxy = Mock(wraps=original_client)

    def delete_then_lose_response(**kwargs: object) -> None:
        original_client.delete_object(**kwargs)  # type: ignore[arg-type]
        raise StorageError()

    proxy.delete_object.side_effect = delete_then_lose_response
    objects.worker._client = proxy
    try:
        with pytest.raises(StorageError):
            operator.purge(
                reviewed,
                reviewed.review_hash,
                journal,
                entry.watermark,
                storage_writers_drained=True,
                provider_calls_drained=True,
            )
    finally:
        objects.worker._client = original_client
    assert proxy.delete_object.call_count == 1
    attention = repository.plan(plan.id, plan.generation)
    assert attention.state == "NEEDS_ATTENTION" and attention.phase == "OBJECTS"
    assert attention.record_counts == reviewed.metadata.record_counts
    remaining = store.snapshot(actors.workspace, lambda: True)
    assert len(remaining.versions) == len(reviewed.objects.versions) - 1
    with admin_engine.connect() as db:
        assert db.scalar(select(Workspace.id).where(Workspace.id == actors.workspace)) is not None
    # There is no hidden retry: the operator obtains a new exact DB/object plan
    # and explicitly confirms its new hash before touching remaining versions.
    recovery = operator.review(plan.id, plan.generation)
    assert recovery.review_hash != reviewed.review_hash
    completed = operator.purge(
        recovery,
        recovery.review_hash,
        journal,
        entry.watermark,
        storage_writers_drained=True,
        provider_calls_drained=True,
    )
    assert completed.state == "COMPLETED"
    assert store.snapshot(actors.workspace, lambda: True).versions == ()
    reply = objects.admin.get_object(Bucket=objects.bucket, Key=foreign, VersionId=keep)
    try:
        assert reply["Body"].read() == b"foreign-retained"
    finally:
        reply["Body"].close()
    with admin_engine.connect() as db:
        assert db.scalar(select(Workspace.id).where(Workspace.id == actors.workspace)) is None
        assert (
            db.scalar(select(Workspace.id).where(Workspace.id == actors.other_workspace))
            is not None
        )
