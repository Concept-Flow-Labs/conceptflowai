"""Bounded user intent and installed-code checks before recurring authority."""

from datetime import UTC, datetime, timedelta
from typing import Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.scheduling.recurrence import Recurrence, next_occurrences
from conceptflowai.scheduling.repository import (
    BindingRecord,
    BindingSpec,
    CollectionRecord,
    CollectionSpec,
    InputItemRecord,
    SchedulingInputError,
    SchedulingLimits,
    SchedulingNotFoundError,
    SchedulingRepository,
)
from conceptflowai.workflows.repository import WorkflowRepository
from conceptflowai.workflows.service import command_hash


class SchedulingServiceError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


class CollectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    name: str = Field(min_length=1, max_length=200)
    source_format: Literal["csv", "xlsx"] = "csv"
    required_columns: tuple[str, ...] = Field(default=(), max_length=200)
    sheet_name: str | None = Field(default=None, min_length=1, max_length=31)
    header_row: int = Field(default=1, ge=1, le=20)
    max_size_bytes: int = Field(default=26_214_400, ge=1, le=26_214_400)

    @field_validator("required_columns", mode="before")
    @classmethod
    def column_list(cls, value: object) -> tuple[object, ...]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("Use an array of column names")
        return tuple(value)

    @model_validator(mode="after")
    def source_policy(self) -> Self:
        if not self.name.strip():
            raise ValueError("Name the input collection")
        if self.source_format == "csv" and (self.sheet_name is not None or self.header_row != 1):
            raise ValueError("CSV uses its first-row header")
        if self.source_format == "xlsx" and self.sheet_name is None:
            raise ValueError("Choose the exact worksheet name")
        if len(set(self.required_columns)) != len(self.required_columns) or any(
            not column.strip() or len(column) > 200 for column in self.required_columns
        ):
            raise ValueError("Use distinct nonempty column names of at most200 characters")
        return self


class EnrollRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    artifact_id: UUID = Field(strict=False)


class BindingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    workflow_id: UUID = Field(strict=False)
    revision: int = Field(ge=1, le=2_147_483_647)
    execution_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    collection_id: UUID = Field(strict=False)
    collection_policy_version: int = Field(ge=1, le=2_147_483_647)
    recurrence: Recurrence


class ActivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    recurrence: Recurrence
    after: datetime = Field(default_factory=lambda: datetime.now(UTC))
    count: int = Field(default=5, ge=1, le=20)

    @field_validator("after", mode="before")
    @classmethod
    def utc_instant(cls, value: object) -> datetime:
        if isinstance(value, str) and len(value) <= 64:
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                raise ValueError("Use an aware UTC preview time") from None
        if not isinstance(value, datetime):
            raise ValueError("Use an aware UTC preview time")
        if value.utcoffset() != timedelta(0):
            raise ValueError("Use an aware UTC preview time")
        return value.astimezone(UTC)


class OccurrencePreview(BaseModel):
    scheduled_for: datetime
    local_time: str


class PreviewView(BaseModel):
    occurrences: list[OccurrencePreview]
    horizon: str = "1970–2100 UTC"
    gap_policy: Literal["skip"] = "skip"
    fold_policy: Literal["earlier"] = "earlier"
    misfire_grace_seconds: int


class SchedulingService:
    def __init__(
        self, settings: Settings, repository: SchedulingRepository, kernel: ExecutionKernel
    ) -> None:
        self.settings, self.repository, self.kernel = settings, repository, kernel
        self.workflows = WorkflowRepository(repository.engine)
        self.limits = SchedulingLimits(
            settings.scheduler_max_bindings_per_workspace,
            settings.input_collection_max_items,
            settings.scheduler_misfire_grace_seconds,
        )

    def _enabled(self) -> None:
        if not self.settings.schedules_enabled or not self.settings.report_nodes_enabled:
            raise SchedulingServiceError(
                "SCHEDULES_DISABLED", "Recurring reports are disabled for this deployment.", 503
            )

    def preview(self, request: PreviewRequest) -> PreviewView:
        return PreviewView(
            occurrences=[
                OccurrencePreview(
                    scheduled_for=instant,
                    local_time=instant.astimezone(
                        ZoneInfo(request.recurrence.timezone)
                    ).isoformat(),
                )
                for instant in next_occurrences(request.recurrence, request.after, request.count)
            ],
            misfire_grace_seconds=self.settings.scheduler_misfire_grace_seconds,
        )

    def create_collection(
        self, user_id: UUID, workspace_id: UUID, request: CollectionRequest, key: str
    ) -> CollectionRecord:
        self._enabled()
        if request.max_size_bytes > self.settings.upload_max_bytes:
            raise SchedulingInputError("COLLECTION_SIZE_LIMIT_INVALID")
        return self.repository.create_collection(
            user_id,
            workspace_id,
            CollectionSpec(**request.model_dump()),
            key,
            command_hash(request.model_dump(mode="json")),
            self.limits,
        )

    def enroll(
        self, user_id: UUID, collection_id: UUID, request: EnrollRequest, key: str
    ) -> InputItemRecord:
        self._enabled()
        return self.repository.attach_item(
            user_id,
            collection_id,
            request.artifact_id,
            key,
            command_hash(request.model_dump(mode="json")),
            self.limits,
        )

    def resume_collection(
        self, user_id: UUID, collection_id: UUID, version: int
    ) -> CollectionRecord:
        self._enabled()
        return self.repository.resume_collection(user_id, collection_id, version)

    def _verify_revision(
        self,
        user_id: UUID,
        workspace_id: UUID,
        workflow_id: UUID,
        revision: int,
        execution_hash: str,
    ) -> None:
        published = self.workflows.get_revision(user_id, workflow_id, revision)
        if published.workspace_id != workspace_id:
            raise SchedulingNotFoundError
        if published.execution_hash != execution_hash:
            raise SchedulingInputError("SCHEDULE_REVISION_CHANGED")
        self.kernel.verify_snapshot(
            published.definition,
            published.definition_hash,
            published.execution_hash,
            published.pinned_dependencies,
        )

    def create_binding(
        self, user_id: UUID, workspace_id: UUID, request: BindingRequest, key: str
    ) -> BindingRecord:
        self._enabled()
        self._verify_revision(
            user_id, workspace_id, request.workflow_id, request.revision, request.execution_hash
        )
        # Validate a first future slot before retaining authority, including horizon.
        next_occurrences(request.recurrence, datetime.now(UTC), 1)
        return self.repository.create_binding(
            user_id,
            workspace_id,
            BindingSpec(
                workflow_id=request.workflow_id,
                revision=request.revision,
                execution_hash=request.execution_hash,
                collection_id=request.collection_id,
                collection_policy_version=request.collection_policy_version,
                recurrence=request.recurrence.model_dump(mode="json"),
                run_timeout_seconds=self.settings.run_active_timeout_seconds,
                max_active_runs=self.settings.runtime_max_active_runs,
                max_artifact_bytes=self.settings.run_artifact_max_bytes,
                misfire_grace_seconds=self.settings.scheduler_misfire_grace_seconds,
            ),
            key,
            command_hash(request.model_dump(mode="json")),
            self.limits,
        )

    def activate(
        self, user_id: UUID, binding_id: UUID, version: int, request: ActivationRequest
    ) -> BindingRecord:
        self._enabled()
        binding = self.repository.get_binding(user_id, binding_id)
        self._verify_revision(
            user_id,
            binding.workspace_id,
            binding.workflow_id,
            binding.revision,
            binding.execution_hash,
        )
        return self.repository.activate_binding(user_id, binding_id, version, request.scope_hash)
