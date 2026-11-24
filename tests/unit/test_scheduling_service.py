import json
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.config import Settings
from conceptflowai.scheduling.service import (
    BindingRequest,
    CollectionRequest,
    PreviewRequest,
    SchedulingService,
    SchedulingServiceError,
)


def settings(*, enabled: bool = False) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql://fixture:fixture@localhost/fixture",
        redis_url="redis://localhost:6379/0",
        json_triggers_enabled=enabled,
        python_nodes_enabled=enabled,
        sandbox_image_digest="sha256:" + "a" * 64 if enabled else None,
        sandbox_socket_path="/fixture/runner.sock" if enabled else None,
        artifacts_enabled=enabled,
        schedules_enabled=enabled,
        object_store_endpoint="http://localhost:9000",
        object_store_bucket="private-fixture",
        object_store_access_key="fixture",
        object_store_secret_key="fixture",
    )


@pytest.mark.parametrize(
    "change",
    [
        {"name": " "},
        {"source_format": "pdf"},
        {"sheet_name": "Sales"},
        {"header_row": 2},
        {"source_format": "xlsx"},
        {"source_format": "xlsx", "sheet_name": "x" * 32},
        {"source_format": "xlsx", "sheet_name": "Sales", "header_row": True},
        {"required_columns": ["region", "region"]},
        {"required_columns": [""]},
        {"required_columns": ["x" * 201]},
        {"max_size_bytes": 26_214_401},
        {"arbitrary_endpoint": "https://private.invalid"},
    ],
)
def test_collection_policy_rejects_ambiguous_or_unbounded_inputs(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CollectionRequest.model_validate_json(json.dumps({"name": "Sales", **change}))


def test_disabled_collection_admission_does_no_repository_work() -> None:
    repository, kernel = Mock(), Mock()
    service = SchedulingService(settings(), repository, kernel)
    with pytest.raises(SchedulingServiceError, match="INPUT_COLLECTIONS_DISABLED"):
        service.create_collection(uuid4(), uuid4(), CollectionRequest(name="Sales"), "fixture")
    repository.create_collection.assert_not_called()
    kernel.verify_snapshot.assert_not_called()


def test_http_json_decoding_preserves_strict_column_elements() -> None:
    result = CollectionRequest.model_validate({"name": "Sales", "required_columns": ["region"]})
    assert result.required_columns == ("region",)
    with pytest.raises(ValidationError):
        CollectionRequest.model_validate({"name": "Sales", "required_columns": [1]})


def test_preview_uses_explicit_zone_and_earlier_dst_fold() -> None:
    service = SchedulingService(settings(), Mock(), Mock())
    request = PreviewRequest.model_validate_json(
        json.dumps(
            {
                "recurrence": {"kind": "daily", "timezone": "Europe/Berlin", "local_time": "02:30"},
                "after": "2026-10-24T23:59:00Z",
                "count": 2,
            }
        )
    )
    result = service.preview(request)
    assert result.occurrences[0].scheduled_for == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert result.occurrences[0].local_time.endswith("+02:00")
    assert result.occurrences[1].scheduled_for == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)
    assert result.fold_policy == "earlier" and result.gap_policy == "skip"


def test_retired_schedule_rejects_creation_before_repository_access() -> None:
    actor, workspace_id, workflow_id = uuid4(), uuid4(), uuid4()
    repository, kernel = Mock(), Mock()
    service = SchedulingService(settings(enabled=True), repository, kernel)
    request = BindingRequest.model_validate_json(
        json.dumps(
            {
                "workflow_id": str(workflow_id),
                "revision": 1,
                "execution_hash": "b" * 64,
                "collection_id": str(uuid4()),
                "collection_policy_version": 1,
                "recurrence": {"kind": "daily", "timezone": "UTC", "local_time": "10:00"},
            }
        )
    )
    with pytest.raises(SchedulingServiceError) as caught:
        service.create_binding(actor, workspace_id, request, "fixture")
    assert caught.value.code == "REPORT_SCHEDULES_RETIRED"
    repository.create_binding.assert_not_called()
    kernel.verify_snapshot.assert_not_called()
