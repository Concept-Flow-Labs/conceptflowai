"""Tenant-authorized upload intents and fenced artifact validation jobs."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, and_, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from conceptflowai.artifacts.formats import UPLOAD_PROFILES
from conceptflowai.artifacts.models import Artifact
from conceptflowai.db import RuntimeRoleError, transaction, verify_runtime_role
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.runtime.models import ArtifactReference
from conceptflowai.tenancy.models import Membership, User, Workspace


class ArtifactNotFoundError(Exception):
    pass


class ArtifactExpiredError(Exception):
    pass


class ArtifactStateError(Exception):
    pass


class ArtifactIdempotencyConflict(Exception):
    pass


class ArtifactPermissionError(Exception):
    pass


@dataclass(frozen=True)
class ArtifactRecord:
    id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    object_key: str = field(repr=False)
    file_name: str = field(repr=False)
    media_type: str
    expected_size_bytes: int
    expected_sha256: str = field(repr=False)
    state: str
    object_version_id: str | None = field(repr=False)
    verified_sha256: str | None = field(repr=False)
    verified_size_bytes: int | None
    preview: dict[str, Any] | None = field(repr=False)
    scan_policy: str | None
    error_code: str | None
    upload_expires_at: datetime
    expires_at: datetime
    created_at: datetime
    idempotency_key: str = field(repr=False)
    request_hash: str = field(repr=False)
    lease_token: UUID | None = field(repr=False)
    lease_expires_at: datetime | None
    attempts: int
    origin: str = "UPLOAD"
    profile: str = "csv-upload-v1"
    generated_run_id: UUID | None = None
    generated_step_id: UUID | None = None
    generated_attempt_id: UUID | None = None
    generated_output_name: str | None = None


def _record(artifact: Artifact) -> ArtifactRecord:
    return ArtifactRecord(
        id=artifact.id,
        workspace_id=artifact.workspace_id,
        owner_user_id=artifact.owner_user_id,
        object_key=artifact.object_key,
        file_name=artifact.file_name,
        media_type=artifact.media_type,
        expected_size_bytes=artifact.expected_size_bytes,
        expected_sha256=artifact.expected_sha256,
        state=artifact.state,
        object_version_id=artifact.object_version_id,
        verified_sha256=artifact.verified_sha256,
        verified_size_bytes=artifact.verified_size_bytes,
        preview=artifact.preview,
        scan_policy=artifact.scan_policy,
        error_code=artifact.error_code,
        upload_expires_at=artifact.upload_expires_at,
        expires_at=artifact.expires_at,
        created_at=artifact.created_at,
        idempotency_key=artifact.idempotency_key,
        request_hash=artifact.request_hash,
        lease_token=artifact.lease_token,
        lease_expires_at=artifact.lease_expires_at,
        attempts=artifact.attempts,
        origin=artifact.origin,
        profile=artifact.profile,
        generated_run_id=artifact.generated_run_id,
        generated_step_id=artifact.generated_step_id,
        generated_attempt_id=artifact.generated_attempt_id,
        generated_output_name=artifact.generated_output_name,
    )


class ArtifactRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(
        self,
        user_id: UUID,
        workspace_id: UUID | None = None,
    ) -> Iterator[Session]:
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id=user_id, workspace_id=workspace_id) as session:
            yield session

    @staticmethod
    def _owned(session: Session, user_id: UUID, artifact_id: UUID) -> Artifact | None:
        # Keep the application boundary even when a future administrator connects
        # incorrectly; PostgreSQL RLS independently enforces the same membership.
        return session.scalar(
            select(Artifact)
            .join(
                Membership,
                and_(
                    Membership.workspace_id == Artifact.workspace_id,
                    Membership.user_id == Artifact.owner_user_id,
                ),
            )
            .join(User, User.id == Membership.user_id)
            .where(
                Artifact.id == artifact_id,
                Artifact.owner_user_id == user_id,
                Membership.user_id == user_id,
                User.active.is_(True),
            )
        )

    def reserve(
        self,
        user_id: UUID,
        workspace_id: UUID,
        file_name: str,
        media_type: str,
        size_bytes: int,
        sha256: str,
        idempotency_key: str,
        request_hash: str,
        upload_ttl_seconds: int,
        retention_seconds: int,
    ) -> ArtifactRecord:
        if not 0 < upload_ttl_seconds <= retention_seconds:
            raise ValueError("Upload expiry must fall within artifact retention")
        now = datetime.now(UTC)
        with self._transaction(user_id, workspace_id) as session:
            if not workspace_active(session, workspace_id, lock=True):
                raise ArtifactNotFoundError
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
                raise ArtifactNotFoundError
            if role not in {"owner", "admin", "builder"}:
                raise ArtifactPermissionError
            artifact_id = uuid4()
            session.execute(
                insert(Artifact)
                .values(
                    id=artifact_id,
                    workspace_id=workspace_id,
                    owner_user_id=user_id,
                    object_key=f"artifacts/{workspace_id}/{artifact_id}",
                    file_name=file_name,
                    origin="UPLOAD",
                    profile=UPLOAD_PROFILES.get(media_type),
                    media_type=media_type,
                    expected_size_bytes=size_bytes,
                    expected_sha256=sha256,
                    state="UPLOADING",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    upload_expires_at=now + timedelta(seconds=upload_ttl_seconds),
                    expires_at=now + timedelta(seconds=retention_seconds),
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        Artifact.workspace_id,
                        Artifact.owner_user_id,
                        Artifact.idempotency_key,
                    ]
                )
            )
            artifact = session.scalar(
                select(Artifact).where(
                    Artifact.workspace_id == workspace_id,
                    Artifact.owner_user_id == user_id,
                    Artifact.idempotency_key == idempotency_key,
                )
            )
            assert artifact is not None
            if artifact.request_hash != request_hash:
                raise ArtifactIdempotencyConflict
            if (
                artifact.expires_at <= now
                or artifact.state == "EXPIRED"
                or (artifact.state == "UPLOADING" and artifact.upload_expires_at <= now)
            ):
                raise ArtifactExpiredError
            return _record(artifact)

    def get(self, user_id: UUID, artifact_id: UUID) -> ArtifactRecord | None:
        with self._transaction(user_id) as session:
            artifact = self._owned(session, user_id, artifact_id)
            return _record(artifact) if artifact is not None else None

    def authorized_local[ResultT](
        self,
        user_id: UUID,
        artifact_id: UUID,
        operation: Callable[[ArtifactRecord], ResultT],
    ) -> ResultT:
        """Authorize local capability signing atomically against workspace fencing."""
        with self._transaction(user_id) as session:
            artifact = self._owned(session, user_id, artifact_id)
            if artifact is None or not workspace_active(session, artifact.workspace_id, lock=True):
                raise ArtifactNotFoundError
            return operation(_record(artifact))

    def finalize(self, user_id: UUID, artifact_id: UUID, version_id: str) -> ArtifactRecord:
        if not version_id or len(version_id) > 1024 or version_id == "null":
            raise ValueError("A versioned object snapshot is required")
        with self._transaction(user_id) as session:
            artifact = self._owned(session, user_id, artifact_id)
            if artifact is None:
                raise ArtifactNotFoundError
            if artifact.expires_at <= datetime.now(UTC) or artifact.state == "EXPIRED":
                raise ArtifactExpiredError
            if artifact.state in {"SCAN_PENDING", "SCANNING", "READY"}:
                return _record(artifact)
            if artifact.state != "UPLOADING":
                raise ArtifactStateError
            role = session.scalar(
                select(Membership.role).where(
                    Membership.workspace_id == artifact.workspace_id,
                    Membership.user_id == user_id,
                )
            )
            if role is None:
                raise ArtifactNotFoundError
            if role not in {"owner", "admin", "builder"}:
                raise ArtifactPermissionError
            changed_id = session.scalar(
                update(Artifact)
                .where(
                    Artifact.id == artifact_id,
                    Artifact.state == "UPLOADING",
                    Artifact.upload_expires_at > func.clock_timestamp(),
                    Artifact.expires_at > func.clock_timestamp(),
                )
                .values(state="SCAN_PENDING", object_version_id=version_id)
                .returning(Artifact.id)
                .execution_options(synchronize_session=False)
            )
            session.expire_all()
            if changed_id is None:
                artifact = self._owned(session, user_id, artifact_id)
                if artifact is None:
                    raise ArtifactNotFoundError
                if artifact.state in {"SCAN_PENDING", "SCANNING", "READY"}:
                    return _record(artifact)
                raise ArtifactExpiredError
            finalized = self._owned(session, user_id, artifact_id)
            assert finalized is not None
            return _record(finalized)


def verify_artifact_worker_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text(
                "SELECT current_user = 'conceptflowai_artifact_worker' "
                "AND session_user = current_user AND NOT r.rolsuper AND NOT r.rolbypassrls "
                "AND NOT r.rolcreatedb AND NOT r.rolcreaterole AND NOT EXISTS ("
                "SELECT 1 FROM pg_roles privileged "
                "WHERE (privileged.rolsuper OR privileged.rolbypassrls "
                "OR privileged.oid IN (SELECT relowner FROM pg_class "
                "WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p'))) "
                "AND pg_has_role(current_user, privileged.oid, 'MEMBER')) "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        )
    if not allowed:
        raise RuntimeRoleError("Artifact maintenance requires its restricted worker database role")


class ArtifactJobs:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def _transaction(self) -> Iterator[Session]:
        verify_artifact_worker_role(self.engine)
        with transaction(self.engine) as session:
            yield session

    def claim(self, lease_seconds: int = 120, max_attempts: int = 3) -> ArtifactRecord | None:
        if lease_seconds <= 0 or max_attempts <= 0:
            raise ValueError("Worker lease and attempt limit must be positive")
        with self._transaction() as session:
            for _ in range(100):
                now = datetime.now(UTC)
                artifact = session.scalar(
                    select(Artifact)
                    .where(
                        Artifact.expires_at > func.clock_timestamp(),
                        select(Workspace.id)
                        .where(
                            Workspace.id == Artifact.workspace_id,
                            Workspace.lifecycle_state == "ACTIVE",
                        )
                        .exists(),
                        or_(
                            Artifact.state == "SCAN_PENDING",
                            and_(
                                Artifact.state == "SCANNING",
                                Artifact.lease_expires_at <= func.clock_timestamp(),
                            ),
                        ),
                    )
                    .order_by(Artifact.created_at, Artifact.id)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if artifact is None:
                    return None
                if not workspace_active(session, artifact.workspace_id, lock=True):
                    continue
                if artifact.attempts >= max_attempts:
                    artifact.state = "REJECTED"
                    artifact.error_code = "WORKER_ATTEMPTS_EXCEEDED"
                    artifact.lease_token = None
                    artifact.lease_expires_at = None
                    session.flush()
                    continue
                artifact.state = "SCANNING"
                artifact.attempts += 1
                artifact.lease_token = uuid4()
                artifact.lease_expires_at = now + timedelta(seconds=lease_seconds)
                artifact.error_code = None
                session.flush()
                return _record(artifact)
            return None

    @staticmethod
    def _fence(artifact_id: UUID, lease_token: UUID) -> tuple[Any, ...]:
        return (
            Artifact.id == artifact_id,
            Artifact.state == "SCANNING",
            Artifact.lease_token == lease_token,
            Artifact.lease_expires_at > func.clock_timestamp(),
            Artifact.expires_at > func.clock_timestamp(),
        )

    def finish(
        self,
        artifact_id: UUID,
        lease_token: UUID,
        *,
        preview: dict[str, Any],
        sha256: str,
        size_bytes: int,
        scan_policy: str,
    ) -> bool:
        with self._transaction() as session:
            workspace_id = session.scalar(
                select(Artifact.workspace_id).where(Artifact.id == artifact_id)
            )
            if workspace_id is None or not workspace_active(session, workspace_id, lock=True):
                return False
            result = session.execute(
                update(Artifact)
                .where(*self._fence(artifact_id, lease_token))
                .values(
                    state="READY",
                    verified_sha256=sha256,
                    verified_size_bytes=size_bytes,
                    preview=preview,
                    scan_policy=scan_policy,
                    error_code=None,
                    lease_token=None,
                    lease_expires_at=None,
                )
                .returning(Artifact.id)
            )
            return result.scalar_one_or_none() is not None

    def reject(self, artifact_id: UUID, lease_token: UUID, error_code: str) -> bool:
        return self._release(artifact_id, lease_token, "REJECTED", error_code)

    def retry(self, artifact_id: UUID, lease_token: UUID, error_code: str) -> bool:
        return self._release(artifact_id, lease_token, "SCAN_PENDING", error_code)

    def _release(
        self,
        artifact_id: UUID,
        lease_token: UUID,
        state: str,
        error_code: str,
    ) -> bool:
        if not error_code or len(error_code) > 64:
            raise ValueError("Use a bounded safe artifact error code")
        with self._transaction() as session:
            workspace_id = session.scalar(
                select(Artifact.workspace_id).where(Artifact.id == artifact_id)
            )
            if workspace_id is None or not workspace_active(session, workspace_id, lock=True):
                return False
            result = session.execute(
                update(Artifact)
                .where(*self._fence(artifact_id, lease_token))
                .values(state=state, error_code=error_code, lease_token=None, lease_expires_at=None)
                .returning(Artifact.id)
            )
            return result.scalar_one_or_none() is not None

    def expire_due(self, limit: int = 100) -> int:
        if limit <= 0:
            raise ValueError("Expiry batch limit must be positive")
        with self._transaction() as session:
            rows = session.scalars(
                select(Artifact)
                .where(
                    Artifact.state != "EXPIRED",
                    ~exists(
                        select(ArtifactReference.id).where(
                            ArtifactReference.workspace_id == Artifact.workspace_id,
                            ArtifactReference.artifact_id == Artifact.id,
                            ArtifactReference.required_until > func.clock_timestamp(),
                        )
                    ),
                    or_(
                        Artifact.expires_at <= func.clock_timestamp(),
                        and_(
                            Artifact.state.in_({"UPLOADING", "STAGING"}),
                            Artifact.upload_expires_at <= func.clock_timestamp(),
                        ),
                    ),
                )
                .order_by(Artifact.expires_at, Artifact.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            )
            count = 0
            for artifact in rows:
                if not workspace_active(session, artifact.workspace_id, lock=True):
                    continue
                # Re-read after acquiring the artifact lock. A pin inserted while
                # this SELECT waited must prevent expiry in the current snapshot.
                if (
                    session.scalar(
                        select(ArtifactReference.id)
                        .where(
                            ArtifactReference.artifact_id == artifact.id,
                            ArtifactReference.required_until > func.clock_timestamp(),
                        )
                        .limit(1)
                    )
                    is not None
                ):
                    continue
                artifact.state = "EXPIRED"
                artifact.lease_token = None
                artifact.lease_expires_at = None
                artifact.preview = None
                count += 1
            return count

    def workspace_fenced(self, object_key: str) -> bool:
        """Independent metadata guard: hidden content is never a false orphan."""
        try:
            prefix, scope, _ = object_key.split("/", 2)
            workspace_id = UUID(scope)
        except (ValueError, AttributeError):
            return False
        if prefix != "artifacts":
            return False
        with self._transaction() as session:
            return (
                session.scalar(
                    select(Workspace.lifecycle_state).where(Workspace.id == workspace_id)
                )
                == "DELETING"
            )

    def claim_active(self, artifact_id: UUID, lease_token: UUID) -> bool:
        with self._transaction() as session:
            workspace_id = session.scalar(
                select(Artifact.workspace_id).where(*self._fence(artifact_id, lease_token))
            )
            return workspace_id is not None and workspace_active(session, workspace_id, lock=True)

    def find_by_key(self, object_key: str) -> ArtifactRecord | None:
        with self._transaction() as session:
            artifact = session.scalar(select(Artifact).where(Artifact.object_key == object_key))
            return _record(artifact) if artifact is not None else None

    def retained_until(self, artifact_id: UUID) -> datetime | None:
        with self._transaction() as session:
            return session.scalar(
                select(func.max(ArtifactReference.required_until)).where(
                    ArtifactReference.artifact_id == artifact_id,
                    ArtifactReference.required_until > func.clock_timestamp(),
                )
            )

    def list_all(self, limit: int = 1000) -> list[ArtifactRecord]:
        if limit <= 0:
            raise ValueError("Artifact listing limit must be positive")
        with self._transaction() as session:
            return [
                _record(artifact)
                for artifact in session.scalars(
                    select(Artifact).order_by(Artifact.created_at, Artifact.id).limit(limit)
                )
            ]
