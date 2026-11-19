"""An in-flight acceptance pin must fence physical input cleanup before commit."""

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import Mock

import pytest
from sqlalchemy import Engine, event, select, text
from sqlalchemy.orm import Session

from conceptflowai.artifacts.repository import ArtifactJobs, ArtifactRepository
from conceptflowai.artifacts.storage import ObjectStorage, ObjectVersion, VersionPage
from conceptflowai.artifacts.worker import ArtifactWorker
from conceptflowai.config import ArtifactConfiguration
from conceptflowai.runtime.models import ArtifactReference
from conceptflowai.runtime.repository import RunRepository
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_runtime_artifacts import (
    PinActors,
    accept,
    artifact,
    expire,
    published,
)
from tests.integration.test_runtime_artifacts import (
    actors as actors,
)
from tests.integration.test_runtime_artifacts import (
    artifact_jobs as artifact_jobs,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    # The maintenance worker scans all tenants; keep this destructive race
    # isolated from every other test's expired artifacts and active jobs.
    with disposable_identity_database() as database:
        yield database


def test_uncommitted_acceptance_pin_prevents_janitor_deleting_ready_snapshot(
    runtime_engine: Engine,
    admin_engine: Engine,
    actors: PinActors,
    artifact_jobs: ArtifactJobs,
) -> None:
    owned = artifact(runtime_engine, admin_engine, actors)
    workflow_id = published(runtime_engine, actors)
    paused, release = threading.Event(), threading.Event()
    accepting_thread: int | None = None

    def before_commit(session: Session) -> None:
        if threading.get_ident() == accepting_thread:
            # The repository has already refreshed READY/expiry and flushed the
            # retention pin. Its FK key-share lock is held until this commit.
            assert (
                session.scalar(
                    select(ArtifactReference.id).where(ArtifactReference.artifact_id == owned.id)
                )
                is not None
            )
            paused.set()
            if not release.wait(10):
                raise AssertionError("Acceptance commit barrier timed out")

    def accepting() -> object:
        nonlocal accepting_thread
        accepting_thread = threading.get_ident()
        return accept(runtime_engine, actors, workflow_id, [owned.id])

    storage = Mock(spec=ObjectStorage)
    assert owned.object_version_id is not None
    storage.list_version_page.return_value = VersionPage(
        [
            ObjectVersion(
                owned.object_key, owned.object_version_id, datetime.now(UTC) - timedelta(hours=2)
            )
        ]
    )
    janitor = ArtifactWorker(ArtifactConfiguration(), artifact_jobs, cast(ObjectStorage, storage))
    event.listen(Session, "before_commit", before_commit)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(accepting)
            try:
                assert paused.wait(10), "Acceptance did not reach its commit barrier"
                # Advance only this disposable artifact's expiry boundary after
                # the final check, modelling real time crossing ordinary expiry.
                expire(admin_engine, owned.id)
                assert artifact_jobs.retained_until(owned.id) is None
                cleaning = pool.submit(janitor.cleanup_once)
                # Lifecycle write authorization takes a shared workspace lock
                # before the janitor's tuple locks. Admission already holds its
                # exclusive workspace lock; observe that real wait instead of
                # waiting synchronously until the acceptance barrier times out.
                deadline = time.monotonic() + 5
                waiting = False
                while time.monotonic() < deadline:
                    with admin_engine.connect() as connection:
                        waiting = bool(
                            connection.scalar(
                                text(
                                    "SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                                    "WHERE datname=:database AND usename="
                                    "'conceptflowai_artifact_worker' AND wait_event='advisory')"
                                ),
                                {"database": admin_engine.url.database},
                            )
                        )
                    if waiting or cleaning.done():
                        break
                    time.sleep(0.01)
                assert waiting, "Janitor did not wait for the in-flight admission lock"
                assert not cleaning.done()
                storage.delete_version.assert_not_called()
                current = ArtifactRepository(runtime_engine).get(actors.user_id, owned.id)
                assert current is not None and current.state == "READY"
            finally:
                release.set()
            pending.result(timeout=10)
            assert cleaning.result(timeout=10).deleted == 0
            storage.delete_version.assert_not_called()
    finally:
        release.set()
        event.remove(Session, "before_commit", before_commit)

    # The pin becomes visible only after commit. The accepted run keeps its
    # exact input despite ordinary artifact expiry, until cancellation releases it.
    runs = RunRepository(runtime_engine)
    accepted = runs.list_own(actors.user_id, workflow_id)
    assert len(accepted) == 1
    run = accepted[0]
    assert run.artifact_snapshots[0]["object_version_id"] == owned.object_version_id
    assert artifact_jobs.retained_until(owned.id) == run.expires_at
    assert janitor.cleanup_once().deleted == 0
    assert runs.cancel(actors.user_id, run.id, run.state_version).state == "CANCELLED"
    assert janitor.cleanup_once().deleted == 1
    storage.delete_version.assert_called_once_with(owned.object_key, owned.object_version_id)
