"""Synthetic readonly transport through actual PUT-only S3, scanner and enrollment."""

import hashlib
import os
import re
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select

from conceptflowai.artifacts.configuration import storage_from_settings
from conceptflowai.artifacts.repository import ArtifactJobs
from conceptflowai.artifacts.worker import ArtifactWorker
from conceptflowai.config import ArtifactConfiguration, ConnectionWorkerSettings
from conceptflowai.connections.configuration import ImapConnectionPolicy
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.models import ConnectionWorkspaceCapacity
from conceptflowai.connections.repository import (
    ConnectionJobs,
    ConnectionSpec,
    ConnectionsRepository,
)
from conceptflowai.connections.service import policy_pin
from conceptflowai.connections.source_types import (
    ImapSourcePolicy,
    SourceAttachment,
    SourceCursor,
    SourceItem,
    SourcePage,
    SourceReceipt,
)
from conceptflowai.connections.worker import ConnectionWorker
from conceptflowai.scheduling.repository import CollectionSpec, SchedulingRepository
from tests.integration.conftest import IdentityDatabase
from tests.integration.test_connection_repository import connection_engine as connection_engine
from tests.integration.test_connection_repository import source_database as source_database
from tests.integration.test_connection_repository import (
    source_scanner_engine as source_scanner_engine,
)
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_tenancy import provision_personal

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None,
        reason="Only the disposable harness configures the synthetic PUT-only source identity.",
    ),
]


@pytest.mark.parametrize(
    "data,expected",
    [(b"region,revenue\nWest,1.25\n", "ENROLLED"), (b"wrong,headers\nWest,1.25\n", "REJECTED")],
)
def test_import_put_scan_and_enrollment_are_separate_exact_fences(
    source_database: IdentityDatabase,
    connection_engine: Engine,
    source_scanner_engine: Engine,
    objects: ObjectFixture,
    data: bytes,
    expected: str,
) -> None:
    actor, workspace = uuid4(), uuid4()
    provision_personal(source_database.runtime_engine, actor, workspace, actor.hex)
    scheduling = SchedulingRepository(source_database.runtime_engine)
    collection = scheduling.create_collection(
        actor,
        workspace,
        CollectionSpec("Fresh reports", required_columns=("region", "revenue")),
        uuid4().hex,
        "a" * 64,
    )
    policy = ImapConnectionPolicy(
        id="fixture-" + uuid4().hex,
        label="Synthetic account",
        workspace_id=workspace,
        owner_user_id=actor,
        source=ImapSourcePolicy(
            host="mail.example.test",
            folder="Reports",
            account_identity=actor.hex,
            username="fixture",
            credential="private-fixture-secret",
            auth="plain",
            allowed_servers=(("mail.example.test", 993),),
        ),
    )
    pin = policy_pin(policy)
    repository = ConnectionsRepository(source_database.runtime_engine)
    grant = repository.create(
        actor,
        workspace,
        ConnectionSpec(
            "Readonly reports",
            collection.id,
            collection.policy_version,
            collection.policy_hash,
            pin,
            "existing",
        ),
        uuid4().hex,
        "b" * 64,
    )
    grant = repository.activate(actor, grant.id, grant.state_version, grant.scope_hash, pin)
    job = repository.queue_import(actor, grant.id, grant.state_version, uuid4().hex, "c" * 64)
    settings = ConnectionWorkerSettings(
        _env_file=None,
        connection_database_url=connection_engine.url.render_as_string(hide_password=False),
        connections_enabled=True,
        connection_providers=(policy,),
        object_store_endpoint=objects.endpoint,
        object_store_bucket=objects.bucket,
        OBJECT_STORE_CONNECTION_ACCESS_KEY=os.environ["OBJECT_STORE_CONNECTION_ACCESS_KEY"],
        OBJECT_STORE_CONNECTION_SECRET_KEY=os.environ["OBJECT_STORE_CONNECTION_SECRET_KEY"],
    )
    transport = Mock(spec=ImapSource)
    transport.source_identity = pin.source_identity
    item = SourceItem(pin.source_identity, 7, 1, len(data) + 100)
    transport.list_page.return_value = SourcePage(
        (item,), SourceCursor(pin.source_identity, 7, 2), 1
    )
    receipt = SourceReceipt(
        pin.source_identity,
        policy.source.account_identity,
        policy.source.folder,
        7,
        1,
        "2",
        hashlib.sha256(data).hexdigest(),
        len(data),
    )
    transport.read_item.return_value = (SourceAttachment("report.csv", "text/csv", data, receipt),)
    storage = storage_from_settings(settings)
    worker = ConnectionWorker(
        settings, ConnectionJobs(connection_engine), storage, transport_factory=lambda _: transport
    )
    try:
        assert worker.once()
        waiting = repository.get_job(actor, job.id)
        assert waiting.state == "WAITING_SCAN" and waiting.file_count == 1
        assert scheduling.list_items(actor, collection.id) == []
        file = repository.list_files(actor, job.id)[0]
        assert file.state == "SCAN_PENDING" and file.object_version_id is not None
        actual = objects.admin.get_object(
            Bucket=objects.bucket, Key=file.object_key, VersionId=file.object_version_id
        )
        assert actual["Body"].read() == data
        actual["Body"].close()
        assert ArtifactWorker(
            ArtifactConfiguration(), ArtifactJobs(source_scanner_engine), objects.worker
        ).run_once()
        assert worker.once()
        completed = repository.get_job(actor, job.id)
        assert completed.state == "SUCCEEDED"
        outcome = repository.list_files(actor, job.id)[0]
        assert outcome.state == expected
        items = scheduling.list_items(actor, collection.id)
        assert len(items) == (1 if expected == "ENROLLED" else 0)
        if items:
            assert items[0].artifact_id == file.artifact_id
            assert items[0].artifact_sha256 == receipt.sha256
        with source_database.admin_engine.connect() as connection:
            assert (
                connection.scalar(
                    select(ConnectionWorkspaceCapacity.active_imports).where(
                        ConnectionWorkspaceCapacity.workspace_id == workspace
                    )
                )
                == 0
            )
        transport.list_page.assert_called_once()
        transport.read_item.assert_called_once()
    finally:
        storage.close()
