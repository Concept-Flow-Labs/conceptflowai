"""Closed trigger intent, immutable scope and safe disabled-mode behavior."""

import copy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from conceptflowai.config import SchedulerWorkerSettings, Settings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.repository import RuntimeCapacityError
from conceptflowai.runtime.service import RunAdmissionLimits
from conceptflowai.scheduling.recurrence import Recurrence
from conceptflowai.triggers import repository as persistence
from conceptflowai.triggers import worker
from conceptflowai.triggers.models import JsonTrigger, JsonTriggerCommand
from conceptflowai.triggers.repository import CreatedTrigger, JsonTriggerError, TriggerSpec
from conceptflowai.triggers.service import CreateTriggerRequest, JsonTriggerService, _safe
from conceptflowai.workflows.documents import canonical_hash, publication_snapshot
from conceptflowai.workflows.lifecycle import WorkflowArchivedError
from conceptflowai.workflows.models import WorkflowRevision
from tests.unit.test_python_function_workflow import IMAGE, definition


def rule() -> dict[str, Any]:
    return {
        "kind": "interval",
        "timezone": "UTC",
        "interval_minutes": 5,
        "anchor": "2030-01-01T00:00:00Z",
    }


def trigger_row(kind: str = "webhook") -> JsonTrigger:
    now = datetime(2030, 1, 1, tzinfo=UTC)
    row = JsonTrigger(
        id=uuid4(),
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        workflow_id=uuid4(),
        revision=1,
        name="private trigger name",
        kind=kind,
        definition_hash="a" * 64,
        execution_hash="b" * 64,
        input_schema_hash="c" * 64,
        inputs={},
        recurrence=rule() if kind == "timer" else None,
        token_hash="d" * 64 if kind == "webhook" else None,
        state="DRAFT",
        state_version=1,
        next_due_at=None,
        authorized_at=None,
        error_code=None,
        run_timeout_seconds=60,
        max_active_runs=2,
        max_artifact_bytes=1024,
        misfire_grace_seconds=300,
        idempotency_key="create",
        request_hash="e" * 64,
        created_at=now,
        updated_at=now,
    )
    row.scope_hash = canonical_hash(persistence._scope(row))
    return row


def service(*, enabled: bool = True, schedules: bool = True) -> tuple[JsonTriggerService, Mock]:
    settings = cast(
        Settings,
        SimpleNamespace(
            json_triggers_enabled=enabled,
            schedules_enabled=schedules,
            run_active_timeout_seconds=1800,
            runtime_max_active_runs=10,
            run_artifact_max_bytes=104_857_600,
            scheduler_misfire_grace_seconds=900,
        ),
    )
    instance = JsonTriggerService(settings, cast(Engine, Mock()), cast(ExecutionKernel, Mock()))
    repository = Mock()
    repository.limits = RunAdmissionLimits()
    instance.repository = repository
    return instance, repository


@pytest.mark.parametrize("kind", ["webhook", "timer"])
def test_closed_create_commands_require_explicit_pins_and_kind(kind: str) -> None:
    request = CreateTriggerRequest.model_validate(
        {
            "name": "Trigger",
            "kind": kind,
            "revision": 1,
            "execution_hash": "a" * 64,
            **({"recurrence": rule(), "inputs": {"text": "private"}} if kind == "timer" else {}),
        }
    )
    assert request.kind == kind
    assert "private" not in repr(request)


@pytest.mark.parametrize(
    "updates",
    [
        {"kind": "other"},
        {"revision": True},
        {"revision": 0},
        {"execution_hash": "bad"},
        {"unknown": True},
        {"inputs": {"x": 1}},
        {"recurrence": rule()},
        {"name": "  "},
        {"name": "bad\x00name"},
        {"kind": "timer"},
    ],
)
def test_create_rejects_ambiguous_or_unsupported_authority(updates: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CreateTriggerRequest.model_validate(
            {
                "name": "Trigger",
                "kind": "webhook",
                "revision": 1,
                "execution_hash": "a" * 64,
                **updates,
            }
        )


def test_service_create_pins_configured_bounds_without_admitting_a_run() -> None:
    instance, repository = service()
    request = CreateTriggerRequest(
        name="Timer",
        kind="timer",
        revision=1,
        execution_hash="a" * 64,
        recurrence=Recurrence.model_validate(rule()),
    )
    user, workflow = uuid4(), uuid4()
    instance.create(user, workflow, request, "create")
    args = repository.create.call_args.args
    assert args[:2] == (user, workflow)
    assert isinstance(args[2], TriggerSpec)
    assert args[2].limits.max_active_runs == 10 and args[2].misfire_grace_seconds == 900
    assert args[3] == "create" and len(args[4]) == 64
    repository.webhook.assert_not_called()


@pytest.mark.parametrize("action", ["create", "activate", "invoke"])
def test_disabled_configuration_blocks_new_automatic_authority(action: str) -> None:
    instance, repository = service(enabled=False)
    repository.get.return_value = persistence._record(trigger_row())
    with pytest.raises(JsonTriggerError, match="JSON_TRIGGERS_DISABLED"):
        if action == "create":
            instance.create(
                uuid4(),
                uuid4(),
                CreateTriggerRequest(
                    name="Hook", kind="webhook", revision=1, execution_hash="a" * 64
                ),
                "key",
            )
        elif action == "activate":
            instance.transition(uuid4(), uuid4(), "activate", 1, "key", "a" * 64)
        else:
            instance.invoke(uuid4(), "a" * 43, {}, "key")
    repository.create.assert_not_called()
    repository.transition.assert_not_called()
    repository.webhook.assert_not_called()


def test_disabled_feature_still_allows_owner_pause_and_revoke() -> None:
    instance, repository = service(enabled=False)
    instance.transition(uuid4(), uuid4(), "pause", 1, "pause")
    instance.transition(uuid4(), uuid4(), "revoke", 2, "revoke")
    assert repository.transition.call_count == 2


def test_timers_require_both_feature_flags_but_webhooks_do_not_require_schedules() -> None:
    instance, repository = service(schedules=False)
    with pytest.raises(JsonTriggerError, match="JSON_TIMERS_DISABLED"):
        instance.create(
            uuid4(),
            uuid4(),
            CreateTriggerRequest(
                name="Timer",
                kind="timer",
                revision=1,
                execution_hash="a" * 64,
                recurrence=Recurrence.model_validate(rule()),
            ),
            "create",
        )
    instance.create(
        uuid4(),
        uuid4(),
        CreateTriggerRequest(name="Hook", kind="webhook", revision=1, execution_hash="a" * 64),
        "create",
    )
    assert repository.create.call_count == 1


@pytest.mark.parametrize(
    "error,code",
    [
        (KernelError("PRIVATE_SENTINEL"), "JSON_TRIGGER_INPUT_INVALID"),
        (RuntimeCapacityError(), "JSON_TRIGGER_CAPACITY"),
        (WorkflowArchivedError(), "WORKFLOW_ARCHIVED"),
    ],
)
def test_errors_have_fixed_public_classifications(error: Exception, code: str) -> None:
    def fail() -> None:
        raise error

    with pytest.raises(JsonTriggerError) as captured:
        _safe(fail)
    assert captured.value.code == code and "PRIVATE_SENTINEL" not in captured.value.message


def test_scope_pins_inputs_and_credentials_but_not_cursor_or_state() -> None:
    row = trigger_row("timer")
    before = canonical_hash(persistence._scope(row))
    row.state, row.state_version, row.next_due_at = "ACTIVE", 2, datetime.now(UTC)
    assert canonical_hash(persistence._scope(row)) == before
    row.inputs = {"private": "changed"}
    assert canonical_hash(persistence._scope(row)) != before


def test_private_token_and_inputs_do_not_enter_record_repr_or_mutation_receipts() -> None:
    row = trigger_row()
    row.inputs = {"private": "not in repr"}
    result = CreatedTrigger(persistence._record(row), "one-time-private-token")
    assert "one-time-private-token" not in repr(result)
    assert "not in repr" not in repr(result)
    assert "token_hash" not in result.trigger.__dataclass_fields__
    assert set(persistence._metadata(row)) == {
        "state",
        "state_version",
        "next_due_at",
        "authorized_at",
        "error_code",
        "updated_at",
    }


def test_mutation_replay_restores_original_state_metadata_without_token() -> None:
    row = trigger_row()
    saved = copy.deepcopy(persistence._metadata(row))
    row.state, row.state_version = "REVOKED", 3
    replay = persistence._replayed_record(row, JsonTriggerCommand(result=saved))
    assert replay.state == "DRAFT" and replay.state_version == 1
    assert replay.scope_hash == row.scope_hash


def test_profile_rejects_report_nodes_even_if_a_kernel_would_accept() -> None:
    kernel = Mock()
    revision = WorkflowRevision(
        definition={"nodes": [{"type": "file.read_csv", "type_version": "1.0.0"}]}
    )
    with pytest.raises(JsonTriggerError, match="JSON_TRIGGER_PROFILE_UNSUPPORTED"):
        persistence._check_revision(revision, kernel)
    kernel.verify_snapshot.assert_not_called()


def test_real_snapshot_preflight_refuses_unapproved_source_and_changed_sandbox_pins() -> None:
    kernel = installed_kernel(python_image_digest=IMAGE, include_reports=False)
    snapshot = publication_snapshot(definition(), 1, kernel.installed_implementations())
    published = WorkflowRevision(
        definition=copy.deepcopy(snapshot.definition),
        definition_hash=snapshot.definition_hash,
        execution_hash=snapshot.execution_hash,
        pinned_dependencies=snapshot.pinned_dependencies,
    )
    persistence._check_revision(published, kernel)
    changed_kernel = installed_kernel(
        python_image_digest="sha256:" + "2" * 64, include_reports=False
    )
    with pytest.raises(JsonTriggerError, match="JSON_TRIGGER_PINS_UNAVAILABLE"):
        persistence._check_revision(published, changed_kernel)
    published.definition["nodes"][0]["config"]["approved_source_hash"] = ""
    with pytest.raises(JsonTriggerError, match="JSON_TRIGGER_PINS_UNAVAILABLE"):
        persistence._check_revision(published, kernel)


@pytest.mark.parametrize("token", ["", "short", "a" * 42, "a" * 44, "!" * 43])
def test_malformed_webhook_tokens_are_rejected_before_any_database_access(token: str) -> None:
    engine = Mock()
    repository = persistence.JsonTriggerRepository(engine, Mock())
    with pytest.raises(JsonTriggerError, match="JSON_TRIGGER_UNAUTHORIZED"):
        repository.webhook(uuid4(), token, {}, "request")
    engine.connect.assert_not_called()


def test_configured_bounds_only_narrow_reviewed_limits() -> None:
    row = trigger_row()
    assert persistence._limits(row, RunAdmissionLimits(30, 1, 512)) == RunAdmissionLimits(
        30, 1, 512
    )
    assert persistence._limits(row, RunAdmissionLimits()) == RunAdmissionLimits(60, 2, 1024)


@pytest.mark.parametrize("value", ["bad\x00text", "\ud800", float("nan"), float("inf")])
def test_unsafe_json_hash_inputs_are_classified_without_echoing_values(value: Any) -> None:
    with pytest.raises(JsonTriggerError, match="JSON_TRIGGER_INPUT_INVALID"):
        persistence.trigger_request_hash({"value": value})


@pytest.mark.parametrize("json_enabled,schedules", [(False, True), (True, False), (False, False)])
def test_disabled_timer_worker_does_not_open_database(json_enabled: bool, schedules: bool) -> None:
    settings = cast(
        SchedulerWorkerSettings,
        SimpleNamespace(json_triggers_enabled=json_enabled, schedules_enabled=schedules),
    )
    engine = Mock()
    assert worker.process_due_json_triggers(settings, engine, Mock()) == 0
    engine.connect.assert_not_called()
