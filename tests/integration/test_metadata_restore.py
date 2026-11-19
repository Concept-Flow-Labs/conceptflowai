"""Opt-in full synthetic recovery. Requires Docker, never a project DB/volume."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from conceptflowai.operations import metadata_restore as proof
from tests.integration.test_native_silo_restore import _assert_resources_removed

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("CFA_METADATA_RESTORE") != "1",
        reason="Set CFA_METADATA_RESTORE=1 only in a coordinated isolated Docker window.",
    ),
]


def test_current_metadata_and_original_native_versions_restore_paused() -> None:
    path = Path(f"/private/tmp/cfa-metadata-restore-test-{uuid4().hex}.json")
    evidence = proof.run_metadata_restore(evidence_path=path)
    result = json.loads(path.read_bytes())
    assert result["status"] == "passed"
    assert evidence.profile == proof.PROFILE
    assert evidence.database_archive_bytes > 0 and evidence.native_archive_bytes > 0
    assert len(evidence.database_archive_sha256) == len(evidence.native_archive_sha256) == 64
    assert len(evidence.backup_manifest_sha256) == 64
    assert evidence.table_counts["artifacts"] == 1
    assert evidence.table_counts["workflow_revisions"] == 1
    assert evidence.table_counts["runs"] == evidence.table_counts["artifact_references"] == 1
    assert (
        evidence.table_counts["schedule_bindings"]
        == evidence.table_counts["source_connections"]
        == 1
    )
    assert len(evidence.versions) == 3 and len(evidence.delete_markers) == 1
    assert "TENANT_RLS_AND_SCOPED_DOWNLOAD_DENIAL" in evidence.checks
    assert "PUBLICATION_HASHES_CODE_PINS_AND_IMMUTABILITY_PRESERVED" in evidence.checks
    assert "RETENTION_PIN_UNCHANGED" in evidence.checks
    assert "QUEUED_RUN_UNEXECUTED_NO_DISPATCH" in evidence.checks
    assert "STALE_AND_TRUNCATED_JOURNALS_REJECTED" in evidence.checks
    assert "LATEST_SYNTHETIC_ERASURE_JOURNAL_REPLAYED" in evidence.checks
    assert "ERASURE_REPLAY_IDEMPOTENT_AND_RETENTION_PIN_UNCHANGED" in evidence.checks
    assert evidence.recovery_mode == "paused-no-dispatchers"
    assert evidence.promotion_allowed is False
    assert (
        "LATEST_EXTERNAL_ERASURE_AND_REVOCATION_JOURNALS_MUST_BE_REPLAYED"
        in evidence.remaining_gates
    )
    assert evidence.resources_removed is True
    assert path.stat().st_mode & 0o777 == 0o600
    _assert_resources_removed(evidence.drill_id)
