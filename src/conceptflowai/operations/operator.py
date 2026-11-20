"""Reviewable local operator commands; physical deletion is always explicit."""

import argparse
import json
import sys
from contextlib import suppress
from dataclasses import asdict, dataclass
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.artifacts.configuration import storage_from_settings
from conceptflowai.artifacts.storage import S3Storage, StorageError
from conceptflowai.config import OperationsWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.operations.erasure_journal import (
    ErasureEvent,
    ErasureJournalError,
    FileErasureJournal,
    JournalReceipt,
    JournalWatermark,
)
from conceptflowai.operations.purge import PurgeClaim, PurgeError, PurgePlan, PurgeRepository
from conceptflowai.operations.purge_storage import (
    ObjectPurgePlan,
    PurgeStorageError,
    WorkspacePurgeStorage,
)
from conceptflowai.workflows.documents import canonical_hash


@dataclass(frozen=True)
class ReviewedPurge:
    metadata: PurgePlan
    objects: ObjectPurgePlan
    review_hash: str


def review_hash(metadata: PurgePlan, objects: ObjectPurgePlan) -> str:
    if metadata.workspace_id != objects.workspace_id:
        raise PurgeError("PURGE_OBJECT_SCOPE_INVALID")
    return canonical_hash(
        {
            "job_id": str(metadata.id),
            "generation": str(metadata.generation),
            "workspace_id": str(metadata.workspace_id),
            "metadata_plan_hash": metadata.plan_hash,
            "storage_hash": objects.storage_hash,
            "inventory_hash": objects.inventory_hash,
        }
    )


def verified_receipt(
    journal: FileErasureJournal, latest: JournalWatermark, plan: PurgePlan
) -> JournalReceipt:
    expected = ErasureEvent(plan.workspace_id, plan.id, plan.generation, plan.requested_at)
    for receipt in journal.verified(latest):
        if receipt.event == expected:
            return receipt
    raise PurgeError("PURGE_ERASURE_EVENT_MISSING")


class WorkspacePurgeOperator:
    def __init__(self, repository: PurgeRepository, storage: WorkspacePurgeStorage) -> None:
        self.repository, self.storage = repository, storage

    def review(self, job_id: UUID, generation: UUID) -> ReviewedPurge:
        plan = self.repository.plan(job_id, generation)

        def checkpoint() -> bool:
            current = self.repository.plan(job_id, generation)
            return current.plan_hash == plan.plan_hash and current.workspace_id == plan.workspace_id

        objects = self.storage.snapshot(plan.workspace_id, checkpoint)
        return ReviewedPurge(plan, objects, review_hash(plan, objects))

    def purge(
        self,
        reviewed: ReviewedPurge,
        expected_hash: str,
        journal: FileErasureJournal,
        latest: JournalWatermark,
        *,
        storage_writers_drained: bool,
        provider_calls_drained: bool,
        lease_seconds: int = 60,
    ) -> PurgeClaim:
        # Refresh both exact inventories before any destructive operation.
        current = self.review(reviewed.metadata.id, reviewed.metadata.generation)
        if current != reviewed or current.review_hash != expected_hash:
            raise PurgeError("PURGE_REVIEW_CHANGED")
        if not storage_writers_drained or not provider_calls_drained:
            raise PurgeError("PURGE_DRAIN_ATTESTATION_REQUIRED")
        receipt = verified_receipt(journal, latest, current.metadata)
        claim = self.repository.claim(
            current.metadata.id,
            current.metadata.generation,
            current.metadata.state_version,
            current.metadata.plan_hash,
            receipt,
            latest,
            storage_writers_drained=storage_writers_drained,
            provider_calls_drained=provider_calls_drained,
            lease_seconds=lease_seconds,
        )
        if claim.lease_token is None:
            raise PurgeError("PURGE_LEASE_REQUIRED")
        token = claim.lease_token

        def checkpoint() -> bool:
            live = self.repository.heartbeat(claim.id, token, lease_seconds)
            return (
                live.lease_token == token
                and live.workspace_id == claim.workspace_id
                and live.generation == claim.generation
                and live.state == "PURGING"
            )

        try:
            self.storage.delete(current.objects, checkpoint)
            if claim.phase == "OBJECTS":
                claim = self.repository.objects_verified_empty(claim.id, token)
            if claim.phase == "CONTENT":
                claim = self.repository.delete_content(claim.id, token)
            if claim.phase != "VERIFY":
                raise PurgeError("PURGE_PHASE_CONFLICT")
            if self.storage.snapshot(claim.workspace_id, checkpoint).versions:
                raise PurgeError("PURGE_OBJECTS_REMAIN")
            return self.repository.complete(claim.id, token)
        except Exception as error:
            code = (
                error.code
                if isinstance(error, PurgeError)
                else "PURGE_STORAGE_UNCERTAIN"
                if isinstance(error, (PurgeStorageError, StorageError))
                else "PURGE_OPERATOR_FAILED"
            )
            with suppress(PurgeError, SQLAlchemyError, RuntimeRoleError):
                self.repository.abandon(claim.id, token, code)
            raise


def _journal(settings: OperationsWorkerSettings) -> FileErasureJournal:
    if settings.erasure_journal_directory is None or settings.erasure_journal_key_path is None:
        raise PurgeError("PURGE_JOURNAL_CONFIGURATION_REQUIRED")
    return FileErasureJournal(
        settings.erasure_journal_directory,
        settings.erasure_journal_key_path,
        settings.erasure_journal_key_id,
    )


def _public_review(reviewed: ReviewedPurge) -> dict[str, object]:
    plan, objects = reviewed.metadata, reviewed.objects
    return {
        "job_id": str(plan.id),
        "workspace_id": str(plan.workspace_id),
        "generation": str(plan.generation),
        "state": plan.state,
        "phase": plan.phase,
        "state_version": plan.state_version,
        "not_before": plan.not_before.isoformat(),
        "metadata_counts": plan.record_counts,
        "active_leases": plan.active_leases,
        "uncertain_effects": plan.uncertain_effects,
        "blockers": list(plan.blockers),
        "object_versions": len(objects.versions),
        "delete_markers": sum(item.is_delete_marker for item in objects.versions),
        "review_hash": reviewed.review_hash,
        "required_attestations": [
            "storage writers drained",
            "external provider calls drained",
            "latest erasure watermark independently retained",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Review, record and explicitly purge one fenced workspace"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "record-erasure", "purge", "replay-fence"):
        command = commands.add_parser(name)
        command.add_argument("--job-id", type=UUID, required=True)
        command.add_argument("--generation", type=UUID, required=True)
        if name != "plan":
            command.add_argument("--expected-sequence", type=int, required=True)
            command.add_argument("--expected-head", required=True)
        if name == "purge":
            command.add_argument("--confirm-plan", required=True)
            command.add_argument("--storage-writers-drained", action="store_true")
            command.add_argument("--provider-calls-drained", action="store_true")
        if name == "replay-fence":
            command.add_argument("--old-deployment-fenced", action="store_true", required=True)
    arguments = parser.parse_args(argv)
    database = storage = None
    try:
        settings = OperationsWorkerSettings()
        if arguments.command != "plan" and not settings.operations_purge_enabled:
            raise PurgeError("PURGE_OPERATOR_DISABLED")
        database = create_database_engine(settings.operations_database_url.get_secret_value())
        repository = PurgeRepository(database)
        latest = (
            JournalWatermark(arguments.expected_sequence, arguments.expected_head)
            if arguments.command != "plan"
            else None
        )
        if arguments.command == "replay-fence":
            assert latest is not None
            rows = _journal(settings).verified(latest)
            receipt = next(
                (
                    row
                    for row in rows
                    if row.event.deletion_job_id == arguments.job_id
                    and row.event.generation == arguments.generation
                ),
                None,
            )
            if receipt is None:
                raise PurgeError("PURGE_ERASURE_EVENT_MISSING")
            plan = repository.replay_fence(receipt, latest)
            print(
                json.dumps(
                    {
                        "state": plan.state,
                        "job_id": str(plan.id),
                        "workspace_id": str(plan.workspace_id),
                        "generation": str(plan.generation),
                        "workers_must_remain_stopped": True,
                    }
                )
            )
            return 0
        plan = repository.plan(arguments.job_id, arguments.generation)
        if arguments.command == "record-erasure":
            assert latest is not None
            receipt = _journal(settings).append(
                ErasureEvent(plan.workspace_id, plan.id, plan.generation, plan.requested_at), latest
            )
            print(
                json.dumps(
                    {
                        "recorded": True,
                        "watermark": asdict(receipt.watermark),
                        "retain_independently_before_purge": True,
                        "physical_deletion_started": False,
                    }
                )
            )
            return 0
        settings.require_object_store()
        storage = storage_from_settings(settings)
        if not isinstance(storage, S3Storage):
            raise PurgeStorageError("PURGE_STORAGE_PROFILE_UNSUPPORTED")
        operator = WorkspacePurgeOperator(repository, WorkspacePurgeStorage(storage))
        reviewed = operator.review(plan.id, plan.generation)
        if arguments.command == "plan":
            print(json.dumps(_public_review(reviewed), sort_keys=True))
            return 0
        assert latest is not None
        completed = operator.purge(
            reviewed,
            arguments.confirm_plan,
            _journal(settings),
            latest,
            storage_writers_drained=arguments.storage_writers_drained,
            provider_calls_drained=arguments.provider_calls_drained,
            lease_seconds=settings.operations_lease_seconds,
        )
        print(
            json.dumps(
                {
                    "state": completed.state,
                    "phase": completed.phase,
                    "job_id": str(completed.id),
                    "workspace_id": str(completed.workspace_id),
                    "backup_erasure": "operator retention policy and external recovery controls "
                    "still apply",
                }
            )
        )
        return 0
    except (PurgeError, ErasureJournalError, PurgeStorageError) as error:
        print(error.code if isinstance(error, PurgeError) else str(error), file=sys.stderr)
        return 1
    except (ValidationError, ValueError):
        print(
            "Operations configuration invalid; review the separate local operator environment.",
            file=sys.stderr,
        )
        return 2
    except (SQLAlchemyError, RuntimeRoleError, StorageError):
        print(
            "Operations dependency unavailable; review durable status before retrying.",
            file=sys.stderr,
        )
        return 1
    except Exception:
        print("Operations failed; inspect durable status before retrying.", file=sys.stderr)
        return 1
    finally:
        if storage is not None:
            storage.close()
        if database is not None:
            database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
