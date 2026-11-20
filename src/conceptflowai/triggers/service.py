"""Closed user commands for explicitly reviewed webhook and JSON timer authority."""

from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Engine

from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.repository import RuntimeCapacityError
from conceptflowai.runtime.service import RunAdmissionLimits
from conceptflowai.scheduling.recurrence import Recurrence
from conceptflowai.triggers.repository import (
    CreatedTrigger,
    JsonTriggerError,
    JsonTriggerRecord,
    JsonTriggerRepository,
    TriggerAdmission,
    TriggerSpec,
    trigger_request_hash,
)
from conceptflowai.workflows.lifecycle import WorkflowArchivedError


class CreateTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    name: str = Field(min_length=1, max_length=200, repr=False)
    kind: Literal["webhook", "timer"]
    revision: int = Field(ge=1, le=2_147_483_647)
    execution_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    inputs: dict[str, Any] = Field(default_factory=dict, repr=False)
    recurrence: Recurrence | None = None

    @model_validator(mode="after")
    def trigger_shape(self) -> "CreateTriggerRequest":
        if not self.name.strip() or any(ord(character) < 32 for character in self.name):
            raise ValueError("Use a nonempty single-line trigger name")
        if self.kind == "webhook" and (self.inputs or self.recurrence is not None):
            raise ValueError("Webhook inputs come only from its authenticated request")
        if self.kind == "timer" and self.recurrence is None:
            raise ValueError("A timer requires an explicit recurrence")
        return self


class ActivateTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _safe[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except KernelError:
        raise JsonTriggerError(
            "JSON_TRIGGER_INPUT_INVALID", "Resolve the published workflow or input blockers."
        ) from None
    except RuntimeCapacityError:
        raise JsonTriggerError(
            "JSON_TRIGGER_CAPACITY", "The active-run limit was reached.", 409
        ) from None
    except WorkflowArchivedError:
        raise JsonTriggerError(
            "WORKFLOW_ARCHIVED", "Restore the workflow before activating it.", 409
        ) from None


class JsonTriggerService:
    def __init__(self, settings: Settings, engine: Engine, kernel: ExecutionKernel) -> None:
        self.settings = settings
        self.repository = JsonTriggerRepository(
            engine,
            kernel,
            RunAdmissionLimits(
                settings.run_active_timeout_seconds,
                settings.runtime_max_active_runs,
                settings.run_artifact_max_bytes,
            ),
        )

    def _enabled(self, kind: str | None = None) -> None:
        if getattr(self.settings, "json_triggers_enabled", False) is not True:
            raise JsonTriggerError("JSON_TRIGGERS_DISABLED", "JSON triggers are disabled.", 503)
        if kind == "timer" and not self.settings.schedules_enabled:
            raise JsonTriggerError("JSON_TIMERS_DISABLED", "Scheduled admission is disabled.", 503)

    def create(
        self, user_id: UUID, workflow_id: UUID, request: CreateTriggerRequest, key: str
    ) -> CreatedTrigger:
        self._enabled(request.kind)
        spec = TriggerSpec(
            request.name,
            request.kind,
            request.revision,
            request.execution_hash,
            request.inputs,
            request.recurrence.model_dump(mode="json") if request.recurrence else None,
            self.repository.limits,
            self.settings.scheduler_misfire_grace_seconds,
        )
        request_hash = trigger_request_hash(request.model_dump(mode="json"))
        return _safe(lambda: self.repository.create(user_id, workflow_id, spec, key, request_hash))

    def transition(
        self,
        user_id: UUID,
        trigger_id: UUID,
        action: Literal["activate", "pause", "revoke"],
        version: int,
        key: str,
        scope_hash: str | None = None,
    ) -> JsonTriggerRecord:
        if action == "activate":
            current = self.repository.get(user_id, trigger_id)
            self._enabled(current.kind)
        return _safe(
            lambda: self.repository.transition(
                user_id, trigger_id, action, version, key, scope_hash
            )
        )

    def invoke(
        self, trigger_id: UUID, token: str, inputs: dict[str, Any], key: str
    ) -> TriggerAdmission:
        self._enabled("webhook")
        return _safe(lambda: self.repository.webhook(trigger_id, token, inputs, key))
