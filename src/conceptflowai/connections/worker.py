"""Bounded parent-side source IO; validation and enrollment remain separate fences."""

import argparse
import hashlib
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import Literal, cast
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.artifacts.configuration import storage_from_settings
from conceptflowai.artifacts.storage import ObjectStorage, StorageError
from conceptflowai.config import ConnectionWorkerSettings
from conceptflowai.connections.broker import ImapReadBroker
from conceptflowai.connections.configuration import ImapConnectionPolicy
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.repository import (
    ConnectionConflictError,
    ConnectionInputError,
    ConnectionJobs,
    ImportClaim,
    ImportFileSpec,
    ImportLimits,
    SourceUploadIntent,
)
from conceptflowai.connections.service import policy_pin
from conceptflowai.connections.source_types import (
    SourceAttachment,
    SourceCursor,
    SourceError,
    SourceItem,
)
from conceptflowai.db import RuntimeRoleError, create_database_engine


def decode_cursor(value: dict[str, str | int | None] | None) -> SourceCursor | None:
    if value is None:
        return None
    identity, epoch, uid, upper = (
        value.get(key) for key in ("source_identity", "uidvalidity", "next_uid", "scan_upper_uid")
    )
    if (
        not isinstance(identity, str)
        or type(epoch) is not int
        or type(uid) is not int
        or (upper is not None and type(upper) is not int)
    ):
        raise SourceError("SOURCE_CURSOR_INVALID")
    return SourceCursor(identity, epoch, uid, upper)


def put_source(
    storage: ObjectStorage,
    intent: SourceUploadIntent,
    attachment: SourceAttachment,
    checkpoint: Callable[[], SourceUploadIntent | None],
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Spend an exact live upload intent once; never retry an uncertain PUT."""
    file, receipt = intent.file, attachment.receipt
    if (
        file.object_key != f"artifacts/{file.workspace_id}/{file.artifact_id}"
        or file.state != "STAGING"
        or file.object_version_id is not None
        or file.source_identity != receipt.source_identity
        or file.uidvalidity != receipt.uidvalidity
        or file.uid != receipt.uid
        or file.part != receipt.part
        or file.file_name != attachment.filename
        or file.media_type != attachment.media_type
        or file.size_bytes != len(attachment.data)
        or file.sha256 != hashlib.sha256(attachment.data).hexdigest()
        or receipt.sha256 != file.sha256
        or receipt.size_bytes != file.size_bytes
    ):
        raise SourceError("SOURCE_RECEIPT_INVALID")

    def check() -> None:
        now = clock()
        if (
            now.utcoffset() is None
            or now >= intent.expires_at
            or (intent.expires_at - now).total_seconds() > 60
        ):
            raise SourceError("SOURCE_LEASE_EXPIRED")
        try:
            current = checkpoint()
        except Exception:
            raise SourceError("SOURCE_AUTHORIZATION_UNAVAILABLE") from None
        if (
            current is None
            or replace(current, expires_at=intent.expires_at) != intent
            or current.expires_at < intent.expires_at
        ):
            raise SourceError("SOURCE_AUTHORIZATION_REVOKED")

    check()
    stored = storage.put_source(file.object_key, attachment.data, attachment.media_type)
    check()
    if (
        stored.key != file.object_key
        or stored.size_bytes != file.size_bytes
        or stored.media_type != file.media_type
    ):
        raise SourceError("SOURCE_RECEIPT_INVALID")
    return stored.version_id


class ConnectionWorker:
    def __init__(
        self,
        settings: ConnectionWorkerSettings,
        jobs: ConnectionJobs,
        storage: ObjectStorage,
        *,
        transport_factory: Callable[[ImapConnectionPolicy], ImapSource] = lambda policy: ImapSource(
            policy.source, policy.source_limits()
        ),
        stopping: threading.Event | None = None,
    ) -> None:
        self.settings, self.jobs, self.storage = settings, jobs, storage
        self.transport_factory, self.stopping = transport_factory, stopping or threading.Event()
        self.worker_id = "connections-" + uuid4().hex

    def once(self) -> bool:
        if not self.settings.connections_enabled or self.stopping.is_set():
            return False
        self.jobs.reap()
        admitted = False
        for policy in self.settings.connection_providers:
            admitted = self.jobs.enqueue_due_poll(policy_pin(policy)) is not None or admitted
        for policy in self.settings.connection_providers:
            claim = self.jobs.claim_finalization(
                policy_pin(policy), self.worker_id, self.settings.connection_lease_seconds
            )
            if claim is not None:
                self.jobs.finalize(claim.job.id, claim.lease_token)
                return True
            claim = self.jobs.claim(
                policy_pin(policy), self.worker_id, self.settings.connection_lease_seconds
            )
            if claim is not None:
                self._import(claim, policy)
                return True
        return admitted

    def _import(self, claim: ImportClaim, policy: ImapConnectionPolicy) -> None:
        job_id, token = claim.job.id, claim.lease_token
        last_heartbeat = 0.0
        lost = False

        def cancelled() -> bool:
            nonlocal last_heartbeat, lost
            if self.stopping.is_set() or lost:
                return True
            now = time.monotonic()
            if now - last_heartbeat >= self.settings.connection_heartbeat_seconds:
                try:
                    lost = not self.jobs.heartbeat(
                        job_id, token, self.settings.connection_lease_seconds
                    )
                except SQLAlchemyError:
                    lost = True
                last_heartbeat = now
            return lost

        def broker() -> ImapReadBroker:
            if cancelled():
                raise SourceError("SOURCE_CANCELLED")
            authority = self.jobs.checkpoint(job_id, token)
            if authority is None:
                raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
            return ImapReadBroker(
                policy,
                authority,
                lambda: self.jobs.checkpoint(job_id, token),
                transport=self.transport_factory(policy),
                cancelled=cancelled,
            )

        try:
            if not self.jobs.mark_dispatched(job_id, token) or not self.jobs.begin_page(
                job_id, token
            ):
                return
            if claim.connection.start_mode == "new_only" and claim.job.cursor_before is None:
                captured = broker().capture_cursor()
                job = self.jobs.record_bootstrap_cursor(job_id, token, captured)
            else:
                cursor = decode_cursor(claim.job.cursor_before)
                page = broker().list_page(cursor, limit=policy.max_messages_per_import)
                job = self.jobs.record_page(job_id, token, page)
            if job is None or job.state != "RUNNING":
                return
            if job.cursor_after is None or job.page_items is None:
                raise SourceError("SOURCE_CURSOR_INVALID")
            following = decode_cursor(job.cursor_after)
            assert following is not None
            for item in job.page_items:
                if cancelled() or not self.jobs.begin_message(job_id, token, item["uid"]):
                    raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
                source_item = SourceItem(
                    policy_pin(policy).source_identity,
                    following.uidvalidity,
                    item["uid"],
                    item["size_bytes"],
                )
                try:
                    attachments = broker().read_item(source_item)
                except SourceError as error:
                    if error.code != "SOURCE_NO_SUPPORTED_ATTACHMENTS":
                        raise
                    attachments = ()
                for attachment in attachments:
                    receipt = attachment.receipt
                    file = self.jobs.stage_file(
                        job_id,
                        token,
                        ImportFileSpec(
                            receipt.source_identity,
                            receipt.uidvalidity,
                            receipt.uid,
                            receipt.part,
                            attachment.filename,
                            cast(
                                Literal[
                                    "text/csv",
                                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                ],
                                attachment.media_type,
                            ),
                            receipt.sha256,
                            receipt.size_bytes,
                        ),
                    )
                    if file is None:
                        raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
                    if file.state != "STAGING":
                        continue
                    if cancelled():
                        raise SourceError("SOURCE_CANCELLED")
                    intent = self.jobs.upload_intent(job_id, token, file.id)
                    if intent is None:
                        raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
                    version = put_source(
                        self.storage,
                        intent,
                        attachment,
                        partial(self.jobs.upload_intent, job_id, token, file.id),
                    )
                    if not self.jobs.bind_uploaded(job_id, token, file.id, version):
                        raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
                if not self.jobs.complete_message(
                    job_id, token, item["uid"], tuple(part.receipt.part for part in attachments)
                ):
                    raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
            if not self.jobs.wait_for_scan(job_id, token):
                raise SourceError("SOURCE_AUTHORIZATION_REVOKED")
        except SourceError as error:
            self.jobs.fail(
                job_id,
                token,
                error.code,
                needs_auth=error.code
                in {"AUTH_REQUIRED", "RECONNECT_REQUIRED", "UIDVALIDITY_CHANGED"},
            )
        except StorageError:
            self.jobs.fail(job_id, token, "SOURCE_STORAGE_UNCERTAIN")
        except ConnectionInputError as error:
            self.jobs.fail(job_id, token, error.code)
        except (ConnectionConflictError, ValueError, TypeError):
            self.jobs.fail(job_id, token, "SOURCE_IMPORT_INVALID")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import bounded CSV/XLSX attachments into private input collections"
    )
    parser.add_argument("--once", action="store_true")
    arguments = parser.parse_args(argv)
    try:
        settings = ConnectionWorkerSettings()
    except (ValidationError, ValueError):
        print(
            "Connection worker configuration invalid; review its separate environment.",
            file=sys.stderr,
        )
        return 2
    if not settings.connections_enabled:
        print("Connections disabled; no source requests made.")
        return 0
    database = create_database_engine(settings.connection_database_url.get_secret_value())
    storage = storage_from_settings(settings)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    worker = ConnectionWorker(
        settings,
        ConnectionJobs(
            database, ImportLimits(max_active_imports=settings.connection_max_active_imports)
        ),
        storage,
        stopping=stopping,
    )
    try:
        while not stopping.is_set():
            try:
                processed = worker.once()
            except RuntimeRoleError:
                print("Connection imports require the restricted worker role.", file=sys.stderr)
                return 2
            except SQLAlchemyError:
                print(
                    "Connection database unavailable. "
                    "Dispatched work will not be retried automatically.",
                    file=sys.stderr,
                )
                if arguments.once:
                    return 1
                processed = False
            if arguments.once:
                print(f"processed={int(processed)}")
                return 0
            if not processed:
                stopping.wait(settings.connection_poll_seconds)
        return 0
    finally:
        storage.close()
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
