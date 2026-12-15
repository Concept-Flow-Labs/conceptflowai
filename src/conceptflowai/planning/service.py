"""Authenticated planning commands; models can only propose, never activate."""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, field_validator

from conceptflowai.config import Settings
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.planning.branching import (
    AUTHORING_VERSION,
    AUTHORING_VERSIONS,
    GRAPH_PURPOSES,
    branching_catalog,
    branching_proposal,
    branching_request,
    graph_prompt,
    valid_workflow_questions,
)
from conceptflowai.planning.configuration import ModelPolicy, ProviderPolicy
from conceptflowai.planning.domain import (
    PlanningQuestion,
    PlanningResultView,
    StrictModel,
    internal_planning_questions,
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
    function_request,
    function_version,
)
from conceptflowai.planning.prompts import catalog_snapshot
from conceptflowai.planning.provider_types import ProviderError
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.repository import (
    PlanningJobRecord,
    PlanningLimits,
    PlanningRepository,
    PlanningSubmission,
)
from conceptflowai.workflows.control import BRANCH_TYPES, branch_ports
from conceptflowai.workflows.documents import (
    ImplementationRegistry,
    PatchRequest,
    admit_draft,
    canonical_hash,
)
from conceptflowai.workflows.repository import WorkflowRepository
from conceptflowai.workflows.service import command_hash

_SECRET = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|AIza[A-Za-z0-9_-]{30,}|AKIA[A-Z0-9]{16})\b")


class PlanningServiceError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


class PlanningRequest(StrictModel):
    purpose: Literal[
        "workflow",
        "branching_workflow",
        "workflow_authoring",
        "python_function",
        "python_source_review",
        "python_requirements",
        "guided_python_function",
    ] = "workflow"
    node_id: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    graph_mode: Literal["edit", "insert"] | None = None
    graph_port: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,99}$")
    provider: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    model: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=6000)
    workflow_id: UUID | None = Field(default=None, strict=False)
    draft_edit_token: str | None = Field(default=None, max_length=100)
    unsaved_definition: dict[str, Any] | None = None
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
    command = request.model_dump(
        mode="json",
        exclude={
            "sheet_name",
            "header_row",
            "review_source",
            "graph_mode",
            "graph_port",
            "unsaved_definition",
        },
    )
    if request.unsaved_definition is not None:
        command["unsaved_definition"] = request.unsaved_definition
    if request.graph_mode is not None or request.graph_port is not None:
        command.update(graph_mode=request.graph_mode, graph_port=request.graph_port)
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
        implementations: ImplementationRegistry,
    ) -> None:
        self.settings, self.repository = settings, repository
        self.workflows, self.implementations = workflows, implementations

    def provider(self, provider_id: str, model_id: str) -> tuple[ProviderPolicy, ModelPolicy]:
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
            user_id, workspace_id, key, command_hash(planning_command(request))
        )
        if replay is not None:
            return replay
        if request.purpose == "workflow":
            raise PlanningServiceError(
                "REPORT_PLANNING_RETIRED",
                "File report planning has been retired. Start a blank workflow in the builder.",
                410,
            )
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
        branching = request.purpose in GRAPH_PURPOSES
        authoring = request.purpose == "workflow_authoring"
        unsaved = request.unsaved_definition
        accepts_unsaved = request.purpose in {
            "workflow_authoring",
            "python_function",
            "python_source_review",
        }
        invalid_target = (
            request.workflow_id is None
            if unsaved is None
            else not accepts_unsaved
            or request.workflow_id is not None
            or request.draft_edit_token is not None
        )
        if not authoring and (request.graph_mode is not None or request.graph_port is not None):
            raise PlanningServiceError("BRANCHING_CONTEXT_INVALID", "Select a workflow step.")
        if review != (request.review_source is not None):
            raise PlanningServiceError(
                "PYTHON_REVIEW_CONTEXT_INVALID", "Provide source only for a Python review."
            )
        if (
            invalid_target
            or request.artifact_id is not None
            or request.sheet_name is not None
            or request.header_row != 1
            or (
                not authoring and request.node_id is not None
                if branching
                else request.node_id is None
                or not getattr(self.settings, "python_nodes_enabled", False)
                or ("python.function", "1.0.0") not in self.implementations
            )
        ):
            raise PlanningServiceError(
                "BRANCHING_CONTEXT_INVALID" if branching else "PYTHON_GENERATION_CONTEXT_INVALID",
                "Save a JSON draft before requesting workflow edits."
                if branching
                else "Save and select an enabled Python function without file context.",
            )
        workflow_id = request.workflow_id or uuid4()
        if unsaved is None:
            workflow, draft = self.workflows.get(user_id, workflow_id)
            if workflow.workspace_id != workspace_id:
                raise PlanningServiceError(
                    "PLANNING_CONTEXT_UNAVAILABLE", "Select your workspace.", 404
                )
            if request.draft_edit_token != draft.draft_edit_token:
                raise PlanningServiceError(
                    "PLANNING_DRAFT_CONFLICT", "Reload the current draft.", 409
                )
            definition = draft.definition
        else:
            definition = admit_draft(unsaved, workflow_id)
        payload: dict[str, Any] = {
            "prompt": request.prompt,
            "context": {
                "workflow_id": str(workflow_id),
                "definition": definition,
                "draft_edit_token": request.draft_edit_token,
                "columns": [],
                "source_format": "csv",
                "sheet_name": None,
                "header_row": 1,
            },
            "catalog": (
                branching_catalog(self.implementations, authoring=authoring)
                if branching
                else catalog_snapshot(self.implementations)
            ),
            "patch_schema": PatchRequest.model_json_schema(),
            "model_policy_hash": policy_hash(provider, model),
            "clarifications": [],
        }
        if unsaved is not None:
            payload["context"]["unsaved"] = True
        if authoring:
            payload["authoring_version"] = AUTHORING_VERSION
        if branching:
            if (
                definition is None
                or any(
                    (node["type"], node["type_version"]) not in self.implementations
                    for node in definition["nodes"]
                )
                or not any(node["type"] == "logic.if" for node in payload["catalog"]["nodes"])
            ):
                raise PlanningServiceError(
                    "BRANCHING_CONTEXT_INVALID", "Use a draft with installed JSON workflow steps."
                )
            payload["purpose"] = request.purpose
            if authoring:
                node = next(
                    (node for node in definition["nodes"] if node["id"] == request.node_id),
                    None,
                )
                ports = (
                    branch_ports(node) if node and node["type"] in BRANCH_TYPES else ("success",)
                )
                if (
                    (request.graph_mode is None) != (request.node_id is None)
                    or request.node_id is not None
                    and node is None
                    or (
                        request.graph_port not in ports
                        if request.graph_mode == "insert"
                        else request.graph_port is not None
                    )
                ):
                    raise PlanningServiceError(
                        "BRANCHING_CONTEXT_INVALID", "Select a current step and output route."
                    )
                payload["context"]["scope"] = {
                    "mode": request.graph_mode or "workflow",
                    "node_id": request.node_id,
                    "port": request.graph_port,
                }
            return self._submit(
                user_id, workspace_id, key, planning_command(request), provider, model, payload
            )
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
        return self._submit(
            user_id,
            workspace_id,
            key,
            planning_command(request),
            provider,
            model,
            payload,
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
        parent: PlanningJobRecord | None = None,
    ) -> PlanningJobRecord:
        branching = payload.get("purpose") in GRAPH_PURPOSES
        version, prompt_hash = (
            graph_prompt(payload) if branching else (function_version(payload), None)
        )
        model_request = branching_request if branching else function_request
        try:
            request_body(
                provider.profile,
                model_request(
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
        review = version in FUNCTION_REVIEW_VERSIONS
        consent_scope = {
            "external_processing": provider.external_processing,
            "prompt": not review,
            "current_draft": False,
            "csv_columns": False,
            "file_columns": False,
            "csv_rows": False,
            "worksheet_metadata": False,
            "file_rows": False,
            "function_description_and_schemas": not review and not branching,
            "connected_schemas": "connections" in payload,
        }
        if review:
            consent_scope["function_source_and_schemas"] = True
        if branching:
            consent_scope["workflow_structure_and_schemas"] = True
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
            command_hash(command),
            PlanningSubmission(
                provider=provider.id,
                model=model.id,
                policy_version=self.settings.planning_policy_version,
                prompt_version=version,
                prompt_hash=prompt_hash or function_prompt_hash(version),
                schema_hash=canonical_hash(model_output_schema()),
                catalog_hash=payload["catalog"]["registry_hash"],
                context_hash=canonical_hash(context),
                input_metadata={
                    "prompt_characters": len(payload["prompt"]),
                    "column_count": len(context["columns"]),
                    "artifact_id": None,
                    "model_policy_hash": payload["model_policy_hash"],
                },
                consent_scope=consent_scope,
                input_payload=payload,
                target_workflow_id=UUID(context["workflow_id"])
                if context["draft_edit_token"] is not None
                else None,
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
        authoring = parent.prompt_version in AUTHORING_VERSIONS
        if not authoring and parent.prompt_version not in FUNCTION_INSTRUCTION_VERSIONS:
            raise PlanningServiceError(
                "REPORT_PLANNING_RETIRED", "File report planning has been retired.", 410
            )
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
        submitted_questions = [
            PlanningQuestion.model_validate(question) for question in parent.result["questions"]
        ]
        if internal_planning_questions(submitted_questions) or (
            authoring and not valid_workflow_questions(submitted_questions)
        ):
            raise PlanningServiceError(
                "PLANNING_CLARIFICATION_INVALID", "Generate a new proposal to continue.", 409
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
        if authoring:
            version, prompt_hash = graph_prompt(payload)
            catalog = branching_catalog(self.implementations, authoring=True)
            if parent.target_workflow_id is not None:
                workflow, draft = self.workflows.get(user_id, parent.target_workflow_id)
                if (
                    workflow.workspace_id != parent.workspace_id
                    or draft.draft_edit_token != payload["context"]["draft_edit_token"]
                ):
                    raise PlanningServiceError(
                        "PLANNING_DRAFT_CONFLICT",
                        "Generate again for the current saved draft.",
                        409,
                    )
        else:
            version = function_version(payload)
            prompt_hash = function_prompt_hash(version)
            catalog = catalog_snapshot(self.implementations)
        if (
            (not authoring and not getattr(self.settings, "python_nodes_enabled", False))
            or parent.prompt_version != version
            or parent.prompt_hash != prompt_hash
            or parent.schema_hash != canonical_hash(model_output_schema())
            or parent.input_hash != canonical_hash(payload)
            or parent.context_hash != canonical_hash(payload["context"])
            or payload["catalog"] != catalog
            or parent.catalog_hash != payload["catalog"]["registry_hash"]
        ):
            raise PlanningServiceError(
                "BRANCHING_CONTEXT_CHANGED" if authoring else "PYTHON_GENERATION_CONTEXT_CHANGED",
                "Start a fresh request with the current draft.",
                409,
            )
        if not authoring:
            captured_function(payload)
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
            parent,
        )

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
            job = self.repository.get(user_id, job_id)
            payload = self.repository.input_payload(user_id, job_id)
            if payload.get("purpose") in GRAPH_PURPOSES:
                try:
                    proposal = result.proposal
                    context = payload["context"]
                    catalog = branching_catalog(
                        self.implementations, authoring=payload["purpose"] == "workflow_authoring"
                    )
                    prompt_version, prompt_hash = graph_prompt(payload)
                    if (
                        current is None
                        or job.prompt_version != prompt_version
                        or job.prompt_hash != prompt_hash
                        or job.schema_hash != canonical_hash(model_output_schema())
                        or job.catalog_hash != catalog["registry_hash"]
                        or payload["catalog"] != catalog
                        or job.input_hash != canonical_hash(payload)
                        or job.context_hash != canonical_hash(context)
                        or job.result_hash != expected_hash
                        or job.workflow_id != workflow_id
                        or job.target_workflow_id != workflow_id
                        or context["workflow_id"] != str(workflow_id)
                        or context["draft_edit_token"] != job.expected_draft_edit_token
                        or canonical_hash(context["definition"]) != canonical_hash(current)
                    ):
                        raise ValueError
                    verified = branching_proposal({"operations": proposal.operations}, payload)
                    if verified != proposal:
                        raise ValueError
                    return verified.definition
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    RecursionError,
                    ConnectorError,
                ):
                    raise PlanningServiceError(
                        "BRANCHING_CONTEXT_CHANGED",
                        "Regenerate the proposal against the current saved draft.",
                        409,
                    ) from None
            return self._prepare_function_proposal(job, payload, workflow_id, current, result)

        return self.repository.apply_proposal(user_id, job_id, version, expected_hash, prepare)

    def _prepare_function_proposal(
        self,
        job: PlanningJobRecord,
        payload: dict[str, Any],
        workflow_id: UUID,
        current: dict[str, Any] | None,
        result: PlanningResultView,
    ) -> dict[str, Any]:
        """Recompile the scoped Action proposal before saving it."""
        try:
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
