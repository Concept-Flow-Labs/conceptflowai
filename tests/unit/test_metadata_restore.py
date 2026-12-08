"""Offline restore-proof safety gates; these tests never invoke Docker or a DB."""

import hashlib
import io
import json
import logging
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import Engine

from conceptflowai.operations import metadata_restore as proof
from conceptflowai.operations import restore_drill as native


def environment() -> dict[str, str]:
    return {
        "CFA_METADATA_RESTORE_ID": "a" * 32,
        "CFA_METADATA_ADMIN_URL": "postgresql://conceptflowai:synthetic@127.0.0.1:5432/conceptflowai",
        "CFA_METADATA_APP_URL": "postgresql://conceptflowai_app:synthetic@127.0.0.1:5432/conceptflowai",
        "CFA_METADATA_PURGE_URL": "postgresql://conceptflowai_purge_operator:synthetic@127.0.0.1:5432/conceptflowai",
        "CFA_METADATA_STORAGE_ENDPOINT": "http://127.0.0.1:9000",
        "CFA_METADATA_BUCKET": "conceptflowai-test-" + "a" * 32,
        "PYTHONPATH": "/proof/src",
    }


def test_plan_is_offline_and_never_allows_promotion(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Docker must not be called by plan mode")

    monkeypatch.setattr(proof, "run_metadata_restore", forbidden)
    assert proof.main([]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "plan-only" and result["host_ports"] == []
    assert result["docker_builds"] is False and result["project_volumes"] is False
    assert result["promotion_allowed"] is False
    assert any("JOURNALS_MUST_BE_REPLAYED" in gate for gate in result["remaining_gates"])


def test_silo_bootstrap_gives_each_iam_operation_its_own_docker_command(tmp_path: Path) -> None:
    fixture = Mock(spec=native._DockerFixture)
    container = native._Resource("container", "isolated-silo", "source", "owned-id")
    proof._bootstrap_silo(fixture, container, tmp_path)

    calls = fixture.command.call_args_list
    copy, alias, *operations = [call.args[0] for call in calls]
    assert copy[:2] == ["container", "cp"]
    assert all(call.kwargs == {"timeout": proof.SILO_IAM_STEP_TIMEOUT} for call in calls[1:])
    assert alias[:5] == ["container", "exec", "owned-id", "/bin/sh", "-ec"]
    assert "http://127.0.0.1:9000" in alias[5]
    assert all(
        args[:5] == ["container", "exec", "owned-id", "mcli", "admin"] for args in operations
    )
    assert [args[5:8] for args in operations] == [
        ["policy", "create", "proof"],
        ["user", "add", "proof"],
        ["policy", "attach", "proof"],
    ] * 2
    for role, command in zip(("api", "worker"), operations[::3], strict=True):
        assert command[8:] == [f"proof-{role}", f"/proof-bootstrap/{role}-policy.json"]


def test_synthetic_journal_requires_independent_latest_watermark(tmp_path: Path) -> None:
    assert proof.synthetic_journal_checks(tmp_path) == (
        "INDEPENDENT_JOURNAL_WATERMARK_VERIFIED",
        "STALE_AND_TRUNCATED_JOURNALS_REJECTED",
    )
    assert (tmp_path / "journal.key").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "journal").stat().st_mode & 0o777 == 0o700


def test_replay_attestation_comes_from_verified_post_backup_journal(tmp_path: Path) -> None:
    workspace = uuid4()
    path = tmp_path / "receipt.json"
    digest = proof._replay_envelope(tmp_path, workspace, path)
    document = proof._baseline(path, digest)
    assert document["event"]["workspace_id"] == str(workspace)
    assert document["watermark"]["sequence"] == 1
    assert document["watermark"]["head_hash"] == document["entry_hash"]
    assert set(document) == {"event", "watermark", "entry_hash", "key_id"}
    assert "independent.key" not in path.read_text()
    assert (tmp_path / "latest-replay-journal/independent.key").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "key,value",
    [
        ("CFA_METADATA_RESTORE_ID", "not-an-id"),
        (
            "CFA_METADATA_ADMIN_URL",
            "postgresql://conceptflowai:fixture@localhost:55432/conceptflowai",
        ),
        ("CFA_METADATA_APP_URL", "postgresql://conceptflowai:fixture@127.0.0.1:5432/conceptflowai"),
        ("CFA_METADATA_STORAGE_ENDPOINT", "http://objectstore:9000"),
        ("CFA_METADATA_BUCKET", "conceptflowai-dev"),
        ("PYTHONPATH", "/app/src"),
    ],
)
def test_fixture_rejects_development_or_wrong_identity_endpoints(key: str, value: str) -> None:
    with pytest.raises(proof.MetadataRestoreError):
        proof.validate_fixture_environment(environment() | {key: value})


def test_fixture_requires_no_docker_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "exists", lambda path: True)
    with pytest.raises(proof.MetadataRestoreError, match="ISOLATION"):
        proof.validate_fixture_environment(environment())


def test_baseline_is_bound_to_independently_supplied_digest(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text('{"counts":{"artifacts":1}}')
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    assert proof._baseline(path, expected)["counts"] == {"artifacts": 1}
    path.write_text('{"counts":{"artifacts":0}}')
    with pytest.raises(proof.MetadataRestoreError, match="CHANGED"):
        proof._baseline(path, expected)
    linked = tmp_path / "linked.json"
    linked.symlink_to(path)
    with pytest.raises(proof.MetadataRestoreError, match="INVALID"):
        proof._baseline(linked)


def test_paired_archive_manifest_uses_existing_backup_schema() -> None:
    baseline = {
        "migration_head": "0013_notifications",
        "object_key": f"artifacts/{uuid4()}/{uuid4()}",
        "object_version": str(uuid4()),
        "artifact_sha256": "a" * 64,
    }
    fingerprint = proof._manifest_fingerprint(
        baseline,
        str(uuid4()),
        {
            component: "sha256:" + "b" * 64
            for component in ("postgresql", "objectstore", "application")
        },
        ("c" * 64, 1024),
        ("d" * 64, 2048),
        datetime.now(UTC),
    )
    assert len(fingerprint) == 64


def test_approved_source_staging_rejects_symlinks_and_environment_files(tmp_path: Path) -> None:
    root = tmp_path / "root"
    for name in (
        "alembic.ini",
        "infra/compose/initdb/010-roles.sql",
        "packages/node-manifests/manifests.json",
        "packages/workflow-schema/workflow.schema.json",
        "src/conceptflowai/example.py",
        "migrations/example.py",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic")
    secret = root / ".env.private"
    secret.write_text("never-copy")
    destination = tmp_path / "staged"
    digest = proof.stage_source(destination, root=root)
    assert len(digest) == 64 and not (destination / ".env.private").exists()
    (root / "src/linked.py").symlink_to(secret)
    with pytest.raises(proof.MetadataRestoreError, match="SYMLINK"):
        proof.stage_source(tmp_path / "second", root=root)
    (root / "src/linked.py").unlink()
    (root / "src/.env.private").write_text("never-copy")
    with pytest.raises(proof.MetadataRestoreError, match="NOT_ALLOWED"):
        proof.stage_source(tmp_path / "third", root=root)


@pytest.mark.parametrize(
    "change",
    [
        {"rolname": 'conceptflowai_x"; DROP ROLE conceptflowai_app; --'},
        {"rolsuper": True},
        {"rolbypassrls": True},
        {"rolcreatedb": True},
        {"rolcreaterole": True},
        {"rolinherit": True},
        {"rolreplication": True},
    ],
)
def test_target_never_recreates_privileged_or_untrusted_roles(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    role = {
        "rolname": "conceptflowai_app",
        "rolcanlogin": True,
        "rolsuper": False,
        "rolbypassrls": False,
        "rolcreatedb": False,
        "rolcreaterole": False,
        "rolreplication": False,
        "rolinherit": False,
    } | change
    admin = MagicMock(spec=Engine)
    monkeypatch.setattr(proof, "_fresh_cluster", lambda value: None)
    with pytest.raises(proof.MetadataRestoreError, match="ROLES_INVALID"):
        proof._prepare_target(admin, {"roles": [role]})
    admin.begin.return_value.__enter__.return_value.execute.assert_not_called()


def test_isolation_rejects_ports_or_foreign_volumes() -> None:
    fixture = Mock(spec=native._DockerFixture)
    resource = native._Resource("container", "fresh", "fresh", "a" * 64)
    fixture.owned.return_value = True
    fixture.inspect.side_effect = ["none", '{"5432/tcp":[] }']
    with pytest.raises(proof.MetadataRestoreError, match="NETWORK"):
        proof._isolation(fixture, resource, "none", set())
    fixture.inspect.side_effect = ["none", "null", '[{"Type":"volume","Name":"development"}]']
    with pytest.raises(proof.MetadataRestoreError, match="VOLUME"):
        proof._isolation(fixture, resource, "none", {"fresh"})


def test_helper_mode_cannot_run_against_host_services(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = Mock(side_effect=AssertionError("No database access is authorized"))
    monkeypatch.setattr(proof, "_engines", engines)
    assert proof.main(["--fixture-phase", "seed"]) == 1
    assert json.loads(capsys.readouterr().out)["code"] == "METADATA_FIXTURE_SOURCE_ROOT_INVALID"
    engines.assert_not_called()


def test_failed_proof_exports_only_safe_codes_and_cleans_own_fixture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / "evidence.json"
    monkeypatch.setattr(native, "_evidence_path", lambda *args: path)
    monkeypatch.setattr(native, "_image", Mock(side_effect=RuntimeError("password=never-export")))
    cleanup = Mock(return_value=True)
    monkeypatch.setattr(native._DockerFixture, "cleanup", cleanup)
    previous = logging.root.manager.disable
    with pytest.raises(proof.MetadataRestoreError) as failure:
        proof.run_metadata_restore(evidence_path=path)
    assert failure.value.code == "METADATA_RESTORE_PROOF_FAILED"
    assert failure.value.cleanup_complete is True
    assert logging.root.manager.disable == previous
    result = json.loads(path.read_bytes())
    assert result["promotion_allowed"] is False and result["resources_removed"] is True
    assert "never-export" not in path.read_text()
    assert result["origin"] == {
        "basename": "metadata_restore.py",
        "function": "_run",
        "line": result["origin"]["line"],
        "type": "RuntimeError",
    }
    assert type(result["origin"]["line"]) is int
    cleanup.assert_called_once()


def test_child_and_host_preserve_only_safe_failure_origin(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    private = "postgresql://fixture:never-export@127.0.0.1/private /private/secret.env"
    admin, app = MagicMock(spec=Engine), MagicMock(spec=Engine)
    admin.begin.return_value.__enter__.return_value.execute.side_effect = RuntimeError(private)
    role = {
        "rolname": "conceptflowai_app",
        "rolcanlogin": True,
        "rolsuper": False,
        "rolbypassrls": False,
        "rolcreatedb": False,
        "rolcreaterole": False,
        "rolreplication": False,
        "rolinherit": False,
    }
    monkeypatch.setattr(proof, "ROOT", Path("/proof"))
    monkeypatch.setattr(proof, "validate_fixture_environment", lambda value: None)
    monkeypatch.setattr(proof, "_engines", lambda value: (admin, app))
    monkeypatch.setattr(proof, "_fresh_cluster", lambda value: None)
    monkeypatch.setattr(proof, "_baseline", lambda *args: {"roles": [role]})
    for key, value in environment().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CFA_METADATA_BASELINE_SHA256", "f" * 64)
    writes = Mock(return_value=0)
    monkeypatch.setattr(Path, "write_bytes", writes)
    assert proof._fixture_phase("roles") == 1
    output = capsys.readouterr().out
    result = json.loads(output)
    assert "never-export" not in output and "/private/" not in output and "postgresql" not in output
    assert result["origin"]["basename"] == "metadata_restore.py"
    assert result["origin"]["function"] == "_prepare_target"
    assert result["origin"]["type"] == "RuntimeError"
    assert set(result["origin"]) == {"basename", "function", "line", "type"}
    assert json.loads(writes.call_args.args[0]) == result
    fixture = Mock(spec=native._DockerFixture)
    fixture.container.return_value = native._Resource("container", "helper", "helper", "a" * 64)
    fixture.state.side_effect = [{"Running": False}, {"ExitCode": 1}]
    monkeypatch.setattr(proof, "_isolation", lambda *args: None)
    monkeypatch.setattr(proof, "_baseline", lambda *args: result)
    monkeypatch.setattr(proof, "_application_archive", lambda *args: b"synthetic-archive")
    with pytest.raises(proof.MetadataRestoreError) as rejected:
        proof._application_helper(
            fixture,
            "image",
            native._Resource("container", "pg", "pg", "b" * 64),
            Path("/source"),
            {},
            "roles",
        )
    assert rejected.value.origin == result["origin"]
    assert private not in str(rejected.value)


@pytest.mark.parametrize(
    "update",
    [
        {"basename": "/private/secret.env"},
        {"function": "never-export-private-token"},
        {"type": "SecretExceptionName"},
        {"line": True},
        {"message": "postgresql://private"},
        {"function": []},
        {"type": []},
    ],
)
def test_helper_failure_origin_rejects_arbitrary_context(update: dict[str, Any]) -> None:
    origin = {
        "basename": "metadata_restore.py",
        "function": "_prepare_target",
        "line": 1,
        "type": "RuntimeError",
    }
    assert proof._validated_origin(origin | update) is None


def test_helper_tar_handoff_normalizes_private_ownership_without_dac_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    (source / "src/conceptflowai").mkdir(parents=True)
    (source / "src/conceptflowai/example.py").write_text("# public fixture code\n")
    for name in (proof.BASELINE_NAME, "metadata-erasure-replay.json"):
        path = source / name
        path.write_text('{"synthetic_private":true}')
        path.chmod(0o600)
    first = proof._application_archive(source)
    assert first == proof._application_archive(source)
    with tarfile.open(fileobj=io.BytesIO(first), mode="r:") as archive:
        for member in archive.getmembers():
            assert member.uid == member.gid == 10001
            assert member.uname == member.gname == "" and member.mtime == 0
            assert member.name == "proof" or member.name.startswith("proof/")
            assert member.isdir() or member.isfile()
            if member.isdir():
                assert member.mode == 0o700
        for name in (proof.BASELINE_NAME, "metadata-erasure-replay.json"):
            member = archive.getmember("proof/" + name)
            assert member.mode == 0o600
            content = archive.extractfile(member)
            assert content is not None and content.read() == (source / name).read_bytes()
        assert archive.getmember("proof/src/conceptflowai/example.py").mode == 0o644
    fixture = Mock(spec=native._DockerFixture)
    fixture.container.return_value = native._Resource("container", "helper", "helper", "a" * 64)
    fixture.state.side_effect = [{"Running": False}, {"ExitCode": 0}]
    monkeypatch.setattr(proof, "_isolation", lambda *args: None)
    monkeypatch.setattr(proof, "_baseline", lambda *args: {"status": "passed"})
    proof._application_helper(
        fixture, "image", native._Resource("container", "pg", "pg", "b" * 64), source, {}, "roles"
    )
    arguments = fixture.container.call_args.args[2]
    assert "--user=10001:10001" in arguments
    assert not any(
        "DAC_OVERRIDE" in value or "FOWNER" in value or "cap-add" in value for value in arguments
    )
    fixture.raw_command.assert_called_once_with(
        ["container", "cp", "-", "a" * 64 + ":/"], input_data=first
    )
    assert all(
        (source / name).stat().st_mode & 0o777 == 0o600
        for name in (proof.BASELINE_NAME, "metadata-erasure-replay.json")
    )


def test_helper_tar_rejects_secret_files_and_symlinks(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / ".env").write_text("must never enter helper")
    with pytest.raises(proof.MetadataRestoreError, match="FILE_NOT_ALLOWED"):
        proof._application_archive(source)
    (source / ".env").unlink()
    (source / proof.BASELINE_NAME).symlink_to(tmp_path / "outside")
    with pytest.raises(proof.MetadataRestoreError, match="SYMLINK"):
        proof._application_archive(source)


def test_publication_catalog_fingerprint_includes_enabled_trigger_and_function() -> None:
    admin = MagicMock(spec=Engine)
    row = {
        "enabled": "O",
        "trigger_definition": "CREATE TRIGGER fixture",
        "function_definition": "CREATE FUNCTION immutable_fixture",
    }
    result = (
        admin.connect.return_value.__enter__.return_value.execute.return_value.mappings.return_value
    )
    result.one_or_none.return_value = row
    first = proof._publication_guard_hash(admin)
    result.one_or_none.return_value = row | {
        "function_definition": "CREATE FUNCTION changed_fixture"
    }
    assert proof._publication_guard_hash(admin) != first
    for value in (None, row | {"enabled": "D"}, row | {"enabled": "R"}):
        result.one_or_none.return_value = value
        with pytest.raises(proof.MetadataRestoreError, match="GUARD_MISSING"):
            proof._publication_guard_hash(admin)


@pytest.mark.parametrize("name", ["Sales report", "Synthetic restore mutation"])
def test_immutability_probe_changes_a_copy_under_application_actor(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    from sqlalchemy.exc import DBAPIError

    from conceptflowai import db

    class Denial(Exception):
        sqlstate = "42501"

    app = MagicMock(spec=Engine)
    context = MagicMock()
    context.__exit__.return_value = False
    session = context.__enter__.return_value
    session.execute.side_effect = DBAPIError(None, None, Denial())
    factory = Mock(return_value=context)
    monkeypatch.setattr(db, "transaction", factory)
    definition = {"name": name, "nodes": [{"id": "one", "config": {"name": "original"}}]}
    before = json.dumps(definition, sort_keys=True)
    owner, publication = uuid4(), uuid4()
    proof._check_publication_immutable(app, owner, publication, definition)
    factory.assert_called_once_with(app, owner)
    attempted = session.execute.call_args.args[0].compile().params["definition"]
    assert attempted != definition and attempted["name"] != definition["name"]
    assert (
        attempted["nodes"] == definition["nodes"] and attempted["nodes"] is not definition["nodes"]
    )
    assert json.dumps(definition, sort_keys=True) == before
    assert context.__exit__.call_args.args[0] is DBAPIError


def test_missing_immutability_guard_forces_rollback_instead_of_committing_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conceptflowai import db

    context = MagicMock()
    context.__exit__.return_value = False
    monkeypatch.setattr(db, "transaction", Mock(return_value=context))
    with pytest.raises(proof.MetadataRestoreError, match="IMMUTABILITY_GUARD_MISSING"):
        proof._check_publication_immutable(
            MagicMock(spec=Engine), uuid4(), uuid4(), {"name": "Original"}
        )
    assert context.__exit__.call_args.args[0] is proof.MetadataRestoreError


def test_unrelated_database_error_does_not_prove_immutability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import DBAPIError

    from conceptflowai import db

    class WrongFailure(Exception):
        sqlstate = "23514"

    context = MagicMock()
    context.__exit__.return_value = False
    context.__enter__.return_value.execute.side_effect = DBAPIError(None, None, WrongFailure())
    monkeypatch.setattr(db, "transaction", Mock(return_value=context))
    with pytest.raises(proof.MetadataRestoreError, match="REJECTION_MISMATCH"):
        proof._check_publication_immutable(
            MagicMock(spec=Engine), uuid4(), uuid4(), {"name": "Original"}
        )
