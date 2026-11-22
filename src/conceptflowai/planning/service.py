"""Authenticated planning commands; models can only propose, never activate."""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, field_validator

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, UPLOAD_PROFILES, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.worksheet_preview import worksheet_preview
from conceptflowai.config import Settings
from conceptflowai.planning.configuration import ModelPolicy, ProviderPolicy
from conceptflowai.planning.domain import (
    PROMPT_VERSION,
    PlanningContext,
    PlanningResultView,
    StrictModel,
    captured_request_texts,
    compile_candidate,
    model_output_schema,
    result_hash,
)
from conceptflowai.planning.functions import (
    FUNCTION_INSTRUCTION_VERSIONS,
    FUNCTION_PROMPT_VERSION,
    FUNCTION_REVIEW_VERSION,
    FUNCTION_REVIEW_VERSIONS,
    GUIDED_FUNCTION_VERSION,
    MAX_REVIEW_SOURCE_BYTES,
    REQUIREMENTS_PROMPT_VERSION,
    captured_function,
    compile_function_candidate,
    function_connections,
    function_prompt_hash,
    function_version,
    has_private_nodes,
    is_function_job,
)
from conceptflowai.planning.prompts import catalog_snapshot, prompt_hash, request_for
from conceptflowai.planning.provider_types import ProviderError
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.repository import (
    PlanningJobRecord,
    PlanningLimits,
    PlanningRepository,
    PlanningSubmission,
)
from conceptflowai.workflows.documents import (
    ImplementationRegistry,
    PatchRequest,
    admit_draft,
    apply_operations,
    canonical_hash,
    has_table_filter,
    publication_issues,
)
from conceptflowai.workflows.repository import WorkflowRepository
from conceptflowai.workflows.validation import workflow_definition_hash

_SECRET = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|AIza[A-Za-z0-9_-]{30,}|AKIA[A-Z0-9]{16})\b")


class PlanningServiceError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


def _require_supported_filter_context(definition: Any) -> None:
    if has_private_nodes(definition):
        raise PlanningServiceError(
            "PLANNING_PRIVATE_CODE_CONTEXT_UNSUPPORTED",
            "Generate a function from its description and schemas; existing source stays private.",
            409,
        )
    if has_table_filter(definition):
        raise PlanningServiceError(
            "PLANNING_FILTER_CONTEXT_UNSUPPORTED",
            "Edit filters directly until private filter parameters are supported in AI planning.",
            409,
        )


class PlanningRequest(StrictModel):
    purpose: Literal[
        "workflow",
        "python_function",
        "python_source_review",
        "python_requirements",
        "guided_python_function",
    ] = "workflow"
    node_id: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    provider: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    model: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=6000)
    workflow_id: UUID | None = Field(default=None, strict=False)
    draft_edit_token: str | None = Field(default=None, max_length=100)
    artifact_id: UUID | None = Field(default=None, strict=False)
    allow_external_processing: bool = False
    sheet_name: str | None = Field(default=None, min_length=1, max_length=31)
    header_row: int = Field(default=1, ge=1, le=20)
    review_source: str | None = Field(default=None, max_length=MAX_REVIEW_SOURCE_BYTES, repr=False)

    @field_validator("prompt")
    @classmethod
    def valid_prompt(cls, value: str) -> str:
        if not value.strip() or "\x00" in value or _SECRET.search(value):
            raise ValueError("Describe the task without credentials")
        value.encode("utf-8")
        return value

    @field_validator("review_source")
    @classmethod
    def valid_review_source(cls, value: str | None) -> str | None:
        if value is not None and (
            not value.strip()
            or len(value.encode()) > MAX_REVIEW_SOURCE_BYTES
            or "\x00" in value
            or _SECRET.search(value)
            or re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", value)
        ):
            raise ValueError("Use Python source within 16 KiB and remove credentials.")
        return value


class ClarificationAnswer(StrictModel):
    question_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    value: str = Field(min_length=1, max_length=1000)

    @field_validator("value")
    @classmethod
    def valid_answer(cls, value: str) -> str:
        return PlanningRequest.valid_prompt(value)


class ClarificationRequest(StrictModel):
    answers: list[ClarificationAnswer] = Field(min_length=1, max_length=10)


class ApplyRequest(StrictModel):
    result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def planning_command(request: PlanningRequest) -> dict[str, Any]:
    # New default source-selection fields must not change an old CSV command's
    # idempotency fingerprint after an additive API upgrade.
    command = request.model_dump(mode="json", exclude={"sheet_name", "header_row", "review_source"})
    if request.review_source is not None:
        command["review_source"] = request.review_source
    if request.purpose == "workflow" and request.node_id is None:
        command.pop("purpose", None)
        command.pop("node_id", None)
    if request.sheet_name is not None or request.header_row != 1:
        command.update(sheet_name=request.sheet_name, header_row=request.header_row)
    return command


def policy_hash(provider: ProviderPolicy, model: ModelPolicy) -> str:
    model_fields = model.model_dump(mode="json")
    if model.cache_write_microusd_per_million is None:
        # Existing unpriced-write policies retain their exact reviewed pins.
        model_fields.pop("cache_write_microusd_per_million")
    return canonical_hash(
        {
            "provider": provider.model_dump(mode="json", exclude={"api_key", "models"}),
            "model": model_fields,
        }
    )


class PlanningService:
    def __init__(
        self,
        settings: Settings,
        repository: PlanningRepository,
        workflows: WorkflowRepository,
        artifacts: ArtifactRepository,
        implementations: ImplementationRegistry,
    ) -> None:
        self.settings, self.repository = settings, repository
        self.workflows, self.artifacts, self.implementations = workflows, artifacts, implementations

    def provider(self, provider_id: str, model_id: str) -> tuple[ProviderPolicy, ModelPolicy]:
        if self.settings.report_nodes_enabled or getattr(
            self.settings, "python_nodes_enabled", False
        ):
            for provider in self.settings.provider_policies():
                if provider.id == provider_id:
                    for model in provider.models:
                        if model.id == model_id:
                            return provider, model
        raise PlanningServiceError(
            "PLANNING_PROVIDER_UNAVAILABLE", "Choose a configured model.", 409
        )

    def accept(
        self,
        user_id: UUID,
        workspace_id: UUID,
        request: PlanningRequest,
        key: str,
    ) -> PlanningJobRecord:
        replay = self.repository.replay(
            user_id, workspace_id, key, canonical_hash(planning_command(request))
        )
        if replay is not None:
            return replay
        provider, model = self.provider(request.provider, request.model)
        if (
            provider.external_processing
            and workspace_id in self.settings.planning_external_workspace_denylist
        ):
            raise PlanningServiceError(
                "PLANNING_EXTERNAL_PROCESSING_DISABLED",
                "This workspace allows local model processing only.",
                403,
            )
        if provider.external_processing and not request.allow_external_processing:
            raise PlanningServiceError(
                "PLANNING_CONSENT_REQUIRED",
                "Review and allow sending the selected planning context to this provider.",
                403,
            )
        review = request.purpose == "python_source_review"
        function = request.purpose != "workflow"
        if review != (request.review_source is not None):
            raise PlanningServiceError(
                "PYTHON_REVIEW_CONTEXT_INVALID", "Provide source only for a Python review."
            )
        if function and (
            request.workflow_id is None
            or request.node_id is None
            or request.artifact_id is not None
            or request.sheet_name is not None
            or request.header_row != 1
            or not getattr(self.settings, "python_nodes_enabled", False)
            or ("python.function", "1.0.0") not in self.implementations
        ):
            raise PlanningServiceError(
                "PYTHON_GENERATION_CONTEXT_INVALID",
                "Save and select an enabled Python function without file context.",
            )
        workflow_id = request.workflow_id or uuid4()
        definition = None
        if request.workflow_id:
            workflow, draft = self.workflows.get(user_id, request.workflow_id)
            if workflow.workspace_id != workspace_id:
                raise PlanningServiceError(
                    "PLANNING_CONTEXT_UNAVAILABLE", "Select your workspace.", 404
                )
            if request.draft_edit_token != draft.draft_edit_token:
                raise PlanningServiceError(
                    "PLANNING_DRAFT_CONFLICT", "Reload the current draft.", 409
                )
            definition = draft.definition
            if not function:
                _require_supported_filter_context(definition)
        elif request.draft_edit_token is not None:
            raise PlanningServiceError(
                "PLANNING_CONTEXT_INVALID", "Choose a workflow for this edit."
            )
        columns: list[str] = []
        source_format, sheet_name, header_row = "csv", None, 1
        if definition:
            reader = next(
                (node for node in definition["nodes"] if node["type"] == "file.read_xlsx"), None
            )
            if reader:
                source_format = "xlsx"
                sheet_name = reader["config"].get("sheet_name")
                header_row = reader["config"].get("header_row", 1)
        if request.artifact_id:
            artifact = self.artifacts.get(user_id, request.artifact_id)
            if (
                artifact is None
                or artifact.workspace_id != workspace_id
                or artifact.owner_user_id != user_id
                or artifact.state != "READY"
                or artifact.origin != "UPLOAD"
                or artifact.media_type not in UPLOAD_PROFILES
                or artifact.profile != UPLOAD_PROFILES[artifact.media_type]
                or artifact.expires_at <= datetime.now(UTC)
                or not artifact.preview
            ):
                raise PlanningServiceError(
                    "PLANNING_CONTEXT_UNAVAILABLE",
                    "Select a validated file you own.",
                    404,
                )
            if artifact.media_type == CSV_MEDIA_TYPE:
                if request.sheet_name is not None or request.header_row != 1:
                    raise PlanningServiceError(
                        "PLANNING_CONTEXT_INVALID", "CSV uses its first-row header."
                    )
                columns = artifact.preview["columns"]
                source_format, sheet_name, header_row = "csv", None, 1
            elif artifact.media_type == XLSX_MEDIA_TYPE:
                if request.sheet_name is None:
                    raise PlanningServiceError(
                        "XLSX_SHEET_REQUIRED", "Select the worksheet and header row."
                    )
                try:
                    selected = worksheet_preview(
                        artifact.preview, request.sheet_name, request.header_row
                    )
                except ScanRejected as error:
                    raise PlanningServiceError(
                        error.code, "Choose a supported worksheet and header row."
                    ) from None
                columns = selected["columns"]
                source_format, sheet_name, header_row = (
                    "xlsx",
                    request.sheet_name,
                    request.header_row,
                )
        elif request.sheet_name is not None or "header_row" in request.model_fields_set:
            if source_format == "csv":
                mismatch = request.sheet_name is not None or request.header_row != 1
            else:
                mismatch = (
                    request.sheet_name is not None and request.sheet_name != sheet_name
                ) or ("header_row" in request.model_fields_set and request.header_row != header_row)
            if mismatch:
                raise PlanningServiceError(
                    "PLANNING_CONTEXT_INVALID",
                    "Select a validated workbook before changing the worksheet or header context.",
                )
        payload: dict[str, Any] = {
            "prompt": request.prompt,
            "context": {
                "workflow_id": str(workflow_id),
                "definition": definition,
                "draft_edit_token": request.draft_edit_token,
                "columns": columns,
                "source_format": source_format,
                "sheet_name": sheet_name,
                "header_row": header_row,
            },
            "catalog": catalog_snapshot(self.implementations),
            "patch_schema": PatchRequest.model_json_schema(),
            "model_policy_hash": policy_hash(provider, model),
            "clarifications": [],
        }
        if function:
            node = next(
                (
                    item
                    for item in (definition or {}).get("nodes", [])
                    if item["id"] == request.node_id and item["type"] == "python.function"
                ),
                None,
            )
            if definition is None or node is None:
                raise PlanningServiceError(
                    "PYTHON_GENERATION_CONTEXT_INVALID",
                    "Save and select an enabled Python function.",
                )
            payload["purpose"] = "python_function"
            if request.purpose == "python_requirements":
                payload["function_prompt_version"] = REQUIREMENTS_PROMPT_VERSION
            elif request.purpose == "guided_python_function":
                payload["function_prompt_version"] = GUIDED_FUNCTION_VERSION
            else:
                payload["function_prompt_version"] = (
                    FUNCTION_REVIEW_VERSION if review else FUNCTION_PROMPT_VERSION
                )
            payload["function"] = {
                "node_id": request.node_id,
                "input_schema": copy.deepcopy(node["config"]["input_schema"]),
                "output_schema": copy.deepcopy(node["config"]["output_schema"]),
            }
            if review:
                payload["review_source"] = request.review_source
            else:
                payload["infer_schemas"] = True
            try:
                captured_function(payload)
            except ValueError:
                raise PlanningServiceError(
                    "PYTHON_GENERATION_CONTEXT_INVALID",
                    "Review the selected function's declared input and output schemas.",
                ) from None
            if not review:
                payload["connections"] = function_connections(
                    definition,
                    node,
                    revising=request.purpose in {"python_requirements", "guided_python_function"},
                )
        elif request.node_id is not None:
            raise PlanningServiceError(
                "PLANNING_CONTEXT_INVALID", "Select a function generation purpose."
            )
        return self._submit(
            user_id,
            workspace_id,
            key,
            planning_command(request),
            provider,
            model,
            payload,
            request.artifact_id,
        )

    def _submit(
        self,
        user_id: UUID,
        workspace_id: UUID,
        key: str,
        command: dict[str, Any],
        provider: ProviderPolicy,
        model: ModelPolicy,
        payload: dict[str, Any],
        artifact_id: UUID | None,
        parent: PlanningJobRecord | None = None,
    ) -> PlanningJobRecord:
        if not is_function_job(payload):
            _require_supported_filter_context(payload["context"]["definition"])
        try:
            request_body(
                provider.profile,
                request_for(
                    payload,
                    model=model.id,
                    max_output_tokens=self.settings.planning_max_output_tokens,
                    timeout_seconds=self.settings.planning_timeout_seconds,
                ),
                reasoning_effort=provider.reasoning_effort,
                endpoint=provider.endpoint,
            )
        except (ProviderError, ValueError):
            raise PlanningServiceError(
                "PLANNING_CONTEXT_TOO_LARGE",
                "Use a shorter request or a smaller current draft.",
            ) from None
        context = payload["context"]
        consent_scope = {
            "external_processing": provider.external_processing,
            "prompt": True,
            "current_draft": context["definition"] is not None,
            "csv_columns": bool(context["columns"])
            and context.get("source_format", "csv") == "csv",
            "file_columns": bool(context["columns"]),
            "csv_rows": False,
            "worksheet_metadata": context.get("source_format") == "xlsx",
            "file_rows": False,
        }
        if is_function_job(payload):
            review = function_version(payload) in FUNCTION_REVIEW_VERSIONS
            consent_scope.update(
                current_draft=False,
                csv_columns=False,
                file_columns=False,
                worksheet_metadata=False,
                function_description_and_schemas=not review,
                connected_schemas="connections" in payload,
            )
            if review:
                consent_scope.update(prompt=False, function_source_and_schemas=True)
        # A price ceiling is meaningful only with a configured, versioned price.
        priced = model.input_microusd_per_million is not None
        attempt_cost = self.settings.planning_attempt_cost_microusd if priced else None
        if priced:
            maximum_rate = max(
                model.input_microusd_per_million or 0,
                model.output_microusd_per_million or 0,
                model.cached_input_microusd_per_million or 0,
                model.cache_write_microusd_per_million or 0,
            )
            worst = (self.settings.planning_attempt_tokens * maximum_rate + 999_999) // 1_000_000
            if attempt_cost is None or worst > attempt_cost:
                raise PlanningServiceError(
                    "PLANNING_PRICE_LIMIT_INVALID",
                    "The operator must review this model's cost bound.",
                    409,
                )
        return self.repository.accept(
            user_id,
            workspace_id,
            key,
            canonical_hash(command),
            PlanningSubmission(
                provider=provider.id,
                model=model.id,
                policy_version=self.settings.planning_policy_version,
                prompt_version=function_version(payload)
                if is_function_job(payload)
                else PROMPT_VERSION,
                prompt_hash=function_prompt_hash(function_version(payload))
                if is_function_job(payload)
                else prompt_hash(),
                schema_hash=canonical_hash(model_output_schema()),
                catalog_hash=payload["catalog"]["registry_hash"],
                context_hash=canonical_hash(context),
                input_metadata={
                    "prompt_characters": len(payload["prompt"]),
                    "column_count": len(context["columns"]),
                    "artifact_id": str(artifact_id) if artifact_id else None,
                    "model_policy_hash": payload["model_policy_hash"],
                },
                consent_scope=consent_scope,
                input_payload=payload,
                target_workflow_id=UUID(context["workflow_id"]) if context["definition"] else None,
                expected_draft_edit_token=context["draft_edit_token"],
                new_workflow_id=UUID(context["workflow_id"]),
                parent_job_id=parent.id if parent else None,
            ),
            PlanningLimits(
                budget_policy_version=self.settings.planning_policy_version,
                daily_tokens=self.settings.planning_daily_tokens,
                daily_cost_microusd=self.settings.planning_daily_cost_microusd,
                attempt_tokens=self.settings.planning_attempt_tokens,
                attempt_cost_microusd=attempt_cost,
                max_attempts=self.settings.planning_max_attempts,
                timeout_seconds=self.settings.planning_timeout_seconds
                * self.settings.planning_max_attempts
                + 30,
                retention_seconds=self.settings.planning_retention_days * 86_400,
            ),
        )

    def clarify(
        self, user_id: UUID, job_id: UUID, request: ClarificationRequest, key: str
    ) -> PlanningJobRecord:
        parent = self.repository.get(user_id, job_id)
        replay = self.repository.replay(
            user_id,
            parent.workspace_id,
            key,
            canonical_hash({"parent_job_id": str(job_id), **request.model_dump()}),
        )
        if replay is not None:
            return replay
        if (
            parent.state != "SUCCEEDED"
            or parent.result_kind != "CLARIFICATION"
            or not parent.result
        ):
            raise PlanningServiceError(
                "PLANNING_STATE_CONFLICT", "Open a completed clarification.", 409
            )
        questions = {question["id"]: question for question in parent.result["questions"]}
        answers = {answer.question_id: answer.value for answer in request.answers}
        if (
            len(answers) != len(request.answers)
            or not answers.keys() <= questions.keys()
            or any(q["required"] and key not in answers for key, q in questions.items())
            or any(
                questions[key]["choices"] and value not in questions[key]["choices"]
                for key, value in answers.items()
            )
        ):
            raise PlanningServiceError(
                "PLANNING_ANSWERS_INVALID", "Answer the displayed questions."
            )
        payload = copy.deepcopy(self.repository.input_payload(user_id, job_id))
        if is_function_job(payload):
            if (
                not getattr(self.settings, "python_nodes_enabled", False)
                or parent.prompt_version != function_version(payload)
                or parent.prompt_hash != function_prompt_hash(function_version(payload))
                or parent.schema_hash != canonical_hash(model_output_schema())
                or parent.input_hash != canonical_hash(payload)
                or parent.context_hash != canonical_hash(payload["context"])
                or payload["catalog"] != catalog_snapshot(self.implementations)
                or parent.catalog_hash != payload["catalog"]["registry_hash"]
            ):
                raise PlanningServiceError(
                    "PYTHON_GENERATION_CONTEXT_CHANGED",
                    "Start a fresh function request with the current schemas.",
                    409,
                )
            captured_function(payload)
        else:
            _require_supported_filter_context(payload["context"]["definition"])
        provider, model = self.provider(parent.provider, parent.model)
        if payload["model_policy_hash"] != policy_hash(provider, model):
            raise PlanningServiceError(
                "PLANNING_POLICY_CHANGED", "Start a new plan with the current model.", 409
            )
        if (
            provider.external_processing
            and parent.workspace_id in self.settings.planning_external_workspace_denylist
        ):
            raise PlanningServiceError(
                "PLANNING_EXTERNAL_PROCESSING_DISABLED",
                "This workspace allows local processing only.",
                403,
            )
        payload["clarifications"].append(
            {"questions": list(questions.values()), "answers": answers}
        )
        return self._submit(
            user_id,
            parent.workspace_id,
            key,
            {"parent_job_id": str(job_id), **request.model_dump()},
            provider,
            model,
            payload,
            None,
            parent,
        )

    def _verify_new_filter_proposal(
        self,
        user_id: UUID,
        job_id: UUID,
        workflow_id: UUID,
        current: dict[str, Any] | None,
        result: PlanningResultView,
    ) -> None:
        """Recompile a reviewed target from its pinned, immutable unfiltered input."""
        try:
            proposal = result.proposal
            if proposal is None:
                raise ValueError
            job = self.repository.get(user_id, job_id)
            payload = self.repository.input_payload(user_id, job_id)
            captured = payload["context"]
            catalog = catalog_snapshot(self.implementations)
            if (
                job.prompt_version != PROMPT_VERSION
                or job.prompt_hash != prompt_hash()
                or job.schema_hash != canonical_hash(model_output_schema())
                or job.catalog_hash != catalog["registry_hash"]
                or payload["catalog"] != catalog
                or job.input_hash != canonical_hash(payload)
                or job.context_hash != canonical_hash(captured)
                or job.workflow_id != workflow_id
                or captured["workflow_id"] != str(workflow_id)
                or captured["draft_edit_token"] != job.expected_draft_edit_token
                or canonical_hash(captured["definition"]) != canonical_hash(current)
            ):
                raise ValueError
            _require_supported_filter_context(captured["definition"])
            context = PlanningContext(
                workflow_id,
                current,
                captured["draft_edit_token"],
                tuple(captured["columns"]),
                source_format=captured.get("source_format", "csv"),
                sheet_name=captured.get("sheet_name"),
                header_row=captured.get("header_row", 1),
            )
            candidate = {
                "response_schema_version": result.response_schema_version,
                "kind": result.kind,
                "summary": result.summary,
                "questions": [question.model_dump() for question in result.questions],
                "blockers": result.blockers,
                "assumptions": result.assumptions,
                "capabilities_needed": result.capabilities_needed,
                "proposed_change": {
                    "mode": proposal.mode,
                    "draft_edit_token": proposal.draft_edit_token,
                    "payload_json": json.dumps(
                        proposal.definition if proposal.mode == "create" else proposal.operations,
                        ensure_ascii=False,
                        allow_nan=False,
                    ),
                },
            }
            verified = compile_candidate(
                json.dumps(candidate, ensure_ascii=False, allow_nan=False),
                context,
                self.implementations,
                request_texts=captured_request_texts(payload),
            )
            if (
                verified.proposal is None
                or verified.proposal.definition_hash != proposal.definition_hash
            ):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise PlanningServiceError(
                "PLANNING_FILTER_CONTEXT_UNSUPPORTED",
                "Regenerate this filter proposal from the current request and review it again.",
                409,
            ) from None

    def apply(
        self, user_id: UUID, job_id: UUID, version: int, expected_hash: str
    ) -> PlanningJobRecord:
        def prepare(
            workflow_id: UUID, current: dict[str, Any] | None, stored: dict[str, Any]
        ) -> dict[str, Any]:
            result = PlanningResultView.model_validate(stored)
            if (
                result.kind != "proposal"
                or result.proposal is None
                or result_hash(result) != expected_hash
            ):
                raise PlanningServiceError(
                    "PLANNING_RESULT_CONFLICT", "Reload the reviewed proposal.", 409
                )
            proposal = result.proposal
            if has_private_nodes(current) or has_private_nodes(proposal.definition):
                job = self.repository.get(user_id, job_id)
                if job.prompt_version in FUNCTION_INSTRUCTION_VERSIONS:
                    return self._prepare_function_proposal(
                        user_id, job_id, workflow_id, current, result
                    )
            _require_supported_filter_context(current)
            if has_private_nodes(proposal.definition):
                _require_supported_filter_context(proposal.definition)
            filtered_target = has_table_filter(proposal.definition)
            try:
                consistent = (
                    workflow_definition_hash(proposal.definition) == proposal.definition_hash
                )
            except (ValueError, TypeError, RecursionError):
                consistent = False
            if not filtered_target and not consistent:
                raise PlanningServiceError(
                    "PLANNING_RESULT_CONFLICT", "Regenerate the complete reviewed proposal.", 409
                )
            if filtered_target:
                self._verify_new_filter_proposal(user_id, job_id, workflow_id, current, result)
            if not consistent:
                raise PlanningServiceError(
                    "PLANNING_RESULT_CONFLICT", "Regenerate the complete reviewed proposal.", 409
                )
            if current is None:
                admitted = admit_draft(proposal.definition, workflow_id)
            else:
                patch = PatchRequest.model_validate({"operations": proposal.operations})
                edited, _ = apply_operations(current, patch.operations)
                admitted = admit_draft(edited, workflow_id)
            if (
                has_table_filter(admitted) != filtered_target
                or workflow_definition_hash(admitted) != proposal.definition_hash
            ):
                raise PlanningServiceError(
                    "PLANNING_RESULT_CONFLICT", "Regenerate against the current draft.", 409
                )
            if not publication_issues(admitted, self.implementations).valid:
                raise PlanningServiceError(
                    "PLANNING_CAPABILITY_CHANGED", "Retest the current installed steps.", 409
                )
            return admitted

        return self.repository.apply_proposal(user_id, job_id, version, expected_hash, prepare)

    def _prepare_function_proposal(
        self,
        user_id: UUID,
        job_id: UUID,
        workflow_id: UUID,
        current: dict[str, Any] | None,
        result: PlanningResultView,
    ) -> dict[str, Any]:
        """Recompile the scoped Action proposal before saving it."""
        try:
            job = self.repository.get(user_id, job_id)
            payload = self.repository.input_payload(user_id, job_id)
            captured = captured_function(payload)
            context = payload["context"]
            catalog = catalog_snapshot(self.implementations)
            proposal = result.proposal
            if (
                not getattr(self.settings, "python_nodes_enabled", False)
                or ("python.function", "1.0.0") not in self.implementations
                or proposal is None
                or current is None
                or proposal.mode != "patch"
                or job.prompt_version != function_version(payload)
                or job.prompt_hash != function_prompt_hash(function_version(payload))
                or job.schema_hash != canonical_hash(model_output_schema())
                or job.catalog_hash != catalog["registry_hash"]
                or payload["catalog"] != catalog
                or job.input_hash != canonical_hash(payload)
                or job.context_hash != canonical_hash(context)
                or job.result_hash != result_hash(result)
                or job.workflow_id != workflow_id
                or job.target_workflow_id != workflow_id
                or context["workflow_id"] != str(workflow_id)
                or context["draft_edit_token"] != job.expected_draft_edit_token
                or proposal.draft_edit_token != job.expected_draft_edit_token
                or canonical_hash(context["definition"]) != canonical_hash(current)
                or not proposal.operations
            ):
                raise ValueError
            operation = proposal.operations[0]
            if (
                set(operation) - {"op", "node_id", "changes", "label"}
                or operation["op"] != "update_node_config"
                or operation["node_id"] != captured["node_id"]
                or not isinstance(operation["changes"], dict)
                or operation["changes"].get("approved_source_hash") != ""
            ):
                raise ValueError
            changes = {k: v for k, v in operation["changes"].items() if k != "approved_source_hash"}
            if "label" in operation:
                changes["label"] = operation["label"]
            candidate = {
                "response_schema_version": result.response_schema_version,
                "kind": result.kind,
                "summary": result.summary,
                "questions": [question.model_dump() for question in result.questions],
                "blockers": result.blockers,
                "assumptions": result.assumptions,
                "capabilities_needed": result.capabilities_needed,
                "proposed_change": {
                    "mode": "patch",
                    "draft_edit_token": proposal.draft_edit_token,
                    "payload_json": json.dumps(changes),
                },
            }
            verified = compile_function_candidate(json.dumps(candidate), payload)
            if (
                verified.proposal is None
                or result_hash(verified) != result_hash(result)
                or canonical_hash(verified.proposal.definition)
                != canonical_hash(proposal.definition)
            ):
                raise ValueError
            return verified.proposal.definition
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise PlanningServiceError(
                "PYTHON_GENERATION_CONTEXT_CHANGED",
                "Regenerate and review this function against the current saved schemas.",
                409,
            ) from None
