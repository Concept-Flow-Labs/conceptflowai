"""Execute-only operator purge boundary; journal authentication stays outside SQL.

The CLI must verify JournalReceipt membership in the independently pinned latest
journal before calling this repository. SQL records that trusted operator
attestation, never a signing key. No storage/provider IO runs in its transactions.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from conceptflowai.db import transaction
from conceptflowai.operations.erasure_journal import JournalReceipt, JournalWatermark


class PurgeError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PurgePlan:
    id: UUID
    workspace_id: UUID
    generation: UUID
    state: str
    phase: str
    state_version: int
    requested_at: datetime
    not_before: datetime
    record_counts: dict[str, int] = field(repr=False)
    active_leases: int
    uncertain_effects: int
    workspace_present: bool
    blockers: tuple[str, ...]
    plan_hash: str
    storage_writers_drained_required: bool = True
    provider_calls_drained_required: bool = True


@dataclass(frozen=True)
class PurgeClaim:
    id: UUID
    workspace_id: UUID
    generation: UUID
    lease_token: UUID | None = field(repr=False)
    lease_expires_at: datetime | None
    phase: str
    state: str
    state_version: int


class PurgeRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def plan(self, job_id: UUID, generation: UUID) -> PurgePlan:
        return _plan(self._call("operations_purge_plan", {"job": job_id, "generation": generation}))

    def replay_fence(self, journal: JournalReceipt, latest: JournalWatermark) -> PurgePlan:
        return _plan(self._call("operations_purge_replay", {"journal": _journal(journal, latest)}))

    def claim(
        self,
        job_id: UUID,
        generation: UUID,
        expected_state_version: int,
        plan_hash: str,
        journal: JournalReceipt,
        latest: JournalWatermark,
        *,
        storage_writers_drained: bool,
        provider_calls_drained: bool,
        lease_seconds: int = 120,
    ) -> PurgeClaim:
        if (
            type(expected_state_version) is not int
            or expected_state_version < 1
            or not isinstance(plan_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", plan_hash) is None
            or storage_writers_drained is not True
            or provider_calls_drained is not True
        ):
            raise PurgeError("PURGE_INPUT_INVALID")
        _lease(lease_seconds)
        return _claim(
            self._call(
                "operations_purge_claim",
                {
                    "job": job_id,
                    "generation": generation,
                    "version": expected_state_version,
                    "hash": plan_hash,
                    "journal": _journal(journal, latest),
                    "writers": storage_writers_drained,
                    "providers": provider_calls_drained,
                    "seconds": lease_seconds,
                    "token": uuid4(),
                },
            )
        )

    def heartbeat(self, job_id: UUID, token: UUID, lease_seconds: int = 120) -> PurgeClaim:
        _lease(lease_seconds)
        return _claim(
            self._call(
                "operations_purge_heartbeat",
                {
                    "job": job_id,
                    "token": token,
                    "seconds": lease_seconds,
                },
            )
        )

    def objects_verified_empty(self, job_id: UUID, token: UUID) -> PurgeClaim:
        return _claim(
            self._call("operations_purge_objects_verified", {"job": job_id, "token": token})
        )

    def delete_content(self, job_id: UUID, token: UUID) -> PurgeClaim:
        return _claim(
            self._call("operations_purge_delete_content", {"job": job_id, "token": token})
        )

    def complete(self, job_id: UUID, token: UUID) -> PurgeClaim:
        return _claim(self._call("operations_purge_complete", {"job": job_id, "token": token}))

    def abandon(self, job_id: UUID, token: UUID, code: str) -> PurgeClaim:
        if not isinstance(code, str) or re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) is None:
            raise PurgeError("PURGE_INPUT_INVALID")
        return _claim(
            self._call("operations_purge_abandon", {"job": job_id, "token": token, "code": code})
        )

    def _call(self, function: str, arguments: dict[str, Any]) -> dict[str, Any]:
        for name in ("job", "generation", "token"):
            if name in arguments and not isinstance(arguments[name], UUID):
                raise PurgeError("PURGE_INPUT_INVALID")
        # Function names and positional argument order are internal constants.
        values = ",".join(
            "CAST(:journal AS jsonb)" if name == "journal" else ":" + name for name in arguments
        )
        try:
            with self._transaction() as session:
                value = session.scalar(text(f"SELECT public.{function}({values})"), arguments)
                if not isinstance(value, dict):
                    raise PurgeError("PURGE_RESULT_INVALID")
                return value
        except DBAPIError as error:
            primary = getattr(getattr(error.orig, "diag", None), "message_primary", "")
            code = (
                primary
                if re.fullmatch(r"PURGE_[A-Z_]{1,60}", primary or "")
                else "PURGE_DATABASE_FAILURE"
            )
            raise PurgeError(code) from None

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_purge_operator_role(self.engine)
        with transaction(self.engine) as session:
            session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
            session.execute(text("SET LOCAL lock_timeout='2s'"))
            session.execute(text("SET LOCAL statement_timeout='30s'"))
            yield session


def verify_purge_operator_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user='conceptflowai_purge_operator' AND session_user=current_user "
                "AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreatedb OR r.rolcreaterole "
                "OR r.rolreplication OR r.rolinherit) "
                "AND NOT EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid) "
                "AND NOT EXISTS(SELECT 1 FROM pg_class c "
                "WHERE c.relnamespace='public'::regnamespace "
                "AND c.relkind IN ('r','p') AND (c.relowner=r.oid "
                "OR has_table_privilege(r.oid,c.oid,"
                "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
                "OR has_any_column_privilege(r.oid,c.oid,'SELECT,INSERT,UPDATE,REFERENCES'))) "
                "FROM pg_roles r WHERE r.rolname=current_user"
            )
        )
    if allowed is not True:
        raise PurgeError("PURGE_PRINCIPAL_INVALID")


def _lease(seconds: int) -> None:
    if type(seconds) is not int or not 30 <= seconds <= 120:
        raise PurgeError("PURGE_INPUT_INVALID")


def _journal(receipt: JournalReceipt, latest: JournalWatermark) -> str:
    import json

    if (
        not isinstance(receipt, JournalReceipt)
        or not isinstance(latest, JournalWatermark)
        or latest.sequence < receipt.watermark.sequence
        or receipt.watermark.sequence < 1
        or (latest.sequence == receipt.watermark.sequence and latest != receipt.watermark)
        or receipt.entry_hash != receipt.watermark.head_hash
        or not isinstance(receipt.key_id, str)
        or re.fullmatch(r"[A-Za-z0-9._-]{1,100}", receipt.key_id) is None
    ):
        raise PurgeError("PURGE_JOURNAL_INVALID")
    event = receipt.event
    return json.dumps(
        {
            "id": str(event.deletion_job_id),
            "workspace_id": str(event.workspace_id),
            "generation": str(event.generation),
            "requested_at": event.requested_at.astimezone(UTC).isoformat(),
            "entry_hash": receipt.entry_hash,
            "entry_sequence": receipt.watermark.sequence,
            "key_id": receipt.key_id,
            "watermark_sequence": latest.sequence,
            "watermark_hash": latest.head_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _time(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except (ValueError, TypeError):
        raise PurgeError("PURGE_RESULT_INVALID") from None


def _plan(value: dict[str, Any]) -> PurgePlan:
    try:
        return PurgePlan(
            id=UUID(value["id"]),
            workspace_id=UUID(value["workspace_id"]),
            generation=UUID(value["generation"]),
            state=value["state"],
            phase=value["phase"],
            state_version=value["state_version"],
            requested_at=_time(value["requested_at"]),
            not_before=_time(value["not_before"]),
            record_counts=value["record_counts"],
            active_leases=value["active_leases"],
            uncertain_effects=value["uncertain_effects"],
            workspace_present=value["workspace_present"],
            blockers=tuple(value["blockers"]),
            plan_hash=value["plan_hash"],
        )
    except (KeyError, TypeError, ValueError):
        raise PurgeError("PURGE_RESULT_INVALID") from None


def _claim(value: dict[str, Any]) -> PurgeClaim:
    try:
        return PurgeClaim(
            id=UUID(value["id"]),
            workspace_id=UUID(value["workspace_id"]),
            generation=UUID(value["generation"]),
            state=value["state"],
            phase=value["phase"],
            state_version=value["state_version"],
            lease_token=UUID(value["lease_token"]) if value.get("lease_token") else None,
            lease_expires_at=_time(value["lease_expires_at"])
            if value.get("lease_expires_at")
            else None,
        )
    except (KeyError, TypeError, ValueError):
        raise PurgeError("PURGE_RESULT_INVALID") from None
