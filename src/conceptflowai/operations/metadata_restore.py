"""Synthetic PostgreSQL plus offline native-Silo recovery proof, never promotion.

The default CLI only prints the plan. --execute creates fresh labelled Docker
fixtures with no host ports or project volumes. A current approved source copy
overrides the local API image's older application code via explicit PYTHONPATH.
All recovered dispatchers remain stopped. Latest external erasure/revocation
replay and operator reconciliation remain independent promotion gates.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tarfile
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FunctionType
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from conceptflowai.operations import restore_drill as native
from conceptflowai.operations.backup import BackupManifest
from conceptflowai.operations.erasure_journal import (
    ErasureEvent,
    ErasureJournalError,
    FileErasureJournal,
    JournalWatermark,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from sqlalchemy import Engine

PROFILE = "postgresql-native-silo-synthetic-v1"
APPLICATION_IMAGE = "conceptflowai-api:dev"
ROOT = Path(__file__).resolve().parents[3]
MAX_DUMP_BYTES = 64 * 1024 * 1024
MAX_BASELINE_BYTES = 1024 * 1024
SILO_IAM_STEP_TIMEOUT = 60.0
REMAINING_GATES = (
    "REAL_BACKUP_CAPTURE_AND_EXTERNAL_KEY_RECOVERY_NOT_TESTED",
    "LATEST_EXTERNAL_ERASURE_AND_REVOCATION_JOURNALS_MUST_BE_REPLAYED",
    "OLD_REAL_DEPLOYMENT_FENCE_NOT_VERIFIED",
    "EXTERNAL_EFFECT_OUTCOMES_REQUIRE_OPERATOR_RECONCILIATION",
    "QUEUED_WORK_MUST_BE_REVIEWED_BEFORE_ANY_DISPATCHER_STARTS",
    "RPO_RTO_NOT_ESTABLISHED",
)
DATA = b"region,product,revenue\nNorth,A,0.10\nNorth,B,0.20\n"
BASELINE_NAME = "metadata-baseline.json"
_DIAGNOSTIC_TYPES = {
    "AttributeError",
    "TypeError",
    "ValueError",
    "KeyError",
    "NameError",
    "UnboundLocalError",
    "RuntimeError",
    "AssertionError",
    "OSError",
    "FileNotFoundError",
    "PermissionError",
    "ImportError",
    "ModuleNotFoundError",
    "UnicodeError",
    "JSONDecodeError",
    "ValidationError",
    "DBAPIError",
    "ProgrammingError",
    "IntegrityError",
    "OperationalError",
    "InterfaceError",
    "StatementError",
    "ClientError",
    "MetadataRestoreError",
    "NativeRestoreError",
    "KeyboardInterrupt",
    "Exception",
}


def _validated_origin(value: object) -> dict[str, str | int] | None:
    functions = {
        item.__code__.co_name
        for item in globals().values()
        if isinstance(item, FunctionType) and item.__module__ == __name__
    }
    if (
        not isinstance(value, dict)
        or set(value) != {"basename", "function", "line", "type"}
        or value["basename"] != "metadata_restore.py"
        or not isinstance(value["function"], str)
        or value["function"] not in functions
        or type(value["line"]) is not int
        or not 1 <= value["line"] <= 100_000
        or not isinstance(value["type"], str)
        or value["type"] not in _DIAGNOSTIC_TYPES
    ):
        return None
    return cast(dict[str, str | int], value)


def _error_origin(error: BaseException) -> dict[str, str | int] | None:
    """Only a trusted module frame and fixed exception type, never traceback text."""
    kind = type(error).__name__
    if kind not in _DIAGNOSTIC_TYPES:
        kind = "Exception"
    result = None
    current = error.__traceback__
    while current is not None:
        code = current.tb_frame.f_code
        if code.co_filename == __file__:
            result = (
                _validated_origin(
                    {
                        "basename": "metadata_restore.py",
                        "function": code.co_name,
                        "line": current.tb_lineno,
                        "type": kind,
                    }
                )
                or result
            )
        current = current.tb_next
    return result


class MetadataRestoreError(RuntimeError):
    """Only fixed error codes and synthetic fixture IDs cross this boundary."""

    def __init__(
        self,
        code: str,
        drill_id: str = "",
        *,
        cleanup_complete: bool = False,
        origin: dict[str, str | int] | None = None,
    ) -> None:
        self.code, self.drill_id, self.cleanup_complete = code, drill_id, cleanup_complete
        self.origin = _validated_origin(origin)
        super().__init__(code)


@dataclass(frozen=True)
class MetadataRestoreEvidence:
    drill_id: str
    profile: str
    migration_head: str
    source_sha256: str
    image_ids: dict[str, str]
    database_archive_sha256: str
    database_archive_bytes: int
    native_archive_sha256: str
    native_archive_bytes: int
    table_counts: dict[str, int]
    publication_execution_hash: str
    versions: tuple[native.NativeVersionEvidence, ...]
    delete_markers: tuple[native.NativeMarkerEvidence, ...]
    checks: tuple[str, ...]
    remaining_gates: tuple[str, ...] = REMAINING_GATES
    recovery_mode: str = "paused-no-dispatchers"
    promotion_allowed: bool = False
    resources_removed: bool = True
    backup_manifest_sha256: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _require(condition: object, code: str) -> None:
    if not condition:
        raise MetadataRestoreError(code)


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def stage_source(destination: Path, *, root: Path = ROOT) -> str:
    """Copy only approved code/contracts/migrations, never environments or symlinks."""
    root = root.resolve()
    paths = {
        Path("alembic.ini"),
        Path("infra/compose/initdb/010-roles.sql"),
        Path("packages/node-manifests/manifests.json"),
        Path("packages/workflow-schema/workflow.schema.json"),
    }
    for directory in ("src", "migrations"):
        for path in (root / directory).rglob("*"):
            relative = path.relative_to(root)
            if "__pycache__" in relative.parts:
                continue
            _require(not path.is_symlink(), "METADATA_SOURCE_SYMLINK_REJECTED")
            if path.is_file():
                _require(
                    path.suffix in {".py", ".json", ".mako"}
                    or relative == Path("src/conceptflowai/py.typed"),
                    "METADATA_SOURCE_FILE_NOT_ALLOWED",
                )
                paths.add(relative)
    fingerprints = {}
    for relative in sorted(paths):
        source = root / relative
        _require(
            not any((root / parent).is_symlink() for parent in (relative, *relative.parents))
            and source.is_file()
            and source.stat().st_size <= MAX_BASELINE_BYTES,
            "METADATA_SOURCE_FILE_INVALID",
        )
        data = source.read_bytes()
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        fingerprints[str(relative)] = hashlib.sha256(data).hexdigest()
    return hashlib.sha256(_canonical(fingerprints)).hexdigest()


def synthetic_journal_checks(directory: Path) -> tuple[str, ...]:
    """Freshness anchors stay outside the synthetic DB/native backup volumes."""
    key = directory / "journal.key"
    journal_directory = directory / "journal"
    journal_directory.mkdir(mode=0o700)
    descriptor = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(secrets.token_bytes(32))
    journal = FileErasureJournal(journal_directory, key, "synthetic-restore-v1")
    first = journal.append(
        ErasureEvent(uuid4(), uuid4(), uuid4(), datetime.now(UTC)), JournalWatermark()
    )
    # The independently held latest watermark is deliberately not read from a dump.
    second = journal.append(
        ErasureEvent(uuid4(), uuid4(), uuid4(), datetime.now(UTC)), first.watermark
    )
    _require(len(journal.verified(second.watermark)) == 2, "METADATA_JOURNAL_VERIFY_FAILED")
    try:
        journal.verified(first.watermark)
    except ErasureJournalError:
        pass
    else:
        raise MetadataRestoreError("METADATA_STALE_WATERMARK_ACCEPTED")
    path = journal_directory / "erasure.jsonl"
    original = path.read_bytes()
    path.write_bytes(original.splitlines(keepends=True)[0])
    try:
        journal.verified(second.watermark)
    except ErasureJournalError:
        pass
    else:
        raise MetadataRestoreError("METADATA_TRUNCATED_JOURNAL_ACCEPTED")
    finally:
        path.write_bytes(original)
    return ("INDEPENDENT_JOURNAL_WATERMARK_VERIFIED", "STALE_AND_TRUNCATED_JOURNALS_REJECTED")


def validate_fixture_environment(environment: dict[str, str]) -> None:
    _require(
        re.fullmatch(r"[0-9a-f]{32}", environment.get("CFA_METADATA_RESTORE_ID", "")),
        "METADATA_FIXTURE_ID_INVALID",
    )
    for name, role in (
        ("CFA_METADATA_ADMIN_URL", "conceptflowai"),
        ("CFA_METADATA_APP_URL", "conceptflowai_app"),
        ("CFA_METADATA_PURGE_URL", "conceptflowai_purge_operator"),
    ):
        parsed = urlsplit(environment.get(name, ""))
        _require(
            parsed.scheme == "postgresql"
            and parsed.hostname == "127.0.0.1"
            and parsed.port == 5432
            and parsed.path == "/conceptflowai"
            and parsed.username == role
            and bool(parsed.password)
            and not parsed.query
            and not parsed.fragment,
            "METADATA_FIXTURE_DATABASE_INVALID",
        )
    _require(
        environment.get("CFA_METADATA_STORAGE_ENDPOINT") == "http://127.0.0.1:9000"
        and re.fullmatch(
            r"conceptflowai-test-[0-9a-f]{32}", environment.get("CFA_METADATA_BUCKET", "")
        )
        and environment.get("PYTHONPATH") == "/proof/src"
        and not Path("/var/run/docker.sock").exists(),
        "METADATA_FIXTURE_ISOLATION_INVALID",
    )


def _engines(environment: dict[str, str]) -> tuple[Engine, Engine]:
    from conceptflowai.db import create_database_engine

    return (
        create_database_engine(environment["CFA_METADATA_ADMIN_URL"]),
        create_database_engine(environment["CFA_METADATA_APP_URL"]),
    )


def _migration_config() -> Any:
    from alembic.config import Config

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return config


def _fresh_cluster(admin: Engine) -> None:
    from sqlalchemy import text

    with admin.connect() as connection:
        _require(
            connection.execute(
                text("SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname")
            )
            .scalars()
            .all()
            == ["conceptflowai", "postgres"],
            "METADATA_CLUSTER_NOT_FRESH",
        )
        _require(
            connection.scalar(
                text("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")
            )
            == 0,
            "METADATA_CLUSTER_NOT_FRESH",
        )


def _counts(admin: Engine) -> dict[str, int]:
    from sqlalchemy import text

    with admin.connect() as connection:
        tables: list[str] = list(
            connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
            )
            .scalars()
            .all()
        )
        _require(len(tables) <= 100, "METADATA_TABLE_LIMIT")
        result = {}
        for name in tables:
            _require(re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name), "METADATA_TABLE_NAME_INVALID")
            result[name] = int(
                connection.scalar(text(f'SELECT count(*) FROM public."{name}"')) or 0
            )
        return result


def _roles(admin: Engine) -> list[dict[str, Any]]:
    from sqlalchemy import text

    with admin.connect() as connection:
        return [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT rolname,rolcanlogin,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,"
                    "rolreplication,rolinherit FROM pg_roles "
                    "WHERE rolname LIKE 'conceptflowai\\_%' "
                    "ESCAPE '\\' ORDER BY rolname"
                )
            ).mappings()
        ]


def _publication_guard_hash(admin: Engine) -> str:
    from sqlalchemy import text

    with admin.connect() as connection:
        guard = (
            connection.execute(
                text(
                    "SELECT t.tgenabled::text AS enabled, "
                    "pg_get_triggerdef(t.oid,true) AS trigger_definition, "
                    "pg_get_functiondef(t.tgfoid) AS function_definition "
                    "FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace "
                    "WHERE n.nspname='public' AND c.relname='workflow_revisions' "
                    "AND t.tgname='workflow_revision_immutable' AND NOT t.tgisinternal"
                )
            )
            .mappings()
            .one_or_none()
        )
    _require(guard is not None and guard["enabled"] == "O", "METADATA_PUBLICATION_GUARD_MISSING")
    assert guard is not None
    return hashlib.sha256(_canonical(dict(guard))).hexdigest()


def _check_publication_immutable(
    app: Engine,
    owner: UUID,
    publication_id: UUID,
    definition: dict[str, Any],
) -> None:
    """Exercise the application boundary; trusted maintenance is intentionally allowed."""
    from sqlalchemy import update
    from sqlalchemy.exc import DBAPIError

    from conceptflowai.db import transaction
    from conceptflowai.workflows.models import WorkflowRevision

    changed = copy.deepcopy(definition)
    label = "Synthetic restore mutation"
    changed["name"] = label if definition.get("name") != label else label + " alternate"
    try:
        with transaction(app, owner) as session:
            session.execute(
                update(WorkflowRevision)
                .where(WorkflowRevision.id == publication_id)
                .values(definition=changed)
            )
            # Even if the guard is absent, the synthetic mutation must roll back.
            raise MetadataRestoreError("METADATA_IMMUTABILITY_GUARD_MISSING")
    except DBAPIError as error:
        _require(
            getattr(error.orig, "sqlstate", None) == "42501",
            "METADATA_IMMUTABILITY_REJECTION_MISMATCH",
        )


def _prepare_target(
    admin: Engine, baseline: dict[str, Any], purge_password: str | None = None
) -> None:
    from sqlalchemy import text

    _fresh_cluster(admin)
    roles = baseline.get("roles")
    _require(isinstance(roles, list) and 1 <= len(roles) <= 32, "METADATA_ROLES_INVALID")
    roles = cast(list[dict[str, Any]], roles)
    with admin.begin() as connection:
        for role in roles:
            _require(
                isinstance(role, dict)
                and set(role)
                == {
                    "rolname",
                    "rolcanlogin",
                    "rolsuper",
                    "rolbypassrls",
                    "rolcreatedb",
                    "rolcreaterole",
                    "rolreplication",
                    "rolinherit",
                }
                and re.fullmatch(r"conceptflowai_[a-z_]{1,50}", role.get("rolname", ""))
                and all(type(value) is bool for name, value in role.items() if name != "rolname")
                and not any(
                    role[name]
                    for name in (
                        "rolsuper",
                        "rolbypassrls",
                        "rolcreatedb",
                        "rolcreaterole",
                        "rolreplication",
                        "rolinherit",
                    )
                ),
                "METADATA_ROLES_INVALID",
            )
            login = "LOGIN" if role["rolcanlogin"] else "NOLOGIN"
            connection.execute(
                text(
                    f'CREATE ROLE "{role["rolname"]}" {login} NOSUPERUSER NOBYPASSRLS '
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
                )
            )
        # Re-establish only the public local application fixture credential;
        # provider/worker credentials are intentionally not restored or enabled.
        connection.execute(
            text("ALTER ROLE conceptflowai_app PASSWORD 'conceptflowai-runtime-local'")
        )
        if purge_password is not None:
            _require(
                re.fullmatch(r"[0-9a-f]{48}", purge_password), "METADATA_PURGE_CREDENTIAL_INVALID"
            )
            _require(
                any(role["rolname"] == "conceptflowai_purge_operator" for role in roles),
                "METADATA_REPLAY_ROLE_MISSING",
            )
            connection.exec_driver_sql(
                "ALTER ROLE conceptflowai_purge_operator PASSWORD '" + purge_password + "'"
            )


def _baseline(path: Path, expected_digest: str | None = None) -> dict[str, Any]:
    _require(path.is_file() and not path.is_symlink(), "METADATA_BASELINE_INVALID")
    data = path.read_bytes()
    _require(0 < len(data) <= MAX_BASELINE_BYTES, "METADATA_BASELINE_LIMIT")
    if expected_digest is not None:
        _require(hashlib.sha256(data).hexdigest() == expected_digest, "METADATA_BASELINE_CHANGED")
    document = json.loads(data)
    _require(isinstance(document, dict), "METADATA_BASELINE_INVALID")
    return cast(dict[str, Any], document)


def _seed(admin: Engine, app: Engine, environment: dict[str, str]) -> dict[str, Any]:
    import boto3
    from alembic import command
    from botocore.config import Config
    from sqlalchemy import select, text

    from conceptflowai.artifacts.repository import ArtifactJobs, ArtifactRepository
    from conceptflowai.artifacts.storage import S3Storage
    from conceptflowai.artifacts.worker import ArtifactWorker
    from conceptflowai.auth.oidc import VerifiedIdentity
    from conceptflowai.auth.store import AuthStore
    from conceptflowai.config import ArtifactConfiguration
    from conceptflowai.connections.repository import (
        ConnectionSpec,
        ConnectionsRepository,
        PolicyPin,
    )
    from conceptflowai.db import create_database_engine
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.runtime.models import ArtifactReference
    from conceptflowai.runtime.repository import PreparedRun, RunRepository
    from conceptflowai.scheduling.repository import CollectionSpec, SchedulingRepository
    from conceptflowai.sdk import Workflow
    from conceptflowai.tenancy.repository import TenancyRepository
    from conceptflowai.triggers.repository import JsonTriggerRepository, TriggerSpec
    from conceptflowai.workflows.documents import CreateWorkflowRequest
    from conceptflowai.workflows.repository import RevisionRecord, WorkflowRepository
    from conceptflowai.workflows.service import WorkflowService

    _fresh_cluster(admin)
    with admin.begin() as connection:
        connection.exec_driver_sql((ROOT / "infra/compose/initdb/010-roles.sql").read_text())
        config = _migration_config()
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    identities = AuthStore(app)
    owner = identities.sign_in(
        VerifiedIdentity("synthetic-restore", uuid4().hex, None, False), 600
    )[1].user_id
    outsider = identities.sign_in(
        VerifiedIdentity("synthetic-restore", uuid4().hex, None, False), 600
    )[1].user_id
    workspace = TenancyRepository(app).list_workspaces(owner)[0].id
    digest = hashlib.sha256(DATA).hexdigest()
    artifacts = ArtifactRepository(app)
    artifact = artifacts.reserve(
        owner,
        workspace,
        "synthetic.csv",
        "text/csv",
        len(DATA),
        digest,
        uuid4().hex,
        "a" * 64,
        300,
        86400,
    )
    endpoint, bucket = (
        environment["CFA_METADATA_STORAGE_ENDPOINT"],
        environment["CFA_METADATA_BUCKET"],
    )
    storage_admin = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=environment["MINIO_ROOT_USER"],
        aws_secret_access_key=environment["MINIO_ROOT_PASSWORD"],
        config=Config(
            signature_version="s3v4",
            connect_timeout=1,
            read_timeout=3,
            retries={"total_max_attempts": 1},
            proxies={},
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    storage_admin.create_bucket(Bucket=bucket)
    storage_admin.put_bucket_versioning(
        Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
    )
    storage_admin.put_bucket_tagging(
        Bucket=bucket,
        Tagging={"TagSet": [{"Key": "purpose", "Value": "synthetic-metadata-restore"}]},
    )
    first = storage_admin.put_object(
        Bucket=bucket,
        Key=artifact.object_key,
        Body=DATA,
        ContentType="text/csv",
        Metadata={"proof": environment["CFA_METADATA_RESTORE_ID"]},
        Tagging="fixture=original",
    )
    original_version = native._version(first.get("VersionId"))
    artifacts.finalize(owner, artifact.id, original_version)
    worker_url = app.url.set(
        username="conceptflowai_artifact_worker", password="conceptflowai-artifact-worker-local"
    ).render_as_string(hide_password=False)
    scanner_engine = create_database_engine(worker_url)
    scanner_storage = S3Storage(
        endpoint, "us-east-1", bucket, "conceptflowai-worker", "conceptflowai-object-worker-secret"
    )
    try:
        worker = ArtifactWorker(
            ArtifactConfiguration(_env_file=None), ArtifactJobs(scanner_engine), scanner_storage
        )
        _require(worker.run_once(), "METADATA_SYNTHETIC_SCAN_NOT_RUN")
        ready = artifacts.get(owner, artifact.id)
        _require(
            ready and ready.state == "READY" and ready.verified_sha256 == digest,
            "METADATA_SYNTHETIC_SCAN_FAILED",
        )
    finally:
        scanner_storage.close()
        scanner_engine.dispose()
    # The retained metadata intentionally points at an older exact version whose
    # current key is now hidden by a delete marker. A key-only reupload cannot pass.
    storage_admin.put_object(
        Bucket=bucket,
        Key=artifact.object_key,
        Body=DATA.replace(b"0.10", b"9.99"),
        ContentType="text/csv",
        Metadata={"proof": environment["CFA_METADATA_RESTORE_ID"]},
        Tagging="fixture=overwrite",
    )
    storage_admin.delete_object(Bucket=bucket, Key=artifact.object_key)
    storage_admin.put_object(
        Bucket=bucket,
        Key=f"artifacts/{workspace}/{uuid4()}",
        Body=b"region,product,revenue\n" + b"West,A,1234567890\n" * 40000,
        ContentType="text/csv",
        Metadata={"proof": environment["CFA_METADATA_RESTORE_ID"]},
        Tagging="fixture=fragments",
    )
    storage_admin.close()
    kernel = installed_kernel()
    workflows = WorkflowService(WorkflowRepository(app), kernel.installed_implementations())
    definition = (
        Workflow(
            "synthetic/recovery",
            name="Synthetic recovery workflow",
            input_schema={
                "type": "object",
                "properties": {"artifact_ref": {"type": "string"}},
                "required": ["artifact_ref"],
                "additionalProperties": False,
            },
        )
        .map_fields("preserve_reference")
        .compile()
    )
    workflow, draft = workflows.create(
        owner,
        workspace,
        CreateWorkflowRequest(name=definition["name"], definition=definition),
        uuid4().hex,
    )
    revision = workflows.publish(owner, workflow.id, draft.draft_edit_token, uuid4().hex)
    inputs = {"artifact_ref": str(artifact.id)}

    def prepare(session: Any, saved: RevisionRecord) -> PreparedRun:
        return PreparedRun(
            inputs=inputs,
            ordered_node_ids=list(
                kernel.verify_snapshot(
                    saved.definition,
                    saved.definition_hash,
                    saved.execution_hash,
                    saved.pinned_dependencies,
                )
            ),
            timeout_seconds=1800,
            max_attempts=2,
            artifact_ids=[artifact.id],
        )

    run = RunRepository(app).accept(
        owner, workflow.id, revision.revision, uuid4().hex, "b" * 64, prepare
    )
    triggers = JsonTriggerRepository(app, kernel)
    timer = triggers.create(
        owner,
        workflow.id,
        TriggerSpec(
            "Synthetic paused timer",
            "timer",
            revision.revision,
            revision.execution_hash,
            inputs=inputs,
            recurrence={"kind": "daily", "timezone": "UTC", "local_time": "12:00"},
        ),
        uuid4().hex,
        "d" * 64,
    ).trigger
    triggers.transition(owner, timer.id, "pause", timer.state_version, uuid4().hex)
    repeating = SchedulingRepository(app)
    collection = repeating.create_collection(
        owner,
        workspace,
        CollectionSpec(
            "Synthetic restore inputs", required_columns=("region", "product", "revenue")
        ),
        uuid4().hex,
        "c" * 64,
    )
    sources = ConnectionsRepository(app)
    source = sources.create(
        owner,
        workspace,
        ConnectionSpec(
            "Synthetic paused source",
            collection.id,
            collection.policy_version,
            collection.policy_hash,
            PolicyPin("synthetic", "e" * 64, "f" * 64, 1),
            grant_days=7,
        ),
        uuid4().hex,
        "e" * 64,
    )
    sources.pause(owner, source.id, source.state_version)
    repeating.pause_collection(owner, collection.id, collection.state_version)
    with admin.connect() as connection:
        head = connection.scalar(text("SELECT version_num FROM alembic_version"))
        pins = connection.execute(
            select(
                ArtifactReference.id,
                ArtifactReference.artifact_id,
                ArtifactReference.required_until,
            ).where(ArtifactReference.run_id == run.id)
        ).all()
    _require(len(pins) == 1, "METADATA_SYNTHETIC_PIN_MISSING")
    return {
        "run_id": str(run.id),
        "owner": str(owner),
        "outsider": str(outsider),
        "workspace": str(workspace),
        "artifact_id": str(artifact.id),
        "object_key": artifact.object_key,
        "object_version": original_version,
        "artifact_sha256": digest,
        "workflow_id": str(workflow.id),
        "revision": revision.revision,
        "publication": [
            revision.definition,
            revision.definition_hash,
            revision.execution_hash,
            revision.pinned_dependencies,
        ],
        "publication_guard_hash": _publication_guard_hash(admin),
        "pin": [str(pins[0].id), str(pins[0].artifact_id), pins[0].required_until.isoformat()],
        "collection_id": str(collection.id),
        "timer_id": str(timer.id),
        "connection_id": str(source.id),
        "migration_head": head,
        "roles": _roles(admin),
        "counts": _counts(admin),
    }


def _verify_restored(
    admin: Engine, app: Engine, baseline: dict[str, Any], environment: dict[str, str]
) -> tuple[str, ...]:
    import httpx
    from alembic.script import ScriptDirectory
    from pydantic import SecretStr
    from sqlalchemy import select, text

    from conceptflowai.artifacts.repository import ArtifactNotFoundError, ArtifactRepository
    from conceptflowai.artifacts.service import ArtifactService
    from conceptflowai.artifacts.storage import S3Storage
    from conceptflowai.config import Settings
    from conceptflowai.connections.repository import ConnectionsRepository
    from conceptflowai.db import transaction
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.runtime.models import ArtifactReference
    from conceptflowai.runtime.repository import RunRepository
    from conceptflowai.scheduling.repository import SchedulingRepository
    from conceptflowai.triggers.repository import JsonTriggerRepository
    from conceptflowai.workflows.models import WorkflowRevision
    from conceptflowai.workflows.repository import WorkflowRepository

    _require(_counts(admin) == baseline["counts"], "METADATA_RESTORED_COUNTS_MISMATCH")
    _require(_roles(admin) == baseline["roles"], "METADATA_RESTORED_ROLES_MISMATCH")
    _require(
        _publication_guard_hash(admin) == baseline["publication_guard_hash"],
        "METADATA_PUBLICATION_GUARD_CHANGED",
    )
    with admin.connect() as connection:
        head = connection.scalar(text("SELECT version_num FROM alembic_version"))
    _require(
        head
        == baseline["migration_head"]
        == ScriptDirectory.from_config(_migration_config()).get_current_head(),
        "METADATA_RESTORED_HEAD_MISMATCH",
    )
    owner, outsider = UUID(baseline["owner"]), UUID(baseline["outsider"])
    artifact_id, workflow_id, run_id = (
        UUID(baseline["artifact_id"]),
        UUID(baseline["workflow_id"]),
        UUID(baseline["run_id"]),
    )
    revision = WorkflowRepository(app).get_revision(owner, workflow_id, baseline["revision"])
    _require(
        [
            revision.definition,
            revision.definition_hash,
            revision.execution_hash,
            revision.pinned_dependencies,
        ]
        == baseline["publication"],
        "METADATA_PUBLICATION_CHANGED",
    )
    kernel = installed_kernel()
    kernel.verify_snapshot(
        revision.definition,
        revision.definition_hash,
        revision.execution_hash,
        revision.pinned_dependencies,
    )
    _check_publication_immutable(app, owner, revision.id, revision.definition)
    _require(
        WorkflowRepository(app).get_revision(owner, workflow_id, baseline["revision"]) == revision,
        "METADATA_PUBLICATION_CHANGED",
    )
    with transaction(app, outsider) as session:
        _require(
            session.scalar(
                select(WorkflowRevision.id).where(WorkflowRevision.workflow_id == workflow_id)
            )
            is None,
            "METADATA_RLS_PUBLICATION_LEAK",
        )
    _require(
        ArtifactRepository(app).get(outsider, artifact_id) is None, "METADATA_RLS_ARTIFACT_LEAK"
    )
    with admin.connect() as connection:
        pins = connection.execute(
            select(
                ArtifactReference.id,
                ArtifactReference.artifact_id,
                ArtifactReference.required_until,
            ).where(ArtifactReference.run_id == run_id)
        ).all()
        _require(
            len(pins) == 1
            and [str(pins[0].id), str(pins[0].artifact_id), pins[0].required_until.isoformat()]
            == baseline["pin"],
            "METADATA_RESTORED_PIN_CHANGED",
        )
        _require(
            connection.scalar(
                text("SELECT count(*) FROM runtime_outbox WHERE delivered_at IS NOT NULL")
            )
            == 0,
            "METADATA_RESTORE_DISPATCH_DETECTED",
        )
        _require(
            connection.scalar(text("SELECT count(*) FROM step_attempts")) == 0,
            "METADATA_RESTORE_EXECUTION_DETECTED",
        )
    run = RunRepository(app).get(owner, run_id)
    _require(
        run.state == "QUEUED"
        and run.started_at is None
        and run.artifact_snapshots[0]["object_version_id"] == baseline["object_version"],
        "METADATA_QUEUED_RUN_CHANGED",
    )
    repeating = SchedulingRepository(app)
    timer = JsonTriggerRepository(app, kernel).get(owner, UUID(baseline["timer_id"]))
    _require(
        repeating.get_collection(owner, UUID(baseline["collection_id"])).state == "PAUSED"
        and timer.kind == "timer"
        and timer.state == "PAUSED"
        and timer.next_due_at is None
        and ConnectionsRepository(app).get(owner, UUID(baseline["connection_id"])).state
        == "PAUSED",
        "METADATA_RESTORE_NOT_PAUSED",
    )
    storage = S3Storage(
        environment["CFA_METADATA_STORAGE_ENDPOINT"],
        "us-east-1",
        environment["CFA_METADATA_BUCKET"],
        "conceptflowai-local",
        "conceptflowai-object-local-secret",
    )
    try:
        settings = Settings(
            _env_file=None,
            database_url=SecretStr(environment["CFA_METADATA_APP_URL"]),
            redis_url=SecretStr("redis://127.0.0.1:1/0"),
            artifacts_enabled=True,
            object_store_endpoint=environment["CFA_METADATA_STORAGE_ENDPOINT"],
            object_store_bucket=environment["CFA_METADATA_BUCKET"],
            object_store_access_key=SecretStr("conceptflowai-local"),
            object_store_secret_key=SecretStr("conceptflowai-object-local-secret"),
        )
        service = ArtifactService(settings, ArtifactRepository(app), storage)
        try:
            service.download(outsider, artifact_id)
        except ArtifactNotFoundError:
            pass
        else:
            raise MetadataRestoreError("METADATA_SCOPED_DOWNLOAD_LEAK")
        signed, ttl = service.download(owner, artifact_id)
        _require(
            parse_qs(urlsplit(signed).query).get("versionId") == [baseline["object_version"]]
            and 1 <= ttl <= 300,
            "METADATA_DOWNLOAD_VERSION_CHANGED",
        )
        response = httpx.get(signed, timeout=5, trust_env=False)
        _require(
            response.status_code == 200
            and hashlib.sha256(response.content).hexdigest() == baseline["artifact_sha256"]
            and response.headers.get("content-disposition", "").startswith("attachment;"),
            "METADATA_RESTORED_DOWNLOAD_FAILED",
        )
    finally:
        storage.close()
    _require(_counts(admin) == baseline["counts"], "METADATA_VERIFICATION_MUTATED_COUNTS")
    return (
        "CURRENT_MIGRATION_HEAD_AND_TABLE_COUNTS_MATCH",
        "RESTRICTED_ROLE_ATTRIBUTES_RESTORED",
        "PUBLICATION_HASHES_CODE_PINS_AND_IMMUTABILITY_PRESERVED",
        "ENABLED_PUBLICATION_TRIGGER_AND_FUNCTION_DEFINITIONS_MATCH",
        "TENANT_RLS_AND_SCOPED_DOWNLOAD_DENIAL",
        "EXACT_OLDER_VERSION_DOWNLOAD_WITH_DELETE_MARKER",
        "RETENTION_PIN_UNCHANGED",
        "PAUSED_SCHEDULE_COLLECTION_AND_SOURCE_GRANTS",
        "QUEUED_RUN_UNEXECUTED_NO_DISPATCH",
    )


def _isolation(
    fixture: native._DockerFixture, resource: native._Resource, network: str, volumes: set[str]
) -> None:
    _require(fixture.owned(resource), "METADATA_RESOURCE_NOT_OWNED")
    _require(
        fixture.inspect(resource, "{{.HostConfig.NetworkMode}}") == network
        and fixture.inspect(resource, "{{json .HostConfig.PortBindings}}") in {"{}", "null"},
        "METADATA_NETWORK_ISOLATION_FAILED",
    )
    mounts = json.loads(fixture.inspect(resource, "{{json .Mounts}}") or "[]")
    _require(
        isinstance(mounts, list)
        and all(item.get("Type") == "volume" and item.get("Name") in volumes for item in mounts)
        and {item["Name"] for item in mounts} == volumes,
        "METADATA_VOLUME_ISOLATION_FAILED",
    )


def _postgres(
    fixture: native._DockerFixture,
    image: str,
    role: str,
    data: native._Resource,
    archive: native._Resource,
    password: str,
    *,
    readonly_archive: bool = False,
) -> native._Resource:
    resource = fixture.container(
        role,
        image,
        [
            "--network=none",
            "--env=POSTGRES_USER",
            "--env=POSTGRES_DB",
            "--env=POSTGRES_PASSWORD",
            # Standard initdb needs these capabilities inside its new volume, then
            # the image entrypoint drops to its postgres user for serving.
            "--cap-add=CHOWN",
            "--cap-add=DAC_OVERRIDE",
            "--cap-add=FOWNER",
            "--cap-add=SETGID",
            "--cap-add=SETUID",
            *native._mount(data, "/var/lib/postgresql/data"),
            *native._mount(archive, "/archive", readonly=readonly_archive),
        ],
        ["postgres", "-c", "listen_addresses=127.0.0.1"],
        environment={
            "POSTGRES_USER": "conceptflowai",
            "POSTGRES_DB": "conceptflowai",
            "POSTGRES_PASSWORD": password,
        },
    )
    _isolation(fixture, resource, "none", {data.name, archive.name})
    fixture.start(resource)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            fixture.command(
                [
                    "container",
                    "exec",
                    resource.identifier,
                    "pg_isready",
                    "--host=127.0.0.1",
                    "--port=5432",
                    "--username=conceptflowai",
                    "--dbname=conceptflowai",
                ]
            )
            return resource
        except native.NativeRestoreError:
            _require(fixture.state(resource).get("Running"), "METADATA_POSTGRES_START_FAILED")
            time.sleep(0.2)
    raise MetadataRestoreError("METADATA_POSTGRES_READY_TIMEOUT")


def _silo(
    fixture: native._DockerFixture,
    image: str,
    role: str,
    data: native._Resource,
    postgres: native._Resource,
    environment: dict[str, str],
) -> tuple[native._Resource, S3Client]:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError

    network = "container:" + postgres.identifier
    resource = fixture.container(
        role,
        image,
        [
            "--network=" + network,
            "--env=MINIO_ROOT_USER",
            "--env=MINIO_ROOT_PASSWORD",
            "--env=MINIO_BROWSER=off",
            *native._mount(data, "/data"),
        ],
        ["server", "/data", "--address", "127.0.0.1:9000", "--console-address", "127.0.0.1:9001"],
        environment=environment,
    )
    _isolation(fixture, resource, network, {data.name})
    fixture.start(resource)
    client: S3Client = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:9000",
        region_name="us-east-1",
        aws_access_key_id=environment["MINIO_ROOT_USER"],
        aws_secret_access_key=environment["MINIO_ROOT_PASSWORD"],
        config=Config(
            signature_version="s3v4",
            connect_timeout=1,
            read_timeout=3,
            retries={"total_max_attempts": 1},
            proxies={},
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    endpoint = cast(native._S3Internals, client)._endpoint
    endpoint.http_session.close()
    endpoint.http_session = native._DockerLoopbackSession(fixture, resource)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            client.list_buckets()
            return resource, client
        except (BotoCoreError, ClientError, native.NativeRestoreError):
            _require(fixture.state(resource).get("Running"), "METADATA_SILO_START_FAILED")
            time.sleep(0.2)
    client.close()
    raise MetadataRestoreError("METADATA_SILO_READY_TIMEOUT")


def _bootstrap_silo(
    fixture: native._DockerFixture, resource: native._Resource, directory: Path
) -> None:
    bootstrap = directory / "s3-bootstrap"
    bootstrap.mkdir()
    for name in ("api-policy.json", "worker-policy.json"):
        shutil.copyfile(ROOT / "infra/compose/object-store" / name, bootstrap / name)
    fixture.command(["container", "cp", str(bootstrap), resource.identifier + ":/proof-bootstrap"])
    execute = ["container", "exec", resource.identifier]
    # Expand the fixture's root credentials inside its own container.
    fixture.command(
        [
            *execute,
            "/bin/sh",
            "-ec",
            'mcli alias set proof http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"',
        ],
        timeout=SILO_IAM_STEP_TIMEOUT,
    )
    # Bound each IAM operation independently of the rest of the batch.
    for role, user, password in (
        ("api", "conceptflowai-local", "conceptflowai-object-local-secret"),
        ("worker", "conceptflowai-worker", "conceptflowai-object-worker-secret"),
    ):
        policy = "proof-" + role
        fixture.command(
            [
                *execute,
                "mcli",
                "admin",
                "policy",
                "create",
                "proof",
                policy,
                f"/proof-bootstrap/{role}-policy.json",
            ],
            timeout=SILO_IAM_STEP_TIMEOUT,
        )
        fixture.command(
            [*execute, "mcli", "admin", "user", "add", "proof", user, password],
            timeout=SILO_IAM_STEP_TIMEOUT,
        )
        fixture.command(
            [*execute, "mcli", "admin", "policy", "attach", "proof", policy, "--user", user],
            timeout=SILO_IAM_STEP_TIMEOUT,
        )


def _application_image(fixture: native._DockerFixture) -> str:
    identifier = fixture.command(["image", "inspect", "--format", "{{.Id}}", APPLICATION_IMAGE])
    _require(
        identifier and re.fullmatch(r"sha256:[0-9a-f]{64}", identifier),
        "METADATA_LOCAL_APPLICATION_IMAGE_REQUIRED",
    )
    return str(identifier)


def _application_archive(directory: Path) -> bytes:
    """Normalize trusted staging ownership without widening private file modes."""
    files: list[tuple[Path, bytes]] = []
    directories = {Path("proof")}
    private = {Path(BASELINE_NAME), Path("metadata-erasure-replay.json")}
    explicit = {
        Path("alembic.ini"),
        Path("infra/compose/initdb/010-roles.sql"),
        Path("packages/node-manifests/manifests.json"),
        Path("packages/workflow-schema/workflow.schema.json"),
    }
    total = 0
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        _require(not path.is_symlink(), "METADATA_SOURCE_SYMLINK_REJECTED")
        if path.is_dir():
            continue
        _require(
            path.is_file()
            and (
                relative in private
                or relative in explicit
                or relative.parts[0] in {"src", "migrations"}
                and (
                    path.suffix in {".py", ".json", ".mako"}
                    or relative == Path("src/conceptflowai/py.typed")
                )
            ),
            "METADATA_SOURCE_FILE_NOT_ALLOWED",
        )
        _require(path.stat().st_size <= MAX_BASELINE_BYTES, "METADATA_SOURCE_FILE_INVALID")
        data = path.read_bytes()
        total += len(data)
        _require(total <= 16 * 1024 * 1024 and len(files) < 2000, "METADATA_SOURCE_LIMIT")
        files.append((relative, data))
        directories.update(Path("proof") / parent for parent in relative.parents)
    _require(files, "METADATA_SOURCE_FILE_INVALID")
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for relative in sorted(directories, key=lambda path: (len(path.parts), str(path))):
            member = tarfile.TarInfo(str(relative))
            member.type, member.mode = tarfile.DIRTYPE, 0o700
            member.uid = member.gid = 10001
            archive.addfile(member)
        for relative, data in files:
            member = tarfile.TarInfo(str(Path("proof") / relative))
            member.mode = 0o600 if relative in private else 0o644
            member.uid = member.gid = 10001
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def _application_helper(
    fixture: native._DockerFixture,
    image: str,
    postgres: native._Resource,
    directory: Path,
    environment: dict[str, str],
    phase: str,
) -> tuple[native._Resource, dict[str, Any]]:
    network = "container:" + postgres.identifier
    resource = fixture.container(
        "metadata-" + phase,
        image,
        [
            "--network=" + network,
            "--entrypoint=/app/.venv/bin/python",
            "--user=10001:10001",
            "--workdir=/proof",
            *["--env=" + key for key in sorted(environment)],
        ],
        ["-m", "conceptflowai.operations.metadata_restore", "--fixture-phase", phase],
        environment=environment,
    )
    _isolation(fixture, resource, network, set())
    # Streamed tar headers preserve numeric ownership without --archive, whose
    # Docker Engine 23 implementation attempts a passwd lookup for a numeric USER.
    fixture.raw_command(
        ["container", "cp", "-", resource.identifier + ":/"],
        input_data=_application_archive(directory),
    )
    fixture.start(resource)
    deadline = time.monotonic() + 90
    while fixture.state(resource).get("Running") is True:
        _require(time.monotonic() < deadline, "METADATA_APPLICATION_HELPER_TIMEOUT")
        time.sleep(0.1)
    result_path = directory.parent / f"{phase}-result.json"
    fixture.command(
        [
            "container",
            "cp",
            resource.identifier + ":/proof/metadata-phase-result.json",
            str(result_path),
        ]
    )
    result = _baseline(result_path)
    if result.get("status") != "passed" or fixture.state(resource).get("ExitCode") != 0:
        code = result.get("code")
        raise MetadataRestoreError(
            code
            if isinstance(code, str) and re.fullmatch(r"METADATA_[A-Z0-9_]{1,100}", code)
            else "METADATA_APPLICATION_HELPER_FAILED",
            origin=_validated_origin(result.get("origin")),
        )
    return resource, result


def _archive_details(fixture: native._DockerFixture, postgres: native._Resource) -> tuple[str, int]:
    output = (
        fixture.command(
            [
                "container",
                "exec",
                postgres.identifier,
                "/bin/sh",
                "-ec",
                "sha256sum /archive/metadata.dump\nstat -c %s /archive/metadata.dump",
            ]
        )
        or ""
    )
    lines = output.splitlines()
    _require(
        len(lines) == 2
        and re.fullmatch(r"[0-9a-f]{64}  /archive/metadata\.dump", lines[0])
        and lines[1].isdigit()
        and 0 < int(lines[1]) <= MAX_DUMP_BYTES,
        "METADATA_DUMP_INVALID",
    )
    return lines[0].split()[0], int(lines[1])


def _manifest_fingerprint(
    baseline: dict[str, Any],
    drill_id: str,
    images: dict[str, str],
    dump: tuple[str, int],
    archive: tuple[str, int],
    snapshot_at: datetime,
) -> str:
    manifest = BackupManifest.model_validate(
        {
            "format_version": "conceptflowai-backup-v1",
            "backup_id": drill_id,
            "deployment_id": drill_id,
            "snapshot_at": snapshot_at.isoformat().replace("+00:00", "Z"),
            "completed_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "migration_head": baseline["migration_head"],
            "images": [
                {
                    "component": name,
                    "image_ref": reference,
                    "sha256": images[name].removeprefix("sha256:"),
                }
                for name, reference in (
                    ("application", APPLICATION_IMAGE),
                    ("postgresql", native.ARCHIVE_TOOL_IMAGE),
                    ("objectstore", native.SILO_IMAGE),
                )
            ],
            "archives": [
                {
                    "kind": kind,
                    "relative_path": filename,
                    "sha256": details[0],
                    "size_bytes": details[1],
                    "externally_encrypted": False,
                    "key_reference_id": None,
                }
                for kind, filename, details in (
                    ("postgresql-custom", "metadata.dump", dump),
                    ("silo-native-volume", "native.tar", archive),
                )
            ],
            "required_artifacts": [
                {
                    "key": baseline["object_key"],
                    "version_id": baseline["object_version"],
                    "sha256": baseline["artifact_sha256"],
                    "size_bytes": len(DATA),
                }
            ],
            "required_artifact_count": 1,
            "required_inventory_complete": True,
            "storage_quiesced": True,
            "key_references": [],
        }
    )
    return hashlib.sha256(_canonical(manifest.model_dump(mode="json"))).hexdigest()


def _replay_envelope(directory: Path, workspace_id: UUID, destination: Path) -> str:
    """Verify a post-backup event using an anchor held outside restored volumes."""
    private = directory / "latest-replay-journal"
    private.mkdir(mode=0o700)
    key_path = private / "independent.key"
    descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(secrets.token_bytes(32))
    journal = FileErasureJournal(private, key_path, "synthetic-latest-replay-v1")
    receipt = journal.append(
        ErasureEvent(workspace_id, uuid4(), uuid4(), datetime.now(UTC)), JournalWatermark()
    )
    independent_latest = receipt.watermark
    verified = journal.verified(independent_latest)
    _require(len(verified) == 1 and verified[0] == receipt, "METADATA_REPLAY_RECEIPT_NOT_VERIFIED")
    document = {
        "event": receipt.event.payload(),
        "watermark": asdict(independent_latest),
        "entry_hash": receipt.entry_hash,
        "key_id": receipt.key_id,
    }
    data = _canonical(document)
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _verify_erasure_replay(
    admin: Engine, app: Engine, baseline: dict[str, Any], environment: dict[str, str]
) -> tuple[str, ...]:
    from sqlalchemy import select, text

    from conceptflowai.artifacts.models import Artifact
    from conceptflowai.artifacts.repository import ArtifactRepository
    from conceptflowai.db import create_database_engine, transaction
    from conceptflowai.operations.erasure_journal import JournalReceipt
    from conceptflowai.operations.purge import PurgeRepository
    from conceptflowai.runtime.models import ArtifactReference, Run
    from conceptflowai.tenancy.models import Workspace
    from conceptflowai.workflows.models import WorkflowRevision

    expected = environment.get("CFA_METADATA_REPLAY_SHA256", "")
    _require(re.fullmatch(r"[0-9a-f]{64}", expected), "METADATA_REPLAY_FINGERPRINT_REQUIRED")
    envelope = _baseline(ROOT / "metadata-erasure-replay.json", expected)
    event = envelope["event"]
    latest = JournalWatermark(**envelope["watermark"])
    receipt = JournalReceipt(
        ErasureEvent(
            UUID(event["workspace_id"]),
            UUID(event["deletion_job_id"]),
            UUID(event["generation"]),
            datetime.fromisoformat(event["requested_at"]),
        ),
        latest,
        envelope["entry_hash"],
        envelope["key_id"],
    )
    _require(
        str(receipt.event.workspace_id) == baseline["workspace"], "METADATA_REPLAY_SCOPE_INVALID"
    )
    operator = create_database_engine(environment["CFA_METADATA_PURGE_URL"])
    try:
        repository = PurgeRepository(operator)
        plan = repository.replay_fence(receipt, latest)
        repeated = repository.replay_fence(receipt, latest)
        _require(
            plan == repeated
            and plan.id == receipt.event.deletion_job_id
            and plan.generation == receipt.event.generation
            and plan.state == "FENCED",
            "METADATA_ERASURE_REPLAY_NOT_IDEMPOTENT",
        )
    finally:
        operator.dispose()
    owner, workspace = UUID(baseline["owner"]), UUID(baseline["workspace"])
    with transaction(app, owner) as session:
        for model in (Artifact, Run, WorkflowRevision):
            _require(
                session.scalar(select(model.id).where(model.workspace_id == workspace)) is None,
                "METADATA_ERASURE_REPLAY_RLS_LEAK",
            )
    _require(
        ArtifactRepository(app).get(owner, UUID(baseline["artifact_id"])) is None,
        "METADATA_ERASURE_REPLAY_ARTIFACT_LEAK",
    )
    with admin.connect() as connection:
        _require(
            connection.scalar(select(Workspace.lifecycle_state).where(Workspace.id == workspace))
            == "DELETING",
            "METADATA_ERASURE_REPLAY_NOT_FENCED",
        )
        _require(
            connection.scalar(
                text("SELECT origin FROM workspace_purge_claims WHERE workspace_id=:workspace"),
                {"workspace": workspace},
            )
            == "REPLAY",
            "METADATA_ERASURE_REPLAY_ORIGIN_INVALID",
        )
        pin = connection.execute(
            select(
                ArtifactReference.id,
                ArtifactReference.artifact_id,
                ArtifactReference.required_until,
            ).where(ArtifactReference.run_id == UUID(baseline["run_id"]))
        ).one()
        _require(
            [str(pin.id), str(pin.artifact_id), pin.required_until.isoformat()] == baseline["pin"],
            "METADATA_ERASURE_REPLAY_REWROTE_PIN",
        )
    return (
        "LATEST_SYNTHETIC_ERASURE_JOURNAL_REPLAYED",
        "STALE_BACKUP_FENCED_WITHOUT_EXISTING_DELETION_JOB",
        "ERASURE_REPLAY_IDEMPOTENT_AND_RETENTION_PIN_UNCHANGED",
    )


def _run(evidence_path: Path | None) -> MetadataRestoreEvidence:
    drill_id = uuid4().hex
    path = native._evidence_path(
        evidence_path or Path(f"/private/tmp/cfa-metadata-restore-{drill_id}.json"), drill_id
    )
    fixture = native._DockerFixture(drill_id, time.monotonic() + 600)
    clients: list[S3Client] = []
    evidence: MetadataRestoreEvidence | None = None
    failure: str | None = None
    origin: dict[str, str | int] | None = None
    stage = "image-validation"
    try:
        silo_image, architecture, _ = native._image(fixture)
        pg_image, pg_architecture, _ = native._local_image(fixture, native.ARCHIVE_TOOL_IMAGE)
        _require(architecture == pg_architecture, "METADATA_IMAGE_ARCHITECTURE_MISMATCH")
        app_image = _application_image(fixture)
        with tempfile.TemporaryDirectory(prefix="cfa-metadata-restore-") as temporary:
            private = Path(temporary).resolve()
            private.chmod(0o700)
            stage = "approved-source-staging"
            source = private / "source"
            source.mkdir()
            source_sha = stage_source(source)
            journal_checks = synthetic_journal_checks(private)
            password = secrets.token_hex(24)
            purge_password = secrets.token_hex(24)
            environment = {
                "CFA_METADATA_RESTORE_ID": drill_id,
                "CFA_METADATA_ADMIN_URL": f"postgresql://conceptflowai:{password}@127.0.0.1:5432/conceptflowai",
                "CFA_METADATA_APP_URL": "postgresql://conceptflowai_app:conceptflowai-runtime-local@127.0.0.1:5432/conceptflowai",
                "CFA_METADATA_PURGE_URL": f"postgresql://conceptflowai_purge_operator:{purge_password}@127.0.0.1:5432/conceptflowai",
                "CFA_METADATA_STORAGE_ENDPOINT": "http://127.0.0.1:9000",
                "CFA_METADATA_BUCKET": "conceptflowai-test-" + drill_id,
                "MINIO_ROOT_USER": "cfa" + secrets.token_hex(10),
                "MINIO_ROOT_PASSWORD": secrets.token_urlsafe(40),
                "PYTHONPATH": "/proof/src",
                "PYTHONDONTWRITEBYTECODE": "1",
                "AWS_EC2_METADATA_DISABLED": "true",
                "NO_PROXY": "*",
            }
            source_pg_data = fixture.create("volume", "metadata-source-pg")
            source_silo_data = fixture.create("volume", "metadata-source-silo")
            archive = fixture.create("volume", "metadata-archives")
            target_pg_data = fixture.create("volume", "metadata-target-pg")
            target_silo_data = fixture.create("volume", "metadata-target-silo")
            stage = "synthetic-current-schema-seed"
            source_pg = _postgres(
                fixture, pg_image, "metadata-source-postgres", source_pg_data, archive, password
            )
            source_silo, original = _silo(
                fixture,
                silo_image,
                "metadata-source-objectstore",
                source_silo_data,
                source_pg,
                environment,
            )
            clients.append(original)
            stage = "synthetic-storage-iam-bootstrap"
            _bootstrap_silo(fixture, source_silo, private)
            stage = "synthetic-current-schema-seed"
            seed, _ = _application_helper(
                fixture, app_image, source_pg, source, environment, "seed"
            )
            fixture.command(
                [
                    "container",
                    "cp",
                    seed.identifier + ":/proof/" + BASELINE_NAME,
                    str(source / BASELINE_NAME),
                ]
            )
            baseline = _baseline(source / BASELINE_NAME)
            environment["CFA_METADATA_BASELINE_SHA256"] = hashlib.sha256(
                (source / BASELINE_NAME).read_bytes()
            ).hexdigest()
            versions, markers = native._versions(original, environment["CFA_METADATA_BUCKET"])
            _require(
                len(versions) == 3 and len(markers) == 1 and markers[0].is_latest,
                "METADATA_NATIVE_BASELINE_INVALID",
            )
            native._deleted(original, environment["CFA_METADATA_BUCKET"], markers[0])
            original.close()
            stage = "source-quiescence-and-logical-dump"
            fixture.stop(source_silo)
            snapshot_at = datetime.now(UTC)
            fixture.command(
                [
                    "container",
                    "exec",
                    source_pg.identifier,
                    "pg_dump",
                    "--username=conceptflowai",
                    "--dbname=conceptflowai",
                    "--format=custom",
                    "--no-password",
                    "--file=/archive/metadata.dump",
                ]
            )
            dump_sha, dump_size = _archive_details(fixture, source_pg)
            fixture.stop(source_pg)
            stage = "offline-native-capture"
            captured = native._helper(
                fixture,
                pg_image,
                "metadata-native-capture",
                [
                    *native._mount(source_silo_data, "/source", readonly=True),
                    *native._mount(archive, "/archive"),
                ],
                native._CAPTURE,
            )
            lines = captured.splitlines()
            _require(
                len(lines) == 2
                and re.fullmatch(r"[0-9a-f]{64}  /archive/native\.tar", lines[0])
                and lines[1].isdigit()
                and 0 < int(lines[1]) <= native._MAX_ARCHIVE_BYTES,
                "METADATA_NATIVE_ARCHIVE_INVALID",
            )
            native_sha, native_size = lines[0].split()[0], int(lines[1])
            image_ids = {
                "postgresql": pg_image,
                "objectstore": silo_image,
                "application": app_image,
            }
            manifest_sha = _manifest_fingerprint(
                baseline,
                str(UUID(drill_id)),
                image_ids,
                (dump_sha, dump_size),
                (native_sha, native_size),
                snapshot_at,
            )
            stage = "offline-native-extraction"
            native._helper(
                fixture,
                pg_image,
                "metadata-native-extract",
                [
                    *native._mount(archive, "/archive", readonly=True),
                    *native._mount(target_silo_data, "/restore"),
                ],
                native._RESTORE,
            )
            stage = "fresh-restore-cluster"
            target_pg = _postgres(
                fixture,
                pg_image,
                "metadata-target-postgres",
                target_pg_data,
                archive,
                password,
                readonly_archive=True,
            )
            _, restored = _silo(
                fixture,
                silo_image,
                "metadata-target-objectstore",
                target_silo_data,
                target_pg,
                environment,
            )
            clients.append(restored)
            _application_helper(fixture, app_image, target_pg, source, environment, "roles")
            stage = "postgresql-custom-restore"
            fixture.command(
                [
                    "container",
                    "exec",
                    target_pg.identifier,
                    "pg_restore",
                    "--username=conceptflowai",
                    "--dbname=conceptflowai",
                    "--exit-on-error",
                    "--single-transaction",
                    "/archive/metadata.dump",
                ]
            )
            _require(
                _archive_details(fixture, target_pg) == (dump_sha, dump_size),
                "METADATA_DUMP_CHANGED",
            )
            stage = "paused-restore-verification"
            _, result = _application_helper(
                fixture, app_image, target_pg, source, environment, "verify"
            )
            restored_versions, restored_markers = native._versions(
                restored, environment["CFA_METADATA_BUCKET"]
            )
            _require(
                restored_versions == versions and restored_markers == markers,
                "METADATA_NATIVE_VERSION_MISMATCH",
            )
            native._deleted(restored, environment["CFA_METADATA_BUCKET"], restored_markers[0])
            stage = "post-backup-erasure-journal-replay"
            environment["CFA_METADATA_REPLAY_SHA256"] = _replay_envelope(
                private, UUID(baseline["workspace"]), source / "metadata-erasure-replay.json"
            )
            _, replay = _application_helper(
                fixture, app_image, target_pg, source, environment, "replay"
            )
            evidence = MetadataRestoreEvidence(
                drill_id,
                PROFILE,
                baseline["migration_head"],
                source_sha,
                image_ids,
                dump_sha,
                dump_size,
                native_sha,
                native_size,
                baseline["counts"],
                baseline["publication"][2],
                versions,
                markers,
                (
                    *result["checks"],
                    *replay["checks"],
                    *journal_checks,
                    "SOURCE_SYNTHETIC_SERVICES_STOPPED_BEFORE_RESTORE",
                    "NATIVE_VERSION_CENSUS_AND_DELETE_MARKERS_PRESERVED",
                    "BACKUP_MANIFEST_SCHEMA_VALIDATED",
                ),
                backup_manifest_sha256=manifest_sha,
            )
    except (MetadataRestoreError, native.NativeRestoreError) as error:
        failure = error.code
        origin = _validated_origin(getattr(error, "origin", None)) or _error_origin(error)
    except (Exception, KeyboardInterrupt) as error:
        failure = "METADATA_RESTORE_PROOF_FAILED"
        origin = _error_origin(error)
    finally:
        for client in clients:
            client.close()
        cleaned = fixture.cleanup()
    if not cleaned:
        failure = "METADATA_RESOURCE_CLEANUP_INCOMPLETE"
    if failure is not None or evidence is None:
        code = failure or "METADATA_RESTORE_PROOF_FAILED"
        native._write_evidence(
            path,
            {
                "profile": PROFILE,
                "status": "failed",
                "drill_id": drill_id,
                "code": code,
                "stage": stage,
                "resources_removed": cleaned,
                "promotion_allowed": False,
                "origin": origin,
            },
        )
        raise MetadataRestoreError(
            code, drill_id, cleanup_complete=cleaned, origin=origin
        ) from None
    native._write_evidence(path, {"status": "passed", **evidence.as_dict()})
    return evidence


def run_metadata_restore(*, evidence_path: Path | None = None) -> MetadataRestoreEvidence:
    previous = logging.root.manager.disable
    logging.disable(max(previous, logging.CRITICAL))
    try:
        return _run(evidence_path)
    except native.NativeRestoreError as error:
        raise MetadataRestoreError(
            error.code, error.drill_id, cleanup_complete=error.cleanup_complete
        ) from None
    finally:
        logging.disable(previous)


def _fixture_phase(phase: str) -> int:
    previous = logging.root.manager.disable
    logging.disable(max(previous, logging.CRITICAL))
    try:
        _require(Path("/proof") == ROOT, "METADATA_FIXTURE_SOURCE_ROOT_INVALID")
        environment = dict(os.environ)
        validate_fixture_environment(environment)
        admin, app = _engines(environment)
        try:
            result: dict[str, Any] = {"status": "passed", "phase": phase}
            if phase == "seed":
                baseline = _seed(admin, app, environment)
                descriptor = os.open(
                    ROOT / BASELINE_NAME,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                )
                with os.fdopen(descriptor, "wb") as output:
                    output.write(_canonical(baseline))
            else:
                expected = environment.get("CFA_METADATA_BASELINE_SHA256", "")
                _require(
                    re.fullmatch(r"[0-9a-f]{64}", expected),
                    "METADATA_BASELINE_FINGERPRINT_REQUIRED",
                )
                baseline = _baseline(ROOT / BASELINE_NAME, expected)
                if phase == "roles":
                    _prepare_target(
                        admin, baseline, urlsplit(environment["CFA_METADATA_PURGE_URL"]).password
                    )
                elif phase == "verify":
                    result["checks"] = _verify_restored(admin, app, baseline, environment)
                elif phase == "replay":
                    result["checks"] = _verify_erasure_replay(admin, app, baseline, environment)
                else:
                    raise MetadataRestoreError("METADATA_FIXTURE_PHASE_INVALID")
        finally:
            app.dispose()
            admin.dispose()
    except Exception as error:
        code = error.code if isinstance(error, MetadataRestoreError) else "METADATA_FIXTURE_FAILED"
        sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
        if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
            code = "METADATA_FIXTURE_SQL_" + sqlstate
        result = {"status": "failed", "code": code, "phase": phase}
        result["origin"] = _error_origin(error)
    finally:
        logging.disable(previous)
    if Path("/proof") == ROOT:
        (ROOT / "metadata-phase-result.json").write_bytes(_canonical(result))
    print(json.dumps(result))
    return 0 if result["status"] == "passed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument(
        "--fixture-phase", choices=("seed", "roles", "verify", "replay"), help=argparse.SUPPRESS
    )
    arguments = parser.parse_args(argv)
    if arguments.fixture_phase:
        return _fixture_phase(arguments.fixture_phase)
    if not arguments.execute:
        print(
            json.dumps(
                {
                    "mode": "plan-only",
                    "profile": PROFILE,
                    "host_ports": [],
                    "project_volumes": False,
                    "docker_builds": False,
                    "promotion_allowed": False,
                    "remaining_gates": REMAINING_GATES,
                }
            )
        )
        return 0
    try:
        evidence = run_metadata_restore(evidence_path=arguments.evidence)
    except MetadataRestoreError as error:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "code": error.code,
                    "drill_id": error.drill_id,
                    "resources_removed": error.cleanup_complete,
                    "promotion_allowed": False,
                    "origin": error.origin,
                }
            )
        )
        return 1
    print(json.dumps({"status": "passed", **evidence.as_dict()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
