from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from conceptflowai.artifacts.storage import S3Storage
from conceptflowai.operations.purge_storage import PurgeStorageError, WorkspacePurgeStorage


def fixture() -> tuple[WorkspacePurgeStorage, Mock]:
    storage = Mock(spec=S3Storage)
    storage.endpoint_url, storage.region, storage.bucket = (
        "http://localhost:9000",
        "us-east-1",
        "synthetic",
    )
    storage._client = Mock()
    return WorkspacePurgeStorage(storage), storage._client


def test_all_versions_markers_and_noncanonical_orphan_suffix_are_explicitly_scoped() -> None:
    store, client = fixture()
    workspace = uuid4()
    key = f"artifacts/{workspace}/legacy/orphan"
    page = {
        "Versions": [{"Key": key, "VersionId": "old"}, {"Key": key, "VersionId": "null"}],
        "DeleteMarkers": [{"Key": key, "VersionId": "marker"}],
    }
    client.list_object_versions.side_effect = [page, page, {}]
    plan = store.snapshot(workspace, lambda: True)
    assert len(plan.versions) == 3 and len(plan.inventory_hash) == 64
    assert "legacy/orphan" not in repr(plan)
    assert store.delete(plan, lambda: True) == 3
    assert client.delete_object.call_count == 3
    assert {call.kwargs["VersionId"] for call in client.delete_object.call_args_list} == {
        "old",
        "null",
        "marker",
    }
    assert all(call.kwargs["Key"] == key for call in client.delete_object.call_args_list)


@pytest.mark.parametrize("suffix", ["../other", "-foreign/asset", ""])
def test_foreign_prefix_response_cannot_become_delete_authority(suffix: str) -> None:
    store, client = fixture()
    workspace = uuid4()
    client.list_object_versions.return_value = {
        "Versions": [{"Key": f"artifacts/{workspace}{suffix}", "VersionId": "v1"}]
    }
    with pytest.raises(PurgeStorageError, match="PURGE_OBJECT_SCOPE_INVALID"):
        store.snapshot(workspace, lambda: True)
    client.delete_object.assert_not_called()


def test_changed_inventory_requires_new_plan_before_any_delete() -> None:
    store, client = fixture()
    workspace = uuid4()
    client.list_object_versions.side_effect = [
        {},
        {"Versions": [{"Key": f"artifacts/{workspace}/new", "VersionId": "v1"}]},
    ]
    plan = store.snapshot(workspace, lambda: True)
    with pytest.raises(PurgeStorageError, match="PURGE_OBJECT_PLAN_CHANGED"):
        store.delete(plan, lambda: True)
    client.delete_object.assert_not_called()


def test_native_cursor_is_fully_consumed_before_deleting_its_anchor() -> None:
    store, client = fixture()
    workspace = uuid4()
    first = {"Key": f"artifacts/{workspace}/one", "VersionId": "v1"}
    second = {"Key": f"artifacts/{workspace}/two", "VersionId": "v2"}
    client.list_object_versions.side_effect = [
        {
            "Versions": [first],
            "IsTruncated": True,
            "NextKeyMarker": first["Key"] + "[opaque]",
            "NextVersionIdMarker": "v1",
        },
        {"Versions": [second]},
    ]
    plan = store.snapshot(workspace, lambda: True)
    assert len(plan.versions) == 2
    assert (
        client.list_object_versions.call_args_list[1].kwargs["KeyMarker"]
        == first["Key"] + "[opaque]"
    )
    client.delete_object.assert_not_called()


def test_revoked_or_unavailable_checkpoint_stops_before_storage_io() -> None:
    store, client = fixture()
    with pytest.raises(PurgeStorageError, match="PURGE_AUTHORIZATION_LOST"):
        store.snapshot(uuid4(), lambda: False)
    with pytest.raises(PurgeStorageError, match="PURGE_AUTHORIZATION_UNAVAILABLE"):
        store.snapshot(uuid4(), Mock(side_effect=RuntimeError("private secret")))
    client.list_object_versions.assert_not_called()


def test_late_object_does_not_produce_empty_completion_proof() -> None:
    store, client = fixture()
    workspace = uuid4()
    client.list_object_versions.side_effect = [
        {},
        {},
        {"Versions": [{"Key": f"artifacts/{workspace}/late", "VersionId": "v1"}]},
    ]
    plan = store.snapshot(workspace, lambda: True)
    with pytest.raises(PurgeStorageError, match="PURGE_OBJECTS_REMAIN"):
        store.delete(plan, lambda: True)


@pytest.mark.parametrize("operation", ["snapshot", "delete"])
def test_slow_authority_checkpoint_cannot_dispatch_storage_io_after_deadline(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    import conceptflowai.operations.purge_storage as module

    store, client = fixture()
    workspace = uuid4()
    client.list_object_versions.return_value = {
        "Versions": [{"Key": f"artifacts/{workspace}/one", "VersionId": "v1"}]
    }
    plan = store.snapshot(workspace, lambda: True)
    client.reset_mock()
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def slow_checkpoint() -> bool:
        clock.now = 31.0
        return True

    with pytest.raises(PurgeStorageError, match="PURGE_STORAGE_DEADLINE"):
        if operation == "snapshot":
            store.snapshot(workspace, slow_checkpoint)
        else:
            with patch.object(store, "snapshot", return_value=plan):
                store.delete(plan, slow_checkpoint)
    client.list_object_versions.assert_not_called()
    client.delete_object.assert_not_called()
