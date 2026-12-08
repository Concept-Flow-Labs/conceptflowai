"""Local backup checks never turn declarations into recovery guarantees."""

import copy
import hashlib
import json
import logging
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.operations import backup
from conceptflowai.operations import restore_drill as drill
from conceptflowai.operations.backup import BackupError, check_backup, load_manifest, main

NOW = datetime(2026, 11, 19, 12, tzinfo=UTC)


@pytest.fixture
def manifest_document(tmp_path: Path) -> dict[str, Any]:
    archives = []
    for kind, path in [
        ("postgresql-custom", "database.dump"),
        ("silo-native-volume", "native.tar"),
    ]:
        content = b"synthetic backup fixture " + kind.encode()
        (tmp_path / path).write_bytes(content)
        archives.append(
            {
                "kind": kind,
                "relative_path": path,
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "externally_encrypted": False,
                "key_reference_id": None,
            }
        )
    return {
        "format_version": "conceptflowai-backup-v1",
        "backup_id": str(uuid4()),
        "deployment_id": str(uuid4()),
        "snapshot_at": "2026-11-19T11:55:00Z",
        "completed_at": "2026-11-19T11:56:00Z",
        "migration_head": "0010_scheduling_inputs",
        "images": [
            {"component": component, "image_ref": image, "sha256": "a" * 64}
            for component, image in [
                ("application", "conceptflowai:0.1.0"),
                ("postgresql", "postgres:17.12-bookworm"),
                ("objectstore", "pgsty/silo:RELEASE.2026-11-12T00-00-00Z"),
            ]
        ],
        "archives": archives,
        "required_artifacts": [
            {
                "key": f"artifacts/{uuid4()}/{uuid4()}",
                "version_id": str(uuid4()),
                "sha256": "b" * 64,
                "size_bytes": 123,
            }
        ],
        "required_artifact_count": 1,
        "required_inventory_complete": True,
        "storage_quiesced": True,
        "key_references": [],
    }


def _write(tmp_path: Path, document: dict[str, Any]) -> Path:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_hashes_are_checked_without_claiming_recovery(
    tmp_path: Path, manifest_document: dict[str, Any]
) -> None:
    path = _write(tmp_path, manifest_document)
    before = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
    report = check_backup(path, now=NOW)
    assert report.status == "incomplete"
    assert report.local_integrity_passed is True
    assert report.archive_count == 2
    assert report.required_artifact_count == 1
    assert report.snapshot_age_seconds == 300
    assert report.external_encryption == "not-declared-for-all-archives"
    assert report.key_availability == "not-checked"
    assert "DATABASE_RESTORE_NOT_VERIFIED" in report.gates
    assert "RETAINED_ARTIFACT_RETRIEVAL_NOT_VERIFIED" in report.gates
    assert "OLD_DEPLOYMENT_FENCE_NOT_VERIFIED" in report.gates
    assert "BACKUP_STALE" not in report.gates
    assert {file.name: file.read_bytes() for file in tmp_path.iterdir()} == before
    # Inventory contents and local paths never appear in the safe summary.
    output = json.dumps(report.as_dict())
    assert manifest_document["required_artifacts"][0]["key"] not in output
    assert str(tmp_path) not in output


def test_key_references_are_declarations_not_key_recovery(
    tmp_path: Path, manifest_document: dict[str, Any]
) -> None:
    reference_id = str(uuid4())
    manifest_document["key_references"] = [
        {"reference_id": reference_id, "version": "v1", "purpose": "archive-decryption"}
    ]
    for archive in manifest_document["archives"]:
        archive["externally_encrypted"] = True
        archive["key_reference_id"] = reference_id
    report = check_backup(_write(tmp_path, manifest_document), now=NOW)
    assert report.external_encryption == "declared-unverified"
    assert report.key_availability == "not-checked"
    assert "EXTERNAL_ENCRYPTION_NOT_VERIFIED" in report.gates
    assert "KEY_RECOVERY_NOT_VERIFIED" in report.gates


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("format_version", "conceptflowai-backup-v2"),
        ("backup_id", "https://private.invalid/token"),
        ("backup_id", "A" * 36),
        ("deployment_id", "user:password@host"),
        ("snapshot_at", "2026-11-19T11:55:00"),
        ("snapshot_at", "2026-11-19T11:55:00+01:00"),
        ("snapshot_at", "1969-12-31T23:59:59Z"),
        ("snapshot_at", "2026-11-19T11:57:00Z"),
        ("migration_head", "../migration"),
        ("migration_head", "https://private.invalid"),
        ("required_artifact_count", 2),
        ("required_artifact_count", True),
        ("required_inventory_complete", "true"),
        ("storage_quiesced", 1),
        ("password", "private credential must never be printed"),
        ("endpoint", "https://user:password@private.invalid"),
    ],
)
def test_manifest_is_strict_and_errors_do_not_echo_input(
    tmp_path: Path, manifest_document: dict[str, Any], field: str, value: object
) -> None:
    manifest_document[field] = value
    with pytest.raises(BackupError) as failure:
        load_manifest(_write(tmp_path, manifest_document))
    assert failure.value.code == "BACKUP_MANIFEST_INVALID"
    assert str(value) not in str(failure.value)
    assert failure.value.__cause__ is None


@pytest.mark.parametrize(
    "path",
    [
        "../database.dump",
        "/database.dump",
        "./database.dump",
        "nested/../database.dump",
        "nested//database.dump",
        "nested\\database.dump",
        "https://private.invalid/archive",
        "database.dump?token=private",
        "database%2fdump",
        ".env",
        "a/" * 8 + "file",
    ],
)
def test_archive_paths_are_local_canonical_and_bounded(
    tmp_path: Path, manifest_document: dict[str, Any], path: str
) -> None:
    manifest_document["archives"][0]["relative_path"] = path
    with pytest.raises(BackupError, match="BACKUP_MANIFEST_INVALID"):
        load_manifest(_write(tmp_path, manifest_document))


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("archives", "size_bytes", 0),
        ("archives", "size_bytes", True),
        ("archives", "size_bytes", backup.MAX_ARCHIVE_BYTES + 1),
        ("archives", "sha256", "A" * 64),
        ("archives", "sha256", "https://private.invalid"),
        ("archives", "key_reference_id", str(uuid4())),
        ("images", "image_ref", "postgres:latest"),
        ("images", "image_ref", "postgres"),
        ("images", "image_ref", "https://registry.invalid/image:1"),
        ("images", "image_ref", "user:password@registry/image:1"),
        ("required_artifacts", "key", f"artifacts/{uuid4()}/../other"),
        ("required_artifacts", "key", f"artifacts/{uuid4()}/{str(uuid4()).upper()}"),
        ("required_artifacts", "version_id", "null"),
        ("required_artifacts", "version_id", "https://private.invalid/version"),
        ("required_artifacts", "version_id", "//private.invalid/version"),
        ("required_artifacts", "version_id", "v\n1"),
        ("required_artifacts", "size_bytes", backup.MAX_ARTIFACT_BYTES + 1),
    ],
)
def test_nested_values_are_validated(
    tmp_path: Path,
    manifest_document: dict[str, Any],
    section: str,
    field: str,
    value: object,
) -> None:
    manifest_document[section][0][field] = value
    with pytest.raises(BackupError, match="BACKUP_MANIFEST_INVALID"):
        load_manifest(_write(tmp_path, manifest_document))


@pytest.mark.parametrize("section", ["images", "archives", "required_artifacts"])
def test_duplicate_inventory_components_are_rejected(
    tmp_path: Path, manifest_document: dict[str, Any], section: str
) -> None:
    manifest_document[section].append(copy.deepcopy(manifest_document[section][0]))
    if section == "required_artifacts":
        manifest_document["required_artifact_count"] += 1
    with pytest.raises(BackupError, match="BACKUP_MANIFEST_INVALID"):
        load_manifest(_write(tmp_path, manifest_document))


def test_excessive_inventory_is_rejected(tmp_path: Path, manifest_document: dict[str, Any]) -> None:
    manifest_document["required_artifacts"] *= backup.MAX_ARTIFACTS + 1
    manifest_document["required_artifact_count"] = backup.MAX_ARTIFACTS + 1
    with pytest.raises(BackupError):
        load_manifest(_write(tmp_path, manifest_document))


@pytest.mark.parametrize("payload", [b'{"a":1,"a":2}', b'{"a":NaN}', b"\xff", b"{" * 1200])
def test_invalid_wire_json_is_bounded_and_safe(tmp_path: Path, payload: bytes) -> None:
    path = tmp_path / "manifest.json"
    path.write_bytes(payload)
    with pytest.raises(BackupError):
        load_manifest(path)


def test_manifest_size_limit_precedes_parsing(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    with path.open("wb") as file:
        file.truncate(backup.MAX_MANIFEST_BYTES + 1)
    with pytest.raises(BackupError, match="BACKUP_MANIFEST_LIMIT"):
        load_manifest(path)


def test_nested_duplicate_key_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    path.write_text('{"private":{"a":1,"a":2}}')
    with pytest.raises(BackupError, match="BACKUP_DUPLICATE_JSON_KEY"):
        load_manifest(path)


@pytest.mark.parametrize("attack", ["manifest", "archive", "directory", "root", "hardlink"])
def test_symlinks_and_aliases_are_not_followed(
    tmp_path: Path, manifest_document: dict[str, Any], attack: str
) -> None:
    path = _write(tmp_path, manifest_document)
    archive = tmp_path / "database.dump"
    if attack == "manifest":
        moved = tmp_path / "real.json"
        path.rename(moved)
        path.symlink_to(moved)
    elif attack == "archive":
        moved = tmp_path / "real.dump"
        archive.rename(moved)
        archive.symlink_to(moved)
    elif attack == "directory":
        real = tmp_path / "real"
        real.mkdir()
        archive.rename(real / archive.name)
        (tmp_path / "alias").symlink_to(real, target_is_directory=True)
        manifest_document["archives"][0]["relative_path"] = "alias/database.dump"
        path = _write(tmp_path, manifest_document)
    elif attack == "root":
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        path = alias / path.name
    else:
        os.link(archive, tmp_path / "alias.dump")
    with pytest.raises(BackupError):
        check_backup(path, now=NOW)


def test_parent_traversal_is_rejected(tmp_path: Path, manifest_document: dict[str, Any]) -> None:
    path = _write(tmp_path, manifest_document)
    nested = tmp_path / "nested"
    nested.mkdir()
    with pytest.raises(BackupError, match="BACKUP_PATH_UNSAFE"):
        check_backup(nested / ".." / path.name, now=NOW)


@pytest.mark.parametrize("change", ["missing", "size", "digest", "directory", "fifo"])
def test_bad_archive_fails_without_reading_unbounded_special_files(
    tmp_path: Path, manifest_document: dict[str, Any], change: str
) -> None:
    path = _write(tmp_path, manifest_document)
    archive = tmp_path / "database.dump"
    old = archive.read_bytes()
    archive.unlink()
    if change == "size":
        archive.write_bytes(old + b"x")
    elif change == "digest":
        archive.write_bytes(b"x" * len(old))
    elif change == "directory":
        archive.mkdir()
    elif change == "fifo":
        os.mkfifo(archive)
    with pytest.raises(BackupError):
        check_backup(path, now=NOW)


def test_stale_and_partial_are_explicit_gates(
    tmp_path: Path, manifest_document: dict[str, Any]
) -> None:
    manifest_document["required_inventory_complete"] = False
    manifest_document["storage_quiesced"] = False
    manifest_document["images"].pop()
    manifest_document["archives"].pop()
    report = check_backup(_write(tmp_path, manifest_document), now=NOW, max_age_seconds=299)
    assert {
        "BACKUP_STALE",
        "REQUIRED_INVENTORY_DECLARED_INCOMPLETE",
        "STORAGE_NOT_DECLARED_QUIESCED",
        "ARCHIVE_SET_INCOMPLETE",
        "IMAGE_SET_INCOMPLETE",
    } <= set(report.gates)


def test_future_backup_is_rejected(tmp_path: Path, manifest_document: dict[str, Any]) -> None:
    with pytest.raises(BackupError, match="BACKUP_TIMESTAMP_FUTURE"):
        check_backup(_write(tmp_path, manifest_document), now=NOW - timedelta(hours=1))


@pytest.mark.parametrize(
    "options",
    [
        {"now": datetime(2026, 11, 19)},
        {"max_age_seconds": 0},
        {"max_age_seconds": True},
        {"max_age_seconds": 2_592_001},
        {"timeout_seconds": 0},
        {"timeout_seconds": 301},
        {"timeout_seconds": 1.1},
    ],
)
def test_check_limits_are_strict(
    tmp_path: Path, manifest_document: dict[str, Any], options: dict[str, Any]
) -> None:
    with pytest.raises(BackupError):
        check_backup(_write(tmp_path, manifest_document), **options)


def test_check_deadline_is_enforced(
    tmp_path: Path, manifest_document: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter([0.0, 61.0])
    monkeypatch.setattr(backup, "monotonic", lambda: next(clock))
    with pytest.raises(BackupError, match="BACKUP_CHECK_TIMEOUT"):
        check_backup(_write(tmp_path, manifest_document), now=NOW)


def test_registry_digest_reference_is_supported_and_must_match(
    tmp_path: Path, manifest_document: dict[str, Any]
) -> None:
    manifest_document["images"][0]["image_ref"] = "conceptflowai@sha256:" + "a" * 64
    assert load_manifest(_write(tmp_path, manifest_document)).images[0].sha256 == "a" * 64
    manifest_document["images"][0]["sha256"] = "b" * 64
    with pytest.raises(BackupError, match="BACKUP_MANIFEST_INVALID"):
        load_manifest(_write(tmp_path, manifest_document))


def test_archive_changed_during_hashing_is_rejected(
    tmp_path: Path, manifest_document: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path, manifest_document)
    original = os.read
    reads = 0

    def modified_read(descriptor: int, size: int) -> bytes:
        nonlocal reads
        data = original(descriptor, size)
        reads += 1
        if reads == 2:
            (tmp_path / "database.dump").write_bytes(b"x" * len(data))
        return data

    monkeypatch.setattr(os, "read", modified_read)
    with pytest.raises(BackupError, match="BACKUP_FILE_CHANGED"):
        check_backup(path, now=NOW)


def test_native_drill_rejects_evidence_overwrite_and_other_locations(tmp_path: Path) -> None:
    with pytest.raises(drill.NativeRestoreError, match="NATIVE_EVIDENCE_PATH_UNSAFE"):
        drill.run_native_silo_restore(evidence_path=tmp_path / "evidence.json")


def test_native_cleanup_never_removes_resources_without_matching_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = drill._DockerFixture(uuid4().hex, monotonic() + 60)
    resource = drill._Resource(
        "volume", f"cfa-restore-{fixture.drill_id}-source-data", "source-data"
    )
    fixture.resources.append(resource)
    calls: list[list[str]] = []

    def command(self: Any, arguments: list[str], **_: Any) -> str:
        calls.append(arguments)
        if arguments[1] == "ls":
            return resource.name
        return json.dumps({"io.conceptflowai.native-restore-drill": "someone-else"})

    monkeypatch.setattr(drill._DockerFixture, "command", command)
    assert fixture.cleanup() is False
    assert not any("rm" in call for call in calls)


def test_native_cleanup_does_not_claim_success_if_docker_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = drill._DockerFixture(uuid4().hex, monotonic() + 60)
    fixture.resources.append(drill._Resource("volume", "fixture-owned-name", "source-data"))

    def unavailable(*_: Any, **__: Any) -> str:
        raise drill.NativeRestoreError("NATIVE_DOCKER_UNAVAILABLE")

    monkeypatch.setattr(drill._DockerFixture, "command", unavailable)
    assert fixture.cleanup() is False


@pytest.mark.parametrize(("cleanup", "expected"), [(False, 30.0), (True, 20.0)])
def test_native_docker_command_timeout_respects_fixture_deadlines(
    monkeypatch: pytest.MonkeyPatch, cleanup: bool, expected: float
) -> None:
    fixture = drill._DockerFixture(uuid4().hex, deadline=130, cleanup_deadline=160)
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)

    def run(arguments: list[str], *, timeout: float, **_: Any) -> None:
        assert timeout == expected
        raise subprocess.TimeoutExpired(arguments, timeout)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(drill.NativeRestoreError, match="NATIVE_DOCKER_COMMAND_TIMEOUT"):
        fixture.command(["container", "exec", "fixture"], timeout=60, cleanup=cleanup)


def test_native_fixture_secrets_are_not_command_arguments_or_ambient_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNRELATED_PRIVATE_TOKEN", "must-not-inherit")
    fixture = drill._DockerFixture(uuid4().hex, monotonic() + 60)
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(arguments: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((arguments, options))
        return subprocess.CompletedProcess(arguments, 0, b"ok", b"")

    monkeypatch.setattr(subprocess, "run", run)
    secret = "synthetic-fixture-private-password"
    assert (
        fixture.command(
            ["container", "create", "--env=MINIO_ROOT_PASSWORD"],
            environment={"MINIO_ROOT_PASSWORD": secret},
        )
        == "ok"
    )
    arguments, options = calls[0]
    assert secret not in repr(arguments)
    assert options["env"]["MINIO_ROOT_PASSWORD"] == secret
    assert "UNRELATED_PRIVATE_TOKEN" not in options["env"]
    assert "UNRELATED_PRIVATE_TOKEN" not in repr(fixture)


def test_native_s3_relay_uses_stdin_and_preserves_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from botocore.awsrequest import AWSRequest

    fixture = drill._DockerFixture(uuid4().hex, monotonic() + 60)
    resource = drill._Resource("container", "fixture", "source", "f" * 64)
    calls: list[tuple[list[str], bytes]] = []

    def raw(self: Any, arguments: list[str], *, input_data: bytes) -> bytes:
        calls.append((arguments, input_data))
        return b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n1\n2\n"

    monkeypatch.setattr(drill._DockerFixture, "raw_command", raw)
    request = AWSRequest(
        method="PUT",
        url="http://127.0.0.1:9000/synthetic-bucket/key",
        data=b"a\nb\n",
        headers={"Authorization": "synthetic-private-signature"},
    ).prepare()
    response = drill._DockerLoopbackSession(fixture, resource).send(request)
    assert response.status_code == 200
    assert response.content == b"1\n2\n"
    arguments, config = calls[0]
    assert "synthetic-private-signature" not in repr(arguments)
    assert b"synthetic-private-signature" in config
    assert b'data-binary = "a\\nb\\n"' in config
    assert b'proxy = ""' in config
    assert b"location" not in config


@pytest.mark.parametrize("url", ["https://outside.invalid/", "http://127.0.0.1:8000/", "file:///x"])
def test_native_s3_relay_rejects_other_endpoints(url: str) -> None:
    from botocore.awsrequest import AWSRequest

    fixture = drill._DockerFixture(uuid4().hex, monotonic() + 60)
    resource = drill._Resource("container", "fixture", "source", "f" * 64)
    with pytest.raises(drill.NativeRestoreError, match="NATIVE_HTTP_ENDPOINT_INVALID"):
        drill._DockerLoopbackSession(fixture, resource).send(
            AWSRequest(method="GET", url=url).prepare()
        )


def test_native_failure_is_safe_and_sdk_diagnostic_policy_is_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents: list[dict[str, Any]] = []

    def failed_image(_: Any) -> Any:
        assert logging.root.manager.disable >= logging.CRITICAL
        raise ValueError("private-provider-body-and-credential")

    def write(_: Path, document: dict[str, Any]) -> None:
        documents.append(document)

    previous = logging.root.manager.disable
    monkeypatch.setattr(drill, "_image", failed_image)
    monkeypatch.setattr(drill, "_write_evidence", write)
    with pytest.raises(drill.NativeRestoreError) as failure:
        drill.run_native_silo_restore()
    assert failure.value.code == "NATIVE_DRILL_FAILED"
    assert failure.value.cleanup_complete is True
    assert "private-provider" not in str(failure.value) + json.dumps(documents)
    assert logging.root.manager.disable == previous


def test_cli_reports_safe_failure_and_explicit_incomplete(
    tmp_path: Path, manifest_document: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest_document["snapshot_at"] = "1970-01-01T00:00:00Z"
    manifest_document["completed_at"] = "1970-01-01T00:00:01Z"
    path = _write(tmp_path, manifest_document)
    assert main([str(path)]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "incomplete"
    assert output["local_integrity_passed"] is True
    path.write_text('{"password":"do not disclose private credential"}')
    assert main([str(path)]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"status": "failed", "code": "BACKUP_MANIFEST_INVALID"}
    assert "credential" not in output.out + output.err
