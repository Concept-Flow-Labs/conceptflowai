"""Durable inbound-source grants and bounded import jobs; never credentials."""

from __future__ import annotations

import builtins
import copy
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Engine, and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, UPLOAD_PROFILES, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.models import Artifact
from conceptflowai.connections.broker import SourceAuthority
from conceptflowai.connections.models import (
    ConnectionRequestWindow,
    ConnectionWorkspaceCapacity,
    SourceConnection,
    SourceImportFile,
    SourceImportJob,
    SourceImportJobFile,
    SourcePollOccurrence,
)
from conceptflowai.connections.source_types import SourceCursor, SourceItem, SourcePage
from conceptflowai.db import RuntimeRoleError, transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.scheduling.models import InputCollection, InputItem
from conceptflowai.scheduling.repository import SchedulingInputError, _artifact_policy
from conceptflowai.tenancy.models import Membership, User
from conceptflowai.workflows.documents import canonical_hash

_HASH = re.compile(r"^[0-9a-f]{64}$")
_ACTIVE_JOBS = {"QUEUED", "RUNNING", "WAITING_SCAN", "FINALIZING"}
_TERMINAL_JOBS = {"SUCCEEDED", "FAILED", "CANCELLED", "NEEDS_ATTENTION"}
_SQL_LOCK_TIMEOUT = "2s"
_SQL_STATEMENT_TIMEOUT = "5s"


class ConnectionNotFoundError(Exception):
    pass


class ConnectionPermissionError(Exception):
    pass


class ConnectionConflictError(Exception):
    pass


class ConnectionIdempotencyConflict(Exception):
    pass


class ConnectionCapacityError(Exception):
    pass


class ConnectionInputError(Exception):
    def __init__(
        self, code: str = "CONNECTION_INPUT_INVALID", *, minimum_poll_minutes: int | None = None
    ) -> None:
        self.code = code
        self.minimum_poll_minutes = minimum_poll_minutes
        super().__init__(code)


@dataclass(frozen=True)
class PolicyPin:
    """Public policy metadata derived from trusted operator configuration only."""

    policy_id: str
    policy_hash: str
    source_identity: str
    credential_version: int
    daily_request_limit: int = 5000
    max_messages_per_import: int = 5
    max_import_bytes: int = 26_214_400
    grant_max_days: int = 30
    requests_per_operation: int = 40

    def __post_init__(self) -> None:
        if (
            not isinstance(self.policy_id, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", self.policy_id)
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in (self.policy_hash, self.source_identity)
            )
            or any(
                type(value) is not int or not 1 <= value <= ceiling
                for value, ceiling in (
                    (self.credential_version, 2_147_483_647),
                    (self.daily_request_limit, 10_000),
                    (self.max_messages_per_import, 5),
                    (self.max_import_bytes, 26_214_400),
                    (self.grant_max_days, 90),
                    (self.requests_per_operation, 40),
                )
            )
        ):
            raise ConnectionInputError

    @property
    def request_allowance(self) -> int:
        # Each IMAP operation has its own hard wire/request budget. Conservatively
        # reserve one list operation plus every permitted message read.
        return (1 + self.max_messages_per_import) * self.requests_per_operation


@dataclass(frozen=True)
class ImportLimits:
    max_active_imports: int = 1
    max_connections: int = 100
    max_items_per_collection: int = 1000
    job_timeout_seconds: int = 900
    upload_ttl_seconds: int = 300
    artifact_retention_seconds: int = 604_800

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not int or not minimum <= value <= maximum
                for value, minimum, maximum in (
                    (self.max_active_imports, 1, 5),
                    (self.max_connections, 1, 100),
                    (self.max_items_per_collection, 1, 1000),
                    (self.job_timeout_seconds, 60, 3600),
                    (self.upload_ttl_seconds, 30, 900),
                    (self.artifact_retention_seconds, 900, 30 * 86_400),
                )
            )
            or self.upload_ttl_seconds > self.artifact_retention_seconds
        ):
            raise ConnectionInputError


@dataclass(frozen=True)
class ConnectionSpec:
    name: str = field(repr=False)
    collection_id: UUID
    collection_policy_version: int
    collection_policy_hash: str
    policy: PolicyPin
    start_mode: Literal["new_only", "existing"] = "new_only"
    grant_days: int = 30
    replaces_connection_id: UUID | None = None
    poll_every_minutes: int | None = None


@dataclass(frozen=True)
class ConnectionRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    name: str = field(repr=False)
    provider: str
    policy_id: str
    policy_hash: str
    source_identity: str
    credential_version: int
    collection_id: UUID
    collection_policy_version: int
    collection_policy_hash: str
    authorized_role: str
    daily_request_limit: int
    max_messages_per_import: int
    max_import_bytes: int
    requests_per_operation: int
    grant_max_days: int
    start_mode: str
    scope_hash: str
    state: str
    state_version: int
    revocation_generation: int
    expires_at: datetime
    authorized_at: datetime | None
    replaces_connection_id: UUID | None
    cursor: dict[str, str | int | None] | None = field(repr=False)
    error_code: str | None
    created_at: datetime
    updated_at: datetime
    poll_every_minutes: int | None = None
    next_poll_at: datetime | None = None


@dataclass(frozen=True)
class PollOccurrenceRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    connection_id: UUID
    connection_version: int
    revocation_generation: int
    scope_hash: str
    due_from: datetime
    scheduled_for: datetime
    state: str
    skipped_count: int
    error_code: str | None
    job_id: UUID | None
    created_at: datetime


@dataclass(frozen=True)
class ImportJobRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    connection_id: UUID
    connection_version: int
    revocation_generation: int
    scope_hash: str
    state: str
    state_version: int
    retry_of_job_id: UUID | None
    attempts: int
    request_allowance: int
    request_day: date | None
    reservation_state: str
    dispatched_at: datetime | None
    cursor_before: dict[str, str | int | None] | None = field(repr=False)
    cursor_after: dict[str, str | int | None] | None = field(repr=False)
    page_items: list[dict[str, int]] | None = field(repr=False)
    page_started: bool
    started_uids: list[int] = field(repr=False)
    completed_uids: list[int] = field(repr=False)
    inflight_uid: int | None
    file_count: int
    total_bytes: int
    error_code: str | None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    poll_occurrence_id: UUID | None = None


@dataclass(frozen=True)
class ImportClaim:
    job: ImportJobRecord
    connection: ConnectionRecord
    lease_token: UUID = field(repr=False)
    lease_expires_at: datetime
    finalization: bool


@dataclass(frozen=True)
class ImportFileSpec:
    """Only bounded receipt metadata; message bodies and file bytes stay outside SQL."""

    source_identity: str
    uidvalidity: int
    uid: int
    part: str
    file_name: str = field(repr=False)
    media_type: Literal[
        "text/csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ]
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ImportFileRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    collection_id: UUID
    first_connection_id: UUID
    first_job_id: UUID
    source_identity: str
    uidvalidity: int
    uid: int
    part: str
    receipt_hash: str
    artifact_id: UUID
    object_key: str = field(repr=False)
    file_name: str = field(repr=False)
    media_type: str
    sha256: str
    size_bytes: int
    object_version_id: str | None = field(repr=False)
    state: str
    input_item_id: UUID | None
    error_code: str | None
    created_at: datetime


@dataclass(frozen=True)
class SourceUploadIntent:
    file: ImportFileRecord
    job_id: UUID
    lease_token: UUID = field(repr=False)
    expires_at: datetime


def _record[RecordT](kind: type[RecordT], row: object) -> RecordT:
    return kind(
        **{name: copy.deepcopy(getattr(row, name)) for name in vars(kind)["__dataclass_fields__"]}
    )


def _now(session: Session) -> datetime:
    now = session.scalar(select(func.public.connection_clock()))
    assert isinstance(now, datetime)
    return now.astimezone(UTC)


def _command(key: str, request_hash: str) -> None:
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= 128
        or any(ord(char) < 32 or ord(char) == 127 for char in key)
        or not isinstance(request_hash, str)
        or not _HASH.fullmatch(request_hash)
    ):
        raise ConnectionInputError


def _page_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ConnectionInputError


def _version(version: int) -> None:
    if type(version) is not int or not 1 <= version <= 2_147_483_647:
        raise ConnectionInputError


def _builder(session: Session, user_id: UUID, workspace_id: UUID, *, edit: bool = True) -> str:
    if not workspace_active(session, workspace_id, lock=edit):
        raise ConnectionNotFoundError
    role = session.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.workspace_id == workspace_id,
            Membership.user_id == user_id,
            User.active.is_(True),
        )
    )
    if role is None:
        raise ConnectionNotFoundError
    if edit and role not in {"owner", "admin", "builder"}:
        raise ConnectionPermissionError
    return str(role)


def _identity_lock(session: Session) -> None:
    session.execute(
        text(
            "SELECT pg_advisory_xact_lock_shared("
            "hashtextextended('connection-identity-authority-v1',0))"
        )
    )


def _bound_transaction(session: Session) -> None:
    session.execute(
        text(
            "SELECT set_config('lock_timeout',:lock_timeout,true), "
            "set_config('statement_timeout',:statement_timeout,true)"
        ),
        {"lock_timeout": _SQL_LOCK_TIMEOUT, "statement_timeout": _SQL_STATEMENT_TIMEOUT},
    )


def _scope(row: SourceConnection) -> dict[str, object]:
    value: dict[str, object] = {
        "connection_id": str(row.id),
        "workspace_id": str(row.workspace_id),
        "owner_user_id": str(row.owner_user_id),
        "provider": row.provider,
        "policy_id": row.policy_id,
        "policy_hash": row.policy_hash,
        "source_identity": row.source_identity,
        "credential_version": row.credential_version,
        "collection_id": str(row.collection_id),
        "collection_policy_version": row.collection_policy_version,
        "collection_policy_hash": row.collection_policy_hash,
        "authorized_role": row.authorized_role,
        "daily_request_limit": row.daily_request_limit,
        "max_messages_per_import": row.max_messages_per_import,
        "max_import_bytes": row.max_import_bytes,
        "requests_per_operation": row.requests_per_operation,
        "grant_max_days": row.grant_max_days,
        "start_mode": row.start_mode,
        "expires_at": row.expires_at.astimezone(UTC).isoformat(),
        "replaces_connection_id": str(row.replaces_connection_id)
        if row.replaces_connection_id
        else None,
    }
    # Existing manual grants retain their exact reviewed hash after migration.
    if row.poll_every_minutes is not None:
        value["poll_every_minutes"] = row.poll_every_minutes
    return value


def minimum_poll_minutes(policy: PolicyPin) -> int | None:
    allowed_daily_polls = policy.daily_request_limit // policy.request_allowance
    if allowed_daily_polls == 0:
        return None
    return max(5, (1440 + allowed_daily_polls - 1) // allowed_daily_polls)


def _poll_cadence(policy: PolicyPin, minutes: int | None) -> None:
    if minutes is None:
        return
    if type(minutes) is not int or not 5 <= minutes <= 1440:
        raise ConnectionInputError("SOURCE_POLL_INTERVAL_INVALID")
    minimum = minimum_poll_minutes(policy)
    if minimum is None or minutes < minimum:
        raise ConnectionInputError(
            "SOURCE_POLL_INTERVAL_UNAFFORDABLE", minimum_poll_minutes=minimum
        )


def _pin_matches(row: SourceConnection, policy: PolicyPin) -> bool:
    return all(getattr(row, key) == value for key, value in asdict(policy).items())


def _capacity(
    session: Session, workspace_id: UUID, *, create: bool = False
) -> ConnectionWorkspaceCapacity:
    if create:
        session.execute(
            insert(ConnectionWorkspaceCapacity)
            .values(workspace_id=workspace_id, active_imports=0)
            .on_conflict_do_nothing(index_elements=[ConnectionWorkspaceCapacity.workspace_id])
        )
    row = session.scalar(
        select(ConnectionWorkspaceCapacity)
        .where(ConnectionWorkspaceCapacity.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ConnectionConflictError
    return row


def _new_import_job(
    connection: SourceConnection,
    now: datetime,
    key: str,
    request_hash: str,
    limits: ImportLimits,
    *,
    retry_of_job_id: UUID | None = None,
    poll_occurrence_id: UUID | None = None,
    job_id: UUID | None = None,
) -> SourceImportJob:
    return SourceImportJob(
        id=job_id or uuid4(),
        workspace_id=connection.workspace_id,
        owner_user_id=connection.owner_user_id,
        connection_id=connection.id,
        connection_version=connection.state_version,
        revocation_generation=connection.revocation_generation,
        scope_hash=connection.scope_hash,
        state="QUEUED",
        state_version=1,
        retry_of_job_id=retry_of_job_id,
        poll_occurrence_id=poll_occurrence_id,
        attempts=0,
        request_allowance=(1 + connection.max_messages_per_import)
        * connection.requests_per_operation,
        max_active_imports=limits.max_active_imports,
        capacity_held=True,
        request_day=None,
        reservation_state="NONE",
        dispatched_at=None,
        cursor_before=copy.deepcopy(connection.cursor),
        cursor_after=None,
        page_items=None,
        page_started=False,
        started_uids=[],
        completed_uids=[],
        inflight_uid=None,
        file_count=0,
        total_bytes=0,
        lease_token=None,
        lease_expires_at=None,
        lease_epoch=0,
        worker_id=None,
        error_code=None,
        expires_at=min(connection.expires_at, now + timedelta(seconds=limits.job_timeout_seconds)),
        idempotency_key=key,
        request_hash=request_hash,
        created_at=now,
        updated_at=now,
        finished_at=None,
    )


def _poll_slot(
    due_from: datetime, now: datetime, minutes: int
) -> tuple[datetime, datetime, int] | None:
    if (
        due_from.utcoffset() is None
        or now.utcoffset() is None
        or type(minutes) is not int
        or not 5 <= minutes <= 1440
    ):
        raise ConnectionInputError("SOURCE_POLL_TIME_INVALID")
    due_from, now = due_from.astimezone(UTC), now.astimezone(UTC)
    if due_from > now:
        return None
    interval = timedelta(minutes=minutes)
    skipped = (now - due_from) // interval
    scheduled_for = due_from + skipped * interval
    try:
        return scheduled_for, scheduled_for + interval, skipped
    except OverflowError:
        raise ConnectionInputError("SOURCE_POLL_TIME_INVALID") from None


class ConnectionsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self, user_id: UUID, workspace_id: UUID | None = None) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            _bound_transaction(session)
            yield session

    @staticmethod
    def _owned(session: Session, user_id: UUID, connection_id: UUID) -> SourceConnection:
        row = session.scalar(
            select(SourceConnection).where(
                SourceConnection.id == connection_id, SourceConnection.owner_user_id == user_id
            )
        )
        if row is None:
            raise ConnectionNotFoundError
        _builder(session, user_id, row.workspace_id, edit=False)
        return row

    @staticmethod
    def _locked(session: Session, user_id: UUID, connection_id: UUID) -> SourceConnection:
        row = ConnectionsRepository._owned(session, user_id, connection_id)
        session.scalar(
            text("SELECT connection_lock_authority(:connection)"), {"connection": connection_id}
        )
        _builder(session, user_id, row.workspace_id)
        _capacity(session, row.workspace_id, create=True)
        locked = session.scalar(
            select(SourceConnection)
            .where(SourceConnection.id == connection_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert locked is not None
        _builder(session, user_id, locked.workspace_id)
        return locked

    def create(
        self,
        user_id: UUID,
        workspace_id: UUID,
        spec: ConnectionSpec,
        key: str,
        request_hash: str,
        limits: ImportLimits = ImportLimits(),
    ) -> ConnectionRecord:
        _command(key, request_hash)
        _poll_cadence(spec.policy, spec.poll_every_minutes)
        if (
            not isinstance(spec.name, str)
            or not 1 <= len(spec.name.strip()) <= 100
            or any(ord(char) < 32 or ord(char) == 127 for char in spec.name)
            or not isinstance(spec.collection_id, UUID)
            or type(spec.collection_policy_version) is not int
            or spec.collection_policy_version != 1
            or not isinstance(spec.collection_policy_hash, str)
            or not _HASH.fullmatch(spec.collection_policy_hash)
            or spec.start_mode not in {"new_only", "existing"}
            or type(spec.grant_days) is not int
            or not 1 <= spec.grant_days <= spec.policy.grant_max_days
            or (
                spec.replaces_connection_id is not None
                and not isinstance(spec.replaces_connection_id, UUID)
            )
        ):
            raise ConnectionInputError
        with self._transaction(user_id, workspace_id) as session:
            _identity_lock(session)
            role = _builder(session, user_id, workspace_id)
            _capacity(session, workspace_id, create=True)
            existing = session.scalar(
                select(SourceConnection).where(
                    SourceConnection.workspace_id == workspace_id,
                    SourceConnection.owner_user_id == user_id,
                    SourceConnection.idempotency_key == key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise ConnectionIdempotencyConflict
                return _record(ConnectionRecord, existing)
            collection = session.scalar(
                select(InputCollection).where(
                    InputCollection.id == spec.collection_id,
                    InputCollection.workspace_id == workspace_id,
                    InputCollection.owner_user_id == user_id,
                )
            )
            if collection is None:
                raise ConnectionNotFoundError
            if (
                collection.state != "ACTIVE"
                or collection.policy_version != spec.collection_policy_version
                or collection.policy_hash != spec.collection_policy_hash
            ):
                raise ConnectionConflictError
            count = (
                session.scalar(
                    select(func.count())
                    .select_from(SourceConnection)
                    .where(
                        SourceConnection.workspace_id == workspace_id,
                        SourceConnection.owner_user_id == user_id,
                    )
                )
                or 0
            )
            if count >= limits.max_connections:
                raise ConnectionCapacityError
            if spec.replaces_connection_id is not None:
                replaced = self._owned(session, user_id, spec.replaces_connection_id)
                if replaced.workspace_id != workspace_id or replaced.state not in {
                    "REVOKED",
                    "NEEDS_AUTH",
                    "PAUSED",
                }:
                    raise ConnectionConflictError
            now = _now(session)
            row = SourceConnection(
                id=uuid4(),
                workspace_id=workspace_id,
                owner_user_id=user_id,
                name=spec.name.strip(),
                provider="imap",
                collection_id=spec.collection_id,
                collection_policy_version=spec.collection_policy_version,
                collection_policy_hash=spec.collection_policy_hash,
                authorized_role=role,
                **asdict(spec.policy),
                start_mode=spec.start_mode,
                poll_every_minutes=spec.poll_every_minutes,
                next_poll_at=None,
                scope_hash="0" * 64,
                state="DRAFT",
                state_version=1,
                revocation_generation=1,
                expires_at=now + timedelta(days=spec.grant_days),
                authorized_at=None,
                replaces_connection_id=spec.replaces_connection_id,
                cursor=None,
                error_code=None,
                idempotency_key=key,
                request_hash=request_hash,
                created_at=now,
                updated_at=now,
            )
            row.scope_hash = canonical_hash(_scope(row))
            session.add(row)
            session.flush()
            return _record(ConnectionRecord, row)

    def get(self, user_id: UUID, connection_id: UUID) -> ConnectionRecord:
        with self._transaction(user_id) as session:
            return _record(ConnectionRecord, self._owned(session, user_id, connection_id))

    def list(self, user_id: UUID, workspace_id: UUID, limit: int = 50) -> list[ConnectionRecord]:
        _page_limit(limit)
        with self._transaction(user_id, workspace_id) as session:
            _builder(session, user_id, workspace_id, edit=False)
            return [
                _record(ConnectionRecord, row)
                for row in session.scalars(
                    select(SourceConnection)
                    .where(
                        SourceConnection.workspace_id == workspace_id,
                        SourceConnection.owner_user_id == user_id,
                    )
                    .order_by(SourceConnection.created_at.desc(), SourceConnection.id.desc())
                    .limit(limit)
                )
            ]

    def activate(
        self,
        user_id: UUID,
        connection_id: UUID,
        version: int,
        scope_hash: str,
        policy: PolicyPin,
    ) -> ConnectionRecord:
        _version(version)
        with self._transaction(user_id) as session:
            row = self._locked(session, user_id, connection_id)
            now = _now(session)
            if (
                row.state_version != version
                or row.scope_hash != scope_hash
                or row.scope_hash != canonical_hash(_scope(row))
                or row.expires_at <= now
                or row.state not in {"DRAFT", "PAUSED"}
                or not _pin_matches(row, policy)
                or _builder(session, user_id, row.workspace_id) != row.authorized_role
            ):
                raise ConnectionConflictError
            collection = session.get(InputCollection, row.collection_id)
            if (
                collection is None
                or collection.state != "ACTIVE"
                or collection.policy_version != row.collection_policy_version
                or collection.policy_hash != row.collection_policy_hash
            ):
                raise ConnectionConflictError
            row.state, row.state_version = "ACTIVE", row.state_version + 1
            row.authorized_at, row.updated_at, row.error_code = now, now, None
            row.next_poll_at = now if row.poll_every_minutes is not None else None
            session.flush()
            return _record(ConnectionRecord, row)

    def pause(self, user_id: UUID, connection_id: UUID, version: int) -> ConnectionRecord:
        return self._change_state(user_id, connection_id, version, "PAUSED")

    def revoke(self, user_id: UUID, connection_id: UUID, version: int) -> ConnectionRecord:
        return self._change_state(user_id, connection_id, version, "REVOKED")

    def _change_state(
        self, user_id: UUID, connection_id: UUID, version: int, state: str
    ) -> ConnectionRecord:
        _version(version)
        with self._transaction(user_id) as session:
            row = self._locked(session, user_id, connection_id)
            if row.state_version != version or row.state == "REVOKED":
                raise ConnectionConflictError
            if row.state != state:
                now = _now(session)
                row.state, row.state_version = state, row.state_version + 1
                row.revocation_generation += 1
                row.updated_at = now
                row.next_poll_at = None
            session.flush()
            return _record(ConnectionRecord, row)

    def queue_import(
        self,
        user_id: UUID,
        connection_id: UUID,
        version: int,
        key: str,
        request_hash: str,
        *,
        retry_of_job_id: UUID | None = None,
        limits: ImportLimits = ImportLimits(),
    ) -> ImportJobRecord:
        _command(key, request_hash)
        _version(version)
        with self._transaction(user_id) as session:
            connection = self._locked(session, user_id, connection_id)
            existing = session.scalar(
                select(SourceImportJob).where(
                    SourceImportJob.workspace_id == connection.workspace_id,
                    SourceImportJob.owner_user_id == user_id,
                    SourceImportJob.idempotency_key == key,
                )
            )
            if existing is not None:
                if existing.request_hash != request_hash or existing.connection_id != connection_id:
                    raise ConnectionIdempotencyConflict
                return _record(ImportJobRecord, existing)
            now = _now(session)
            if connection.state_version != version or not session.scalar(
                text("SELECT connection_authorized(:connection)"), {"connection": connection_id}
            ):
                raise ConnectionConflictError
            capacity = _capacity(session, connection.workspace_id)
            if capacity.active_imports >= limits.max_active_imports or session.scalar(
                select(SourceImportJob.id).where(
                    SourceImportJob.connection_id == connection_id,
                    SourceImportJob.state.in_(_ACTIVE_JOBS),
                )
            ):
                raise ConnectionCapacityError
            previous = None
            if retry_of_job_id is not None:
                previous = session.scalar(
                    select(SourceImportJob).where(
                        SourceImportJob.id == retry_of_job_id,
                        SourceImportJob.workspace_id == connection.workspace_id,
                        SourceImportJob.owner_user_id == user_id,
                    )
                )
                if (
                    previous is None
                    or previous.state not in {"FAILED", "CANCELLED", "NEEDS_ATTENTION"}
                    or previous.connection_id != connection_id
                ):
                    raise ConnectionConflictError
            row = _new_import_job(
                connection, now, key, request_hash, limits, retry_of_job_id=retry_of_job_id
            )
            session.add(row)
            capacity.active_imports += 1
            session.flush()
            return _record(ImportJobRecord, row)

    def get_job(self, user_id: UUID, job_id: UUID) -> ImportJobRecord:
        with self._transaction(user_id) as session:
            job = session.scalar(
                select(SourceImportJob).where(
                    SourceImportJob.id == job_id, SourceImportJob.owner_user_id == user_id
                )
            )
            if job is None:
                raise ConnectionNotFoundError
            _builder(session, user_id, job.workspace_id, edit=False)
            return _record(ImportJobRecord, job)

    def list_jobs(
        self, user_id: UUID, connection_id: UUID, limit: int = 50
    ) -> builtins.list[ImportJobRecord]:
        _page_limit(limit)
        with self._transaction(user_id) as session:
            self._owned(session, user_id, connection_id)
            return [
                _record(ImportJobRecord, row)
                for row in session.scalars(
                    select(SourceImportJob)
                    .where(
                        SourceImportJob.connection_id == connection_id,
                        SourceImportJob.owner_user_id == user_id,
                    )
                    .order_by(SourceImportJob.created_at.desc(), SourceImportJob.id.desc())
                    .limit(limit)
                )
            ]

    def list_files(
        self, user_id: UUID, job_id: UUID, limit: int = 100
    ) -> builtins.list[ImportFileRecord]:
        _page_limit(limit)
        with self._transaction(user_id) as session:
            job = session.scalar(
                select(SourceImportJob).where(
                    SourceImportJob.id == job_id, SourceImportJob.owner_user_id == user_id
                )
            )
            if job is None:
                raise ConnectionNotFoundError
            _builder(session, user_id, job.workspace_id, edit=False)
            return [
                _record(ImportFileRecord, file)
                for file in session.scalars(
                    select(SourceImportFile)
                    .join(SourceImportJobFile, SourceImportJobFile.file_id == SourceImportFile.id)
                    .where(SourceImportJobFile.job_id == job_id)
                    .order_by(SourceImportFile.uid, SourceImportFile.part)
                    .limit(limit)
                )
            ]

    def cancel_import(self, user_id: UUID, job_id: UUID, version: int) -> ImportJobRecord:
        _version(version)
        with self._transaction(user_id) as session:
            existing = session.scalar(
                select(SourceImportJob).where(
                    SourceImportJob.id == job_id, SourceImportJob.owner_user_id == user_id
                )
            )
            if existing is None:
                raise ConnectionNotFoundError
            connection = self._locked(session, user_id, existing.connection_id)
            job = session.scalar(
                select(SourceImportJob)
                .where(SourceImportJob.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            assert job is not None
            if job.state_version != version or job.state not in _ACTIVE_JOBS:
                raise ConnectionConflictError
            _terminal(
                session, connection, job, "CANCELLED", "SOURCE_IMPORT_CANCELLED", _now(session)
            )
            session.flush()
            return _record(ImportJobRecord, job)

    def list_poll_occurrences(
        self, user_id: UUID, connection_id: UUID, limit: int = 50
    ) -> builtins.list[PollOccurrenceRecord]:
        _page_limit(limit)
        with self._transaction(user_id) as session:
            self._owned(session, user_id, connection_id)
            return [
                _record(PollOccurrenceRecord, row)
                for row in session.scalars(
                    select(SourcePollOccurrence)
                    .where(
                        SourcePollOccurrence.connection_id == connection_id,
                        SourcePollOccurrence.owner_user_id == user_id,
                    )
                    .order_by(
                        SourcePollOccurrence.scheduled_for.desc(), SourcePollOccurrence.id.desc()
                    )
                    .limit(limit)
                )
            ]


def _verify_connection_worker(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user='conceptflowai_connection_worker' "
                "AND session_user=current_user AND NOT r.rolsuper AND NOT r.rolbypassrls "
                "AND NOT r.rolcreatedb AND NOT r.rolcreaterole "
                "AND NOT EXISTS(SELECT 1 FROM pg_roles p WHERE (p.rolsuper OR p.rolbypassrls OR "
                "p.oid IN (SELECT relowner FROM pg_class WHERE relnamespace='public'::regnamespace "
                "AND relkind IN ('r','p'))) AND pg_has_role(current_user,p.oid,'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname=current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError("Inbound imports require their restricted worker database role")


def _job_context(session: Session, job_id: UUID, token: UUID) -> None:
    session.execute(
        text(
            "SELECT set_config('connection.job_id',:job,true), "
            "set_config('connection.lease_token',:token,true)"
        ),
        {"job": str(job_id), "token": str(token)},
    )


def _cursor(value: dict[str, object] | None) -> SourceCursor | None:
    if value is None:
        return None
    try:
        return SourceCursor(**value)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        raise ConnectionInputError("SOURCE_CURSOR_INVALID") from None


def _connection_active(session: Session, connection_id: UUID) -> bool:
    return (
        session.scalar(
            text("SELECT connection_authorized(:connection)"), {"connection": connection_id}
        )
        is True
    )


def _job_authorized(session: Session, job: SourceImportJob, token: UUID, now: datetime) -> bool:
    return (
        job.state in {"RUNNING", "FINALIZING"}
        and job.lease_token == token
        and job.lease_expires_at is not None
        and job.lease_expires_at > now
        and job.expires_at > now
        and session.scalar(
            text("SELECT connection_job_authorized(:job,:token)"), {"job": job.id, "token": token}
        )
        is True
    )


def _request_window(
    session: Session, connection: SourceConnection, day: date, *, create: bool = False
) -> ConnectionRequestWindow:
    if create:
        session.execute(
            insert(ConnectionRequestWindow)
            .values(
                workspace_id=connection.workspace_id,
                policy_id=connection.policy_id,
                day=day,
                daily_limit=connection.daily_request_limit,
                reserved_requests=0,
                charged_unknown_requests=0,
            )
            .on_conflict_do_nothing()
        )
    window = session.scalar(
        select(ConnectionRequestWindow)
        .where(
            ConnectionRequestWindow.workspace_id == connection.workspace_id,
            ConnectionRequestWindow.policy_id == connection.policy_id,
            ConnectionRequestWindow.day == day,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if window is None:
        raise ConnectionConflictError
    return window


def _terminal(
    session: Session,
    connection: SourceConnection,
    job: SourceImportJob,
    state: str,
    code: str | None,
    now: datetime,
    *,
    pause_polling: bool = True,
) -> None:
    if job.state in _TERMINAL_JOBS:
        return
    # Resolve rows before changing the reservation: an ORM autoflush between
    # RELEASED and the terminal state would expose an invalid intermediate job.
    capacity = _capacity(session, job.workspace_id) if job.capacity_held else None
    window = None
    if job.reservation_state == "RESERVED":
        assert job.request_day is not None
        window = _request_window(session, connection, job.request_day)
    if window is not None:
        window.reserved_requests -= job.request_allowance
        job.reservation_state = "RELEASED"
    if capacity is not None:
        capacity.active_imports -= 1
        job.capacity_held = False
    job.state, job.state_version = state, job.state_version + 1
    job.error_code, job.updated_at, job.finished_at = code, now, now
    job.lease_token, job.lease_expires_at = None, None
    job.inflight_uid = None
    if (
        pause_polling
        and connection.poll_every_minutes is not None
        and connection.state == "ACTIVE"
        and job.connection_version == connection.state_version
        and job.revocation_generation == connection.revocation_generation
        and job.dispatched_at is not None
        and state in {"FAILED", "NEEDS_ATTENTION", "CANCELLED"}
    ):
        connection.state, connection.error_code = "PAUSED", code or "SOURCE_POLL_ATTENTION"
        connection.state_version += 1
        connection.revocation_generation += 1
        connection.next_poll_at, connection.updated_at = None, now


class ConnectionJobs:
    def __init__(self, engine: Engine, limits: ImportLimits = ImportLimits()) -> None:
        self.engine, self.limits = engine, limits

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        _verify_connection_worker(self.engine)
        with transaction(self.engine) as session:
            _bound_transaction(session)
            yield session

    @staticmethod
    def _locked(
        session: Session, job_id: UUID, token: UUID | None = None
    ) -> tuple[SourceConnection, SourceImportJob] | None:
        existing = session.get(SourceImportJob, job_id)
        if existing is None:
            return None
        # Identity revocations always take the exclusive counterpart before a
        # workspace/connection row lock. The same order prevents cross-ledger
        # deadlocks without granting this worker identity mutation rights.
        session.scalar(
            text("SELECT connection_lock_authority(:connection)"),
            {"connection": existing.connection_id},
        )
        workspace_active(session, existing.workspace_id, lock=True)
        _capacity(session, existing.workspace_id)
        connection = session.scalar(
            select(SourceConnection)
            .where(SourceConnection.id == existing.connection_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        job = session.scalar(
            select(SourceImportJob)
            .where(SourceImportJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if connection is None or job is None:
            return None
        if token is not None:
            _job_context(session, job_id, token)
        return connection, job

    def claim(
        self, policy: PolicyPin, worker_id: str, lease_seconds: int = 60
    ) -> ImportClaim | None:
        return self._claim(policy, worker_id, lease_seconds, finalization=False)

    def enqueue_due_poll(self, policy: PolicyPin) -> PollOccurrenceRecord | None:
        """Admit one latest due UTC slot without performing any provider IO."""
        with self._transaction() as session:
            identifier = session.scalar(
                select(SourceConnection.id)
                .where(
                    SourceConnection.state == "ACTIVE",
                    SourceConnection.policy_id == policy.policy_id,
                    func.public.workspace_active(SourceConnection.workspace_id),
                    SourceConnection.poll_every_minutes.is_not(None),
                    SourceConnection.next_poll_at <= func.public.connection_clock(),
                )
                .order_by(SourceConnection.next_poll_at, SourceConnection.id)
                .limit(1)
            )
            if identifier is None:
                return None
            session.scalar(
                text("SELECT connection_lock_authority(:connection)"), {"connection": identifier}
            )
            initial = session.get(SourceConnection, identifier)
            if initial is None:
                return None
            if not workspace_active(session, initial.workspace_id, lock=True):
                return None
            capacity = _capacity(session, initial.workspace_id)
            connection = session.scalar(
                select(SourceConnection)
                .where(SourceConnection.id == identifier)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                connection is None
                or connection.state != "ACTIVE"
                or connection.poll_every_minutes is None
                or connection.next_poll_at is None
            ):
                return None
            now = _now(session)
            slot = _poll_slot(connection.next_poll_at, now, connection.poll_every_minutes)
            if slot is None:
                return None
            scheduled_for, next_poll, skipped = slot
            occurrence_id, job_id = uuid4(), uuid4()
            reason: str | None = None
            authorized = _connection_active(session, connection.id) and _pin_matches(
                connection, policy
            )
            if not authorized:
                reason = "SOURCE_AUTHORIZATION_REVOKED"
            elif session.scalar(
                select(SourceImportJob.id).where(
                    SourceImportJob.connection_id == connection.id,
                    SourceImportJob.state.in_(_ACTIVE_JOBS),
                )
            ):
                reason = "SOURCE_POLL_OVERLAP"
            elif capacity.active_imports >= self.limits.max_active_imports:
                reason = "SOURCE_WORKSPACE_CAPACITY"
            else:
                window = session.scalar(
                    select(ConnectionRequestWindow).where(
                        ConnectionRequestWindow.workspace_id == connection.workspace_id,
                        ConnectionRequestWindow.policy_id == connection.policy_id,
                        ConnectionRequestWindow.day == now.date(),
                    )
                )
                allowance = (
                    1 + connection.max_messages_per_import
                ) * connection.requests_per_operation
                limit = min(
                    connection.daily_request_limit,
                    policy.daily_request_limit,
                    window.daily_limit if window is not None else connection.daily_request_limit,
                )
                used = (
                    window.reserved_requests + window.charged_unknown_requests
                    if window is not None
                    else 0
                )
                if used + allowance > limit:
                    reason = "SOURCE_REQUEST_QUOTA_EXCEEDED"
            occurrence = SourcePollOccurrence(
                id=occurrence_id,
                workspace_id=connection.workspace_id,
                owner_user_id=connection.owner_user_id,
                connection_id=connection.id,
                connection_version=connection.state_version,
                revocation_generation=connection.revocation_generation,
                scope_hash=connection.scope_hash,
                due_from=connection.next_poll_at,
                scheduled_for=scheduled_for,
                state="SKIPPED" if reason else "ADMITTING",
                skipped_count=skipped,
                error_code=reason,
                job_id=None if reason else job_id,
                created_at=now,
            )
            session.add(occurrence)
            session.flush()
            session.execute(
                text("SELECT set_config('connection.poll_id',:poll,true)"),
                {"poll": str(occurrence_id)},
            )
            if reason is None:
                job = _new_import_job(
                    connection,
                    now,
                    "poll:" + str(occurrence_id),
                    canonical_hash({"poll_occurrence_id": str(occurrence_id)}),
                    self.limits,
                    poll_occurrence_id=occurrence_id,
                    job_id=job_id,
                )
                session.add(job)
                capacity.active_imports += 1
                session.flush()
                occurrence.state = "ACCEPTED"
                session.flush()
                connection.next_poll_at = next_poll
            elif not authorized:
                connection.state, connection.error_code = "PAUSED", reason
                connection.state_version += 1
                connection.revocation_generation += 1
                connection.next_poll_at = None
            else:
                connection.next_poll_at = next_poll
            connection.updated_at = now
            session.flush()
            return _record(PollOccurrenceRecord, occurrence)

    def claim_finalization(
        self, policy: PolicyPin, worker_id: str, lease_seconds: int = 60
    ) -> ImportClaim | None:
        return self._claim(policy, worker_id, lease_seconds, finalization=True)

    def _claim(
        self, policy: PolicyPin, worker_id: str, lease_seconds: int, *, finalization: bool
    ) -> ImportClaim | None:
        if (
            type(lease_seconds) is not int
            or not 10 <= lease_seconds <= 60
            or not isinstance(worker_id, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", worker_id)
        ):
            raise ConnectionInputError
        with self._transaction() as session:
            statement = (
                select(SourceImportJob.id)
                .join(SourceConnection, SourceConnection.id == SourceImportJob.connection_id)
                .where(
                    SourceImportJob.state == ("WAITING_SCAN" if finalization else "QUEUED"),
                    SourceConnection.policy_id == policy.policy_id,
                )
                .order_by(SourceImportJob.created_at, SourceImportJob.id)
                .limit(1)
            )
            if finalization:
                statement = statement.where(
                    text("connection_job_scan_ready(source_import_jobs.id)")
                )
            candidates = list(session.scalars(statement))
            for identifier in candidates:
                locked = self._locked(session, identifier)
                if locked is None:
                    continue
                connection, job = locked
                if job.state != ("WAITING_SCAN" if finalization else "QUEUED"):
                    continue
                now = _now(session)
                if job.expires_at <= now:
                    _terminal(session, connection, job, "FAILED", "SOURCE_IMPORT_EXPIRED", now)
                    continue
                if (
                    not _pin_matches(connection, policy)
                    or not _connection_active(session, connection.id)
                    or job.connection_version != connection.state_version
                    or job.revocation_generation != connection.revocation_generation
                    or job.scope_hash != connection.scope_hash
                ):
                    _terminal(
                        session, connection, job, "CANCELLED", "SOURCE_AUTHORIZATION_REVOKED", now
                    )
                    continue
                if not finalization:
                    if job.attempts != 0:
                        _terminal(
                            session, connection, job, "NEEDS_ATTENTION", "SOURCE_ATTEMPT_SPENT", now
                        )
                        continue
                    window = _request_window(session, connection, now.date(), create=True)
                    limit = min(
                        window.daily_limit,
                        connection.daily_request_limit,
                        policy.daily_request_limit,
                    )
                    if (
                        window.reserved_requests
                        + window.charged_unknown_requests
                        + job.request_allowance
                        > limit
                    ):
                        _terminal(
                            session, connection, job, "FAILED", "SOURCE_REQUEST_QUOTA_EXCEEDED", now
                        )
                        continue
                    window.daily_limit = limit
                    window.reserved_requests += job.request_allowance
                    job.request_day, job.reservation_state = now.date(), "RESERVED"
                    job.attempts = 1
                job.state, job.state_version = (
                    ("FINALIZING" if finalization else "RUNNING"),
                    job.state_version + 1,
                )
                job.lease_token, job.lease_epoch = uuid4(), job.lease_epoch + 1
                job.worker_id = worker_id
                job.lease_expires_at = min(
                    job.expires_at, connection.expires_at, now + timedelta(seconds=lease_seconds)
                )
                job.updated_at = now
                _job_context(session, job.id, job.lease_token)
                session.flush()
                return ImportClaim(
                    _record(ImportJobRecord, job),
                    _record(ConnectionRecord, connection),
                    job.lease_token,
                    job.lease_expires_at,
                    finalization,
                )
            return None

    def checkpoint(self, job_id: UUID, token: UUID) -> SourceAuthority | None:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return None
            connection, job = locked
            now = _now(session)
            if job.state != "RUNNING" or not _job_authorized(session, job, token, now):
                return None
            assert job.lease_expires_at is not None
            current_cursor = _cursor(job.cursor_after) or _cursor(job.cursor_before)
            bootstrap = connection.start_mode == "new_only" and job.cursor_before is None
            return SourceAuthority(
                workspace_id=connection.workspace_id,
                actor_user_id=connection.owner_user_id,
                connection_id=connection.id,
                collection_id=connection.collection_id,
                collection_policy_hash=connection.collection_policy_hash,
                job_id=job.id,
                lease_token=token,
                policy_hash=connection.policy_hash,
                source_identity=connection.source_identity,
                connection_version=job.connection_version,
                revocation_generation=job.revocation_generation,
                credential_version=connection.credential_version,
                expires_at=min(job.lease_expires_at, job.expires_at, connection.expires_at),
                active=True,
                role=connection.authorized_role,
                mode="bootstrap" if bootstrap else "import",
                max_messages=(
                    1
                    if job.inflight_uid is not None
                    else connection.max_messages_per_import
                    if job.page_started and job.page_items is None and not bootstrap
                    else 0
                ),
                max_bytes=max(0, connection.max_import_bytes - job.total_bytes),
                page_available=job.page_started and job.page_items is None,
                inflight_uid=job.inflight_uid,
                uidvalidity=current_cursor.uidvalidity if current_cursor is not None else None,
            )

    def heartbeat(self, job_id: UUID, token: UUID, lease_seconds: int = 60) -> bool:
        if type(lease_seconds) is not int or not 10 <= lease_seconds <= 60:
            raise ConnectionInputError
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            connection, job = locked
            now = _now(session)
            if not _job_authorized(session, job, token, now):
                return False
            job.lease_expires_at = min(
                job.expires_at, connection.expires_at, now + timedelta(seconds=lease_seconds)
            )
            return True

    def mark_dispatched(self, job_id: UUID, token: UUID) -> bool:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            connection, job = locked
            now = _now(session)
            if job.state != "RUNNING" or not _job_authorized(session, job, token, now):
                return False
            if job.dispatched_at is not None:
                return True
            if job.reservation_state != "RESERVED" or job.request_day is None:
                return False
            old_window = _request_window(session, connection, job.request_day)
            if job.request_day != now.date():
                window = _request_window(session, connection, now.date(), create=True)
                limit = min(window.daily_limit, connection.daily_request_limit)
                if (
                    window.reserved_requests
                    + window.charged_unknown_requests
                    + job.request_allowance
                    > limit
                ):
                    _terminal(
                        session, connection, job, "FAILED", "SOURCE_REQUEST_QUOTA_EXCEEDED", now
                    )
                    return False
                old_window.reserved_requests -= job.request_allowance
                window.reserved_requests += job.request_allowance
                window.daily_limit = limit
                job.request_day = now.date()
            else:
                window = old_window
            window.reserved_requests -= job.request_allowance
            window.charged_unknown_requests += job.request_allowance
            job.reservation_state, job.dispatched_at, job.updated_at = "CHARGED", now, now
            return True

    def begin_page(self, job_id: UUID, token: UUID) -> bool:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            _, job = locked
            if (
                job.state != "RUNNING"
                or not _job_authorized(session, job, token, _now(session))
                or job.dispatched_at is None
                or job.page_started
            ):
                return False
            job.page_started = True
            return True

    def record_bootstrap_cursor(
        self, job_id: UUID, token: UUID, cursor: SourceCursor
    ) -> ImportJobRecord | None:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return None
            connection, job = locked
            if (
                not _job_authorized(session, job, token, _now(session))
                or job.state != "RUNNING"
                or not job.page_started
                or job.page_items is not None
                or job.cursor_before is not None
                or connection.start_mode != "new_only"
                or cursor.source_identity != connection.source_identity
                or cursor.scan_upper_uid is not None
            ):
                raise ConnectionConflictError
            job.page_items = []
            job.cursor_after = asdict(cursor)
            session.flush()
            return _record(ImportJobRecord, job)

    def record_page(self, job_id: UUID, token: UUID, page: SourcePage) -> ImportJobRecord | None:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return None
            connection, job = locked
            now = _now(session)
            if (
                job.state != "RUNNING"
                or not _job_authorized(session, job, token, now)
                or not job.page_started
                or job.page_items is not None
                or (job.cursor_before is None and connection.start_mode == "new_only")
            ):
                raise ConnectionConflictError
            selected, following = _bounded_page(connection, job, page)
            if page.items and not selected:
                _terminal(session, connection, job, "NEEDS_ATTENTION", "SOURCE_MESSAGE_LIMIT", now)
                session.flush()
                return _record(ImportJobRecord, job)
            job.page_items = [{"uid": item.uid, "size_bytes": item.size_bytes} for item in selected]
            job.cursor_after = asdict(following)
            session.flush()
            return _record(ImportJobRecord, job)

    def begin_message(self, job_id: UUID, token: UUID, uid: int) -> bool:
        if type(uid) is not int or not 1 <= uid <= 4_294_967_295:
            raise ConnectionInputError("SOURCE_RECEIPT_INVALID")
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            connection, job = locked
            if (
                job.state != "RUNNING"
                or not _job_authorized(session, job, token, _now(session))
                or job.page_items is None
                or uid not in [item["uid"] for item in job.page_items]
                or uid in job.started_uids
                or job.inflight_uid is not None
                or len(job.started_uids) >= connection.max_messages_per_import
                or job.total_bytes >= connection.max_import_bytes
            ):
                return False
            # Reads are FIFO and a durable UID reservation may never be spent twice.
            next_uid = next(
                (item["uid"] for item in job.page_items if item["uid"] not in job.started_uids),
                None,
            )
            if uid != next_uid:
                return False
            job.started_uids = [*job.started_uids, uid]
            job.inflight_uid = uid
            return True

    def stage_file(
        self, job_id: UUID, token: UUID, spec: ImportFileSpec
    ) -> ImportFileRecord | None:
        _validate_file(spec)
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return None
            connection, job = locked
            now = _now(session)
            after = _cursor(job.cursor_after)
            if (
                job.state != "RUNNING"
                or not _job_authorized(session, job, token, now)
                or job.inflight_uid != spec.uid
                or spec.source_identity != connection.source_identity
                or after is None
                or after.uidvalidity != spec.uidvalidity
            ):
                raise ConnectionConflictError
            # _locked holds the workspace capacity row across receipt lookup,
            # link and enrollment commits. A row-locking SELECT would also
            # require UPDATE visibility, hiding an earlier immutable receipt
            # that is not yet linked to this replacement job.
            existing = session.scalar(
                select(SourceImportFile).where(
                    SourceImportFile.workspace_id == job.workspace_id,
                    SourceImportFile.owner_user_id == job.owner_user_id,
                    SourceImportFile.collection_id == connection.collection_id,
                    SourceImportFile.source_identity == spec.source_identity,
                    SourceImportFile.uidvalidity == spec.uidvalidity,
                    SourceImportFile.uid == spec.uid,
                    SourceImportFile.part == spec.part,
                )
            )
            receipt_hash = canonical_hash(asdict(spec))
            if existing is not None and existing.receipt_hash != receipt_hash:
                raise ConnectionInputError("SOURCE_RECEIPT_CONFLICT")
            if existing is not None:
                linked = session.get(SourceImportJobFile, (job.id, existing.id))
                if linked is not None:
                    return _record(ImportFileRecord, existing)
            if (
                job.file_count >= 100
                or job.total_bytes + spec.size_bytes > connection.max_import_bytes
            ):
                raise ConnectionInputError("SOURCE_ATTACHMENT_LIMIT")
            count_for_message = (
                session.scalar(
                    select(func.count())
                    .select_from(SourceImportJobFile)
                    .join(SourceImportFile, SourceImportFile.id == SourceImportJobFile.file_id)
                    .where(SourceImportJobFile.job_id == job.id, SourceImportFile.uid == spec.uid)
                )
                or 0
            )
            if count_for_message >= 20:
                raise ConnectionInputError("SOURCE_ATTACHMENT_LIMIT")
            if existing is None:
                file_id, artifact_id = uuid4(), uuid4()
                existing = SourceImportFile(
                    id=file_id,
                    workspace_id=job.workspace_id,
                    owner_user_id=job.owner_user_id,
                    collection_id=connection.collection_id,
                    first_connection_id=connection.id,
                    first_job_id=job.id,
                    source_identity=spec.source_identity,
                    uidvalidity=spec.uidvalidity,
                    uid=spec.uid,
                    part=spec.part,
                    receipt_hash=receipt_hash,
                    artifact_ref_id=artifact_id,
                    artifact_id=artifact_id,
                    file_name=spec.file_name,
                    media_type=spec.media_type,
                    sha256=spec.sha256,
                    size_bytes=spec.size_bytes,
                    object_version_id=None,
                    state="STAGING",
                    input_item_id=None,
                    error_code=None,
                    created_at=now,
                )
                session.add(existing)
                session.flush()
            else:
                file_id, artifact_id = existing.id, existing.artifact_id
                if existing.artifact_ref_id is None and existing.state != "ENROLLED":
                    raise ConnectionInputError("SOURCE_FILE_UNAVAILABLE")
            session.add(
                SourceImportJobFile(
                    job_id=job.id,
                    file_id=file_id,
                    workspace_id=job.workspace_id,
                    owner_user_id=job.owner_user_id,
                )
            )
            job.file_count += 1
            job.total_bytes += spec.size_bytes
            session.flush()
            if existing.first_job_id == job.id and existing.state == "STAGING":
                session.add(
                    Artifact(
                        id=artifact_id,
                        workspace_id=job.workspace_id,
                        owner_user_id=job.owner_user_id,
                        origin="UPLOAD",
                        profile=UPLOAD_PROFILES[spec.media_type],
                        object_key=existing.object_key,
                        file_name=spec.file_name,
                        media_type=spec.media_type,
                        expected_size_bytes=spec.size_bytes,
                        expected_sha256=spec.sha256,
                        state="UPLOADING",
                        upload_expires_at=min(
                            job.expires_at, now + timedelta(seconds=self.limits.upload_ttl_seconds)
                        ),
                        expires_at=now + timedelta(seconds=self.limits.artifact_retention_seconds),
                        idempotency_key="source:" + str(file_id),
                        request_hash=receipt_hash,
                        created_at=now,
                    )
                )
            session.flush()
            return _record(ImportFileRecord, existing)

    def upload_intent(self, job_id: UUID, token: UUID, file_id: UUID) -> SourceUploadIntent | None:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return None
            connection, job = locked
            now = _now(session)
            if job.state != "RUNNING" or not _job_authorized(session, job, token, now):
                return None
            file = _file_for_job(session, job.id, file_id)
            if file is None or file.state != "STAGING" or job.inflight_uid != file.uid:
                return None
            artifact = _artifact_metadata(session, job.id, token, file.id)
            if (
                artifact is None
                or artifact.state != "UPLOADING"
                or artifact.origin != "UPLOAD"
                or artifact.media_type != file.media_type
                or artifact.profile != UPLOAD_PROFILES.get(file.media_type)
                or artifact.workspace_id != file.workspace_id
                or artifact.owner_user_id != file.owner_user_id
                or artifact.object_version_id is not None
                or artifact.upload_expires_at <= now
                or artifact.expires_at <= now
                or artifact.object_key != file.object_key
                or artifact.expected_sha256 != file.sha256
                or artifact.expected_size_bytes != file.size_bytes
            ):
                return None
            assert job.lease_expires_at is not None
            return SourceUploadIntent(
                _record(ImportFileRecord, file),
                job.id,
                token,
                min(
                    artifact.upload_expires_at,
                    artifact.expires_at,
                    job.lease_expires_at,
                    job.expires_at,
                    connection.expires_at,
                ),
            )

    def bind_uploaded(self, job_id: UUID, token: UUID, file_id: UUID, version_id: str) -> bool:
        if (
            not isinstance(version_id, str)
            or not 1 <= len(version_id) <= 1024
            or version_id == "null"
            or any(ord(c) < 32 or ord(c) == 127 for c in version_id)
        ):
            raise ConnectionInputError("SOURCE_VERSION_INVALID")
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            _, job = locked
            now = _now(session)
            if job.state != "RUNNING" or not _job_authorized(session, job, token, now):
                return False
            file = _file_for_job(session, job.id, file_id)
            if file is None:
                return False
            if file.object_version_id is not None:
                return file.object_version_id == version_id
            if file.state != "STAGING" or file.artifact_ref_id is None:
                return False
            metadata = _artifact_metadata(session, job.id, token, file.id)
            if (
                metadata is None
                or metadata.state != "UPLOADING"
                or metadata.upload_expires_at <= now
            ):
                return False
            # A column-limited UPDATE, not an ORM load/SELECT of the artifact table.
            updated = session.scalar(
                text(
                    "UPDATE artifacts SET object_version_id=:version,state='SCAN_PENDING' "
                    "WHERE id=:artifact AND state='UPLOADING' AND object_version_id IS NULL "
                    "RETURNING id"
                ),
                {"version": version_id, "artifact": file.artifact_id},
            )
            if updated != file.artifact_id:
                return False
            file.object_version_id, file.state = version_id, "SCAN_PENDING"
            session.flush()
            return True

    def complete_message(self, job_id: UUID, token: UUID, uid: int, parts: tuple[str, ...]) -> bool:
        if (
            type(uid) is not int
            or not 1 <= uid <= 4_294_967_295
            or not isinstance(parts, tuple)
            or len(parts) > 20
            or any(not isinstance(part, str) for part in parts)
            or len(set(parts)) != len(parts)
        ):
            raise ConnectionInputError("SOURCE_RECEIPT_INVALID")
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            _, job = locked
            if (
                job.state != "RUNNING"
                or not _job_authorized(session, job, token, _now(session))
                or job.inflight_uid != uid
                or uid in job.completed_uids
            ):
                return False
            files = list(
                session.scalars(
                    select(SourceImportFile)
                    .join(SourceImportJobFile, SourceImportJobFile.file_id == SourceImportFile.id)
                    .where(SourceImportJobFile.job_id == job.id, SourceImportFile.uid == uid)
                )
            )
            if {file.part for file in files} != set(parts) or any(
                file.state == "STAGING" for file in files
            ):
                raise ConnectionConflictError
            job.completed_uids = [*job.completed_uids, uid]
            job.inflight_uid = None
            return True

    def wait_for_scan(self, job_id: UUID, token: UUID) -> bool:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            _, job = locked
            if (
                job.state != "RUNNING"
                or not _job_authorized(session, job, token, _now(session))
                or job.page_items is None
                or job.cursor_after is None
                or job.inflight_uid is not None
                or job.completed_uids != [item["uid"] for item in job.page_items]
            ):
                return False
            job.state, job.state_version = "WAITING_SCAN", job.state_version + 1
            job.lease_token, job.lease_expires_at = None, None
            job.updated_at = _now(session)
            return True

    def finalize(self, job_id: UUID, token: UUID) -> ImportJobRecord | None:
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return None
            connection, job = locked
            now = _now(session)
            if job.state != "FINALIZING" or not _job_authorized(session, job, token, now):
                return None
            files = list(
                session.scalars(
                    select(SourceImportFile)
                    .join(SourceImportJobFile, SourceImportJobFile.file_id == SourceImportFile.id)
                    .where(SourceImportJobFile.job_id == job.id)
                    .order_by(SourceImportFile.uid, SourceImportFile.part)
                    .with_for_update(of=SourceImportFile)
                )
            )
            if (
                job.page_items is None
                or job.cursor_after is None
                or job.completed_uids != [item["uid"] for item in job.page_items]
                or len(files) != job.file_count
            ):
                raise ConnectionConflictError
            metadata = {
                file.id: _artifact_metadata(session, job.id, token, file.id)
                for file in files
                if file.state not in {"ENROLLED", "REJECTED"}
            }
            if any(
                artifact is not None and artifact.state in {"UPLOADING", "SCAN_PENDING", "SCANNING"}
                for artifact in metadata.values()
            ):
                job.state, job.state_version = "WAITING_SCAN", job.state_version + 1
                job.lease_token, job.lease_expires_at = None, None
                job.updated_at = now
                session.flush()
                return _record(ImportJobRecord, job)
            collection = _collection_metadata(session, job.id, token)
            if collection is None:
                _terminal(
                    session, connection, job, "CANCELLED", "SOURCE_AUTHORIZATION_REVOKED", now
                )
                session.flush()
                return _record(ImportJobRecord, job)
            for file in files:
                if file.state in {"ENROLLED", "REJECTED"}:
                    continue
                artifact = metadata.get(file.id)
                if artifact is None or artifact.state in {"REJECTED", "EXPIRED"}:
                    file.state = "REJECTED"
                    file.error_code = (
                        artifact.error_code
                        if artifact is not None
                        and artifact.state == "REJECTED"
                        and isinstance(artifact.error_code, str)
                        and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", artifact.error_code)
                        else "SOURCE_FILE_UNAVAILABLE"
                    )
                    continue
                try:
                    columns, rows = _artifact_policy(artifact, collection, now)
                except SchedulingInputError as error:
                    file.state, file.error_code = "REJECTED", error.code
                    continue
                assert artifact is not None
                count = session.scalar(
                    text("SELECT connection_import_item_count(:job,:token)"),
                    {"job": job.id, "token": token},
                )
                if type(count) is not int or count >= self.limits.max_items_per_collection:
                    _terminal(
                        session,
                        connection,
                        job,
                        "NEEDS_ATTENTION",
                        "SOURCE_COLLECTION_CAPACITY",
                        now,
                    )
                    session.flush()
                    return _record(ImportJobRecord, job)
                item_id = uuid4()
                item = InputItem(
                    id=item_id,
                    workspace_id=job.workspace_id,
                    owner_user_id=job.owner_user_id,
                    collection_id=connection.collection_id,
                    artifact_ref_id=artifact.id,
                    artifact_id=artifact.id,
                    artifact_version_id=artifact.object_version_id,
                    artifact_sha256=artifact.verified_sha256,
                    artifact_size_bytes=artifact.verified_size_bytes,
                    media_type=artifact.media_type,
                    columns=columns,
                    row_count=rows,
                    state="AVAILABLE",
                    state_version=1,
                    reserved_run_id=None,
                    error_code=None,
                    consumed_at=None,
                    idempotency_key="source:" + str(file.id),
                    request_hash=file.receipt_hash,
                    finalized_at=now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(item)
                session.flush()
                file.state, file.input_item_id, file.error_code = "ENROLLED", item_id, None
                session.flush()
            session.flush()
            after = copy.deepcopy(job.cursor_after)
            _terminal(session, connection, job, "SUCCEEDED", None, now)
            session.flush()
            connection.cursor, connection.updated_at = after, now
            session.flush()
            return _record(ImportJobRecord, job)

    def fail(self, job_id: UUID, token: UUID, code: str, *, needs_auth: bool = False) -> bool:
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code):
            raise ConnectionInputError
        with self._transaction() as session:
            locked = self._locked(session, job_id, token)
            if locked is None:
                return False
            connection, job = locked
            if job.lease_token != token or job.state not in {"RUNNING", "FINALIZING"}:
                return False
            now = _now(session)
            _terminal(
                session,
                connection,
                job,
                "NEEDS_ATTENTION" if job.dispatched_at else "FAILED",
                code,
                now,
                pause_polling=not needs_auth,
            )
            session.flush()
            if (
                needs_auth
                and connection.state == "ACTIVE"
                and job.connection_version == connection.state_version
                and job.revocation_generation == connection.revocation_generation
            ):
                connection.state, connection.error_code = "NEEDS_AUTH", code
                connection.state_version += 1
                connection.revocation_generation += 1
                connection.updated_at = now
                connection.next_poll_at = None
            return True

    def reap(self, limit: int = 100) -> int:
        _page_limit(limit)
        count = 0
        with self._transaction() as session:
            candidates = list(
                session.scalars(
                    select(SourceImportJob.id)
                    .join(SourceConnection, SourceConnection.id == SourceImportJob.connection_id)
                    .where(
                        SourceImportJob.state.in_(_ACTIVE_JOBS),
                        or_(
                            SourceImportJob.expires_at <= func.public.connection_clock(),
                            and_(
                                SourceImportJob.state.in_({"RUNNING", "FINALIZING"}),
                                or_(
                                    SourceImportJob.lease_expires_at.is_(None),
                                    SourceImportJob.lease_expires_at
                                    <= func.public.connection_clock(),
                                ),
                            ),
                            ~func.public.connection_authorized(SourceConnection.id),
                            SourceConnection.state_version != SourceImportJob.connection_version,
                            SourceConnection.revocation_generation
                            != SourceImportJob.revocation_generation,
                            SourceConnection.scope_hash != SourceImportJob.scope_hash,
                        ),
                    )
                    .order_by(SourceImportJob.updated_at, SourceImportJob.id)
                    .limit(limit)
                )
            )
        for identifier in candidates:
            with self._transaction() as session:
                locked = self._locked(session, identifier)
                if locked is None:
                    continue
                connection, job = locked
                now = _now(session)
                expired_lease = job.state in {"RUNNING", "FINALIZING"} and (
                    job.lease_expires_at is None or job.lease_expires_at <= now
                )
                expired = job.expires_at <= now
                revoked = (
                    not _connection_active(session, connection.id)
                    or connection.state_version != job.connection_version
                    or connection.revocation_generation != job.revocation_generation
                    or connection.scope_hash != job.scope_hash
                )
                if job.state not in _ACTIVE_JOBS or not (expired_lease or expired or revoked):
                    continue
                code = (
                    "SOURCE_AUTHORIZATION_REVOKED"
                    if revoked
                    else "SOURCE_IMPORT_EXPIRED"
                    if expired
                    else "SOURCE_LEASE_EXPIRED"
                )
                _terminal(
                    session,
                    connection,
                    job,
                    "NEEDS_ATTENTION" if job.dispatched_at else "FAILED",
                    code,
                    now,
                )
                count += 1
        return count


def _bounded_page(
    connection: SourceConnection, job: SourceImportJob, page: SourcePage
) -> tuple[tuple[SourceItem, ...], SourceCursor]:
    before = _cursor(job.cursor_before)
    lower = before.next_uid if before is not None else 1
    if (
        not isinstance(page, SourcePage)
        or not isinstance(page.next_cursor, SourceCursor)
        or not isinstance(page.items, tuple)
        or any(not isinstance(item, SourceItem) for item in page.items)
        or page.next_cursor.source_identity != connection.source_identity
        or type(page.scan_upper_uid) is not int
        or not 0 <= page.scan_upper_uid <= 4_294_967_295
        or len(page.items) > connection.max_messages_per_import
        or [item.uid for item in page.items] != sorted({item.uid for item in page.items})
        or (before is not None and page.next_cursor.uidvalidity != before.uidvalidity)
        or (
            before is not None
            and before.scan_upper_uid is not None
            and page.scan_upper_uid != before.scan_upper_uid
        )
        or page.next_cursor.next_uid < lower
        or page.next_cursor.next_uid > max(lower, page.scan_upper_uid + 1)
        or any(
            item.source_identity != connection.source_identity
            or item.uidvalidity != page.next_cursor.uidvalidity
            or not lower <= item.uid <= page.scan_upper_uid
            or item.uid >= page.next_cursor.next_uid
            for item in page.items
        )
    ):
        raise ConnectionInputError("SOURCE_RECEIPT_INVALID")
    selected = []
    size = 0
    for item in page.items:
        if size + item.size_bytes > connection.max_import_bytes:
            break
        selected.append(item)
        size += item.size_bytes
    if len(selected) == len(page.items):
        return tuple(selected), page.next_cursor
    following = selected[-1].uid + 1 if selected else lower
    return tuple(selected), SourceCursor(
        connection.source_identity,
        page.next_cursor.uidvalidity,
        following,
        page.scan_upper_uid if following <= page.scan_upper_uid else None,
    )


def _validate_file(spec: ImportFileSpec) -> None:
    if not isinstance(spec, ImportFileSpec) or not isinstance(spec.media_type, str):
        raise ConnectionInputError("SOURCE_RECEIPT_INVALID")
    suffix = {CSV_MEDIA_TYPE: ".csv", XLSX_MEDIA_TYPE: ".xlsx"}.get(spec.media_type)
    if (
        not isinstance(spec.source_identity, str)
        or not _HASH.fullmatch(spec.source_identity)
        or any(
            type(value) is not int or not 1 <= value <= 4_294_967_295
            for value in (spec.uidvalidity, spec.uid)
        )
        or not isinstance(spec.part, str)
        or len(spec.part) > 32
        or not re.fullmatch(r"(?:100|[1-9][0-9]?)(?:\.(?:100|[1-9][0-9]?)){0,7}", spec.part)
        or not isinstance(spec.file_name, str)
        or not 1 <= len(spec.file_name) <= 200
        or any(ord(c) < 32 or ord(c) == 127 for c in spec.file_name)
        or any(c in spec.file_name for c in ("/", "\\", ":"))
        or suffix is None
        or not spec.file_name.lower().endswith(suffix)
        or not isinstance(spec.sha256, str)
        or not _HASH.fullmatch(spec.sha256)
        or type(spec.size_bytes) is not int
        or not 1 <= spec.size_bytes <= 26_214_400
    ):
        raise ConnectionInputError("SOURCE_RECEIPT_INVALID")


def _file_for_job(session: Session, job_id: UUID, file_id: UUID) -> SourceImportFile | None:
    return session.scalar(
        select(SourceImportFile)
        .join(SourceImportJobFile, SourceImportJobFile.file_id == SourceImportFile.id)
        .where(SourceImportJobFile.job_id == job_id, SourceImportFile.id == file_id)
        .with_for_update(of=SourceImportFile)
    )


def _artifact_metadata(session: Session, job: UUID, token: UUID, file: UUID) -> Artifact | None:
    value = session.scalar(
        text("SELECT connection_import_artifact(:job,:token,:file)"),
        {"job": job, "token": token, "file": file},
    )
    if not isinstance(value, dict):
        return None
    for key in ("upload_expires_at", "expires_at", "created_at"):
        value[key] = datetime.fromisoformat(value[key])
    for key in ("id", "workspace_id", "owner_user_id"):
        value[key] = UUID(value[key])
    return Artifact(**value)


def _collection_metadata(session: Session, job: UUID, token: UUID) -> InputCollection | None:
    value = session.scalar(
        text("SELECT connection_import_collection(:job,:token)"), {"job": job, "token": token}
    )
    return InputCollection(**value) if isinstance(value, dict) else None
