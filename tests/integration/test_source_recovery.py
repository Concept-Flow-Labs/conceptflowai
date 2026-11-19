"""Actual source PUT loss before version binding must never enroll or advance."""

import hashlib
import os
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import Engine, select

from conceptflowai.artifacts.configuration import storage_from_settings
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.storage import S3Storage
from conceptflowai.config import ConnectionWorkerSettings
from conceptflowai.connections.models import SourceConnection
from conceptflowai.connections.repository import ConnectionJobs, ConnectionSpec, ImportFileSpec
from conceptflowai.connections.source_types import (
    SourceAttachment,
    SourceCursor,
    SourceItem,
    SourcePage,
    SourceReceipt,
)
from conceptflowai.connections.worker import put_source
from conceptflowai.scheduling.repository import SchedulingRepository
from tests.integration.conftest import IdentityDatabase
from tests.integration.test_connection_repository import (
    claim,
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
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
DATA = b"region,revenue\nWest,1.25\n"


class SimulatedProcessLoss(BaseException):
    """Bypass ordinary exception handling at the tested durable crash boundary."""


def test_successful_put_with_lost_response_before_bind_stops_polling_and_enrollment(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_clock: Callable[[datetime], None],
    objects: ObjectFixture,
) -> None:
    source_clock(NOW)
    fixture = setup_source(source_database)
    grant = fixture.repository.create(
        fixture.owner,
        fixture.workspace,
        ConnectionSpec(
            "Crash boundary fixture",
            fixture.collection_id,
            1,
            fixture.connection.collection_policy_hash,
            fixture.policy,
            start_mode="existing",
            poll_every_minutes=120,
        ),
        uuid4().hex,
        "e" * 64,
    )
    grant = fixture.repository.activate(
        fixture.owner, grant.id, grant.state_version, grant.scope_hash, fixture.policy
    )
    fixture = replace(fixture, connection=grant)
    jobs = ConnectionJobs(connection_engine)
    assert jobs.enqueue_due_poll(fixture.policy) is not None
    current = claim(jobs, fixture)
    job, token = current.job, current.lease_token
    assert jobs.mark_dispatched(job.id, token) and jobs.begin_page(job.id, token)
    item = SourceItem(fixture.policy.source_identity, 7, 1, len(DATA) + 100)
    assert jobs.record_page(
        job.id, token, SourcePage((item,), SourceCursor(item.source_identity, 7, 2), 1)
    )
    assert jobs.begin_message(job.id, token, 1)
    sha = hashlib.sha256(DATA).hexdigest()
    file = jobs.stage_file(
        job.id,
        token,
        ImportFileSpec(item.source_identity, 7, 1, "2", "report.csv", "text/csv", sha, len(DATA)),
    )
    assert file is not None
    intent = jobs.upload_intent(job.id, token, file.id)
    assert intent is not None
    part = SourceAttachment(
        "report.csv",
        "text/csv",
        DATA,
        SourceReceipt(
            item.source_identity, "synthetic-account", "Reports", 7, 1, "2", sha, len(DATA)
        ),
    )
    # Real bounded object IO succeeds, but the parent dies before any VersionId
    # can be bound. This models process loss rather than an ordinary caught error.
    settings = ConnectionWorkerSettings(
        _env_file=None,
        connection_database_url=connection_engine.url.render_as_string(hide_password=False),
        object_store_endpoint=objects.endpoint,
        object_store_bucket=objects.bucket,
        OBJECT_STORE_CONNECTION_ACCESS_KEY=os.environ["OBJECT_STORE_CONNECTION_ACCESS_KEY"],
        OBJECT_STORE_CONNECTION_SECRET_KEY=os.environ["OBJECT_STORE_CONNECTION_SECRET_KEY"],
    )
    with closing(storage_from_settings(settings)) as storage:
        original = storage.put_source

        def lost_response(key: str, data: bytes, media_type: str):  # type: ignore[no-untyped-def]
            original(key, data, media_type)
            raise SimulatedProcessLoss

        try:
            with patch.object(S3Storage, "put_source", side_effect=lost_response):
                put_source(
                    storage,
                    intent,
                    part,
                    lambda: jobs.upload_intent(job.id, token, file.id),
                    clock=lambda: NOW,
                )
        except SimulatedProcessLoss:
            pass
        else:
            raise AssertionError("Synthetic response loss did not occur")
    stored = objects.admin.list_object_versions(Bucket=objects.bucket, Prefix=file.object_key)[
        "Versions"
    ]
    assert len(stored) == 1
    version = stored[0]["VersionId"]
    actual = objects.admin.get_object(Bucket=objects.bucket, Key=file.object_key, VersionId=version)
    try:
        assert actual["Body"].read() == DATA
    finally:
        actual["Body"].close()
    staged = fixture.repository.list_files(fixture.owner, job.id)[0]
    assert staged.state == "STAGING" and staged.object_version_id is None
    with source_database.admin_engine.connect() as db:
        assert (
            db.scalar(select(Artifact.state).where(Artifact.id == file.artifact_id)) == "UPLOADING"
        )
    source_clock(current.lease_expires_at + timedelta(seconds=1))
    assert jobs.reap() >= 1
    terminal = fixture.repository.get_job(fixture.owner, job.id)
    paused = fixture.repository.get(fixture.owner, grant.id)
    assert terminal.state == "NEEDS_ATTENTION" and terminal.reservation_state == "CHARGED"
    assert paused.state == "PAUSED" and paused.next_poll_at is None
    assert jobs.upload_intent(job.id, token, file.id) is None
    assert not jobs.bind_uploaded(job.id, token, file.id, version)
    assert (
        SchedulingRepository(source_database.runtime_engine).list_items(
            fixture.owner, fixture.collection_id
        )
        == []
    )
    with source_database.admin_engine.connect() as db:
        assert (
            db.scalar(select(SourceConnection.cursor).where(SourceConnection.id == grant.id))
            is None
        )
