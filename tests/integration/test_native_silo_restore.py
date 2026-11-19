"""Opt-in synthetic native restore: no project data, accounts or database use."""

import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from conceptflowai.operations import restore_drill
from conceptflowai.operations.restore_drill import (
    ARCHIVE_TOOL_IMAGE,
    PROFILE,
    SILO_IMAGE,
    run_native_silo_restore,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("CFA_NATIVE_SILO_RESTORE") != "1",
        reason="Set CFA_NATIVE_SILO_RESTORE=1 for the isolated synthetic Docker drill.",
    ),
]


def test_original_native_versions_survive_isolated_offline_restore() -> None:
    path = Path(f"/private/tmp/cfa-native-silo-evidence-test-{uuid4().hex}.json")
    evidence = run_native_silo_restore(evidence_path=path)
    document = json.loads(path.read_bytes())
    assert document["status"] == "passed"
    assert document["profile"] == evidence.profile == PROFILE
    assert document["image_ref"] == SILO_IMAGE
    assert document["image_id"].startswith("sha256:")
    assert document["image_repo_digests"]
    assert document["archive_tool_image_ref"] == ARCHIVE_TOOL_IMAGE
    assert document["archive_tool_image_id"].startswith("sha256:")
    assert document["archive_tool_repo_digests"]
    assert evidence.archive_size_bytes > 0
    assert len(evidence.archive_sha256) == 64
    assert len(evidence.versions) == 3
    assert len(evidence.delete_markers) == 1
    assert len({version.version_id for version in evidence.versions}) == 3
    assert sum(version.is_latest for version in evidence.versions) == 1
    assert evidence.delete_markers[0].is_latest
    assert any(version.size_bytes > 500_000 for version in evidence.versions)
    assert all(version.content_type == "text/csv" for version in evidence.versions)
    assert all(version.metadata["drill"] == evidence.drill_id for version in evidence.versions)
    assert all(version.tags for version in evidence.versions)
    assert "ORIGINAL_VERSION_IDS_SIZE_SHA256_AND_ORDER" in evidence.checks
    assert "ARCHIVE_AND_EXTRACTED_TREE_COMPARED_OFFLINE" in evidence.checks
    assert "RPO_RTO_NOT_ESTABLISHED" in evidence.remaining_gates
    assert "DATABASE_RESTORE_NOT_TESTED" in evidence.remaining_gates
    assert evidence.resources_removed is True
    assert path.stat().st_mode & 0o777 == 0o600
    _assert_resources_removed(evidence.drill_id)


def _assert_resources_removed(drill_id: str) -> None:
    # Inspect only this fixture label; never list project configuration or secrets.
    for kind, field in [("container", ".ID"), ("volume", ".Name"), ("network", ".ID")]:
        arguments = ["docker", kind, "ls"]
        if kind == "container":
            arguments.append("--all")
        result = subprocess.run(
            [
                *arguments,
                "--filter",
                f"label=io.conceptflowai.native-restore-drill={drill_id}",
                "--format",
                "{{" + field + "}}",
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
        assert result.stdout.strip() == b""


def test_failed_extraction_reports_safe_failure_and_removes_fixture_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = Path(f"/private/tmp/cfa-native-silo-failure-test-{uuid4().hex}.json")
    # Test-only fault injection after a real synthetic source and offline archive.
    monkeypatch.setattr(restore_drill, "_RESTORE", "exit 23")
    with pytest.raises(restore_drill.NativeRestoreError) as failure:
        run_native_silo_restore(evidence_path=path)
    assert failure.value.cleanup_complete is True
    assert failure.value.code == "NATIVE_DOCKER_COMMAND_FAILED"
    document = json.loads(path.read_bytes())
    assert document["status"] == "failed"
    assert document["stage"] == "native-extraction"
    assert document["resources_removed"] is True
    _assert_resources_removed(failure.value.drill_id)
