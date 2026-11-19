"""Only fresh synthetic buckets: exact versions/markers and foreign-prefix retention."""

import os
import re
from uuid import uuid4

import pytest

from conceptflowai.operations.purge_storage import WorkspacePurgeStorage
from tests.integration.test_object_storage import ObjectFixture
from tests.integration.test_object_storage import objects as objects

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None,
        reason="Physical purge proof is limited to disposable isolated test storage.",
    ),
]


def test_workspace_purge_removes_all_old_versions_and_markers_but_keeps_foreign_bytes(
    objects: ObjectFixture,
) -> None:
    workspace, foreign = uuid4(), uuid4()
    key, foreign_key = f"artifacts/{workspace}/legacy/orphan", f"artifacts/{foreign}/keep"
    for content in (b"old", b"new"):
        objects.admin.put_object(Bucket=objects.bucket, Key=key, Body=content)
    objects.admin.delete_object(Bucket=objects.bucket, Key=key)
    kept = objects.admin.put_object(Bucket=objects.bucket, Key=foreign_key, Body=b"retained")
    store = WorkspacePurgeStorage(objects.worker)
    plan = store.snapshot(workspace, lambda: True)
    assert len(plan.versions) == 3 and sum(item.is_delete_marker for item in plan.versions) == 1
    assert store.delete(plan, lambda: True) == 3
    assert store.snapshot(workspace, lambda: True).versions == ()
    reply = objects.admin.get_object(
        Bucket=objects.bucket, Key=foreign_key, VersionId=kept["VersionId"]
    )
    try:
        assert reply["Body"].read() == b"retained"
    finally:
        reply["Body"].close()
