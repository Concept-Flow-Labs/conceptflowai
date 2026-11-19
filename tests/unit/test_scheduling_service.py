import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import KernelError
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
        report_nodes_enabled=enabled,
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
    with pytest.raises(SchedulingServiceError, match="SCHEDULES_DISABLED"):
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


def test_pinned_installation_is_verified_before_storing_schedule() -> None:
    actor, workspace_id, workflow_id = uuid4(), uuid4(), uuid4()
    repository, kernel = Mock(), Mock()
    service = SchedulingService(settings(enabled=True), repository, kernel)
    service.workflows = Mock()
    service.workflows.get_revision.return_value = SimpleNamespace(
        workspace_id=workspace_id,
        definition={},
        definition_hash="a" * 64,
        execution_hash="b" * 64,
        pinned_dependencies=[],
    )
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
    kernel.verify_snapshot.side_effect = KernelError("NODE_IMPLEMENTATION_CHANGED")
    with pytest.raises(KernelError) as caught:
        service.create_binding(actor, workspace_id, request, "fixture")
    assert caught.value.code == "NODE_IMPLEMENTATION_CHANGED"
    repository.create_binding.assert_not_called()
    kernel.verify_snapshot.side_effect = None
    service.create_binding(actor, workspace_id, request, "fixture")
    spec = repository.create_binding.call_args.args[2]
    assert spec.run_timeout_seconds == 1800 and spec.max_active_runs == 10
    assert spec.max_artifact_bytes == 104_857_600
    assert spec.recurrence == request.recurrence.model_dump(mode="json")


def test_scheduler_worker_disabled_flag_prevents_all_admission() -> None:
    from conceptflowai.config import SchedulerWorkerSettings
    from conceptflowai.scheduling.worker import SchedulerWorker

    configuration = SchedulerWorkerSettings(
        _env_file=None, scheduler_database_url="postgresql://fixture:fixture@localhost/fixture"
    )
    jobs = Mock()
    assert SchedulerWorker(configuration, jobs, Mock()).run_once() == 0
    jobs.due_bindings.assert_not_called()
    jobs.advance.assert_not_called()
