"""Bounded model proposals compiled into existing, authorized draft contracts."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from conceptflowai.workflows.documents import (
    ImplementationRegistry,
    PatchRequest,
    WorkflowDocumentError,
    admit_draft,
    apply_operations,
    canonical_hash,
    has_table_filter,
    publication_issues,
)
from conceptflowai.workflows.validation import (
    ValidationIssue,
    node_manifests,
    workflow_definition_hash,
)

JsonObject = dict[str, Any]
PROMPT_VERSION = "report-planner-v6"
RESPONSE_SCHEMA_VERSION = "1.0"
MAX_RESPONSE_BYTES = 65_536
MAX_CONTEXT_BYTES = 32_768
_SECRET_QUESTION = re.compile(
    r"\b(api[\s_-]*key|password|access[\s_-]*token|refresh[\s_-]*token|"
    r"client[\s_-]*secret|private[\s_-]*key)\b",
    re.IGNORECASE,
)
_REQUEST_DECIMAL = re.compile(r"(?<![\w.,+-])[+-]?[0-9]+(?:\.[0-9]+)?(?![\w,+-]|\.[0-9])")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class PlanningQuestion(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=500)
    choices: list[str] = Field(max_length=20)
    required: bool

    @model_validator(mode="after")
    def valid_choices(self) -> PlanningQuestion:
        if len(set(self.choices)) != len(self.choices) or any(
            not choice or len(choice) > 500 for choice in self.choices
        ):
            raise ValueError("Use distinct bounded choices")
        return self


class ModelChange(StrictModel):
    mode: Literal["create", "patch"]
    payload_json: str = Field(min_length=1, max_length=60_000)
    draft_edit_token: str | None


class ModelResult(StrictModel):
    response_schema_version: Literal["1.0"]
    kind: Literal["clarification", "proposal", "unsupported", "explanation"]
    summary: str = Field(min_length=1, max_length=4000)
    questions: list[PlanningQuestion] = Field(max_length=10)
    blockers: list[str] = Field(max_length=50)
    proposed_change: ModelChange | None
    capabilities_needed: list[str] = Field(max_length=50)
    assumptions: list[str] = Field(max_length=20)


class ChangeView(StrictModel):
    kind: str
    label: str
    before: str | None
    after: str | None


class ProposalView(StrictModel):
    mode: Literal["create", "patch"]
    definition: JsonObject
    operations: list[JsonObject]
    definition_hash: str
    changes: list[ChangeView]
    draft_edit_token: str | None


class PlanningResultView(StrictModel):
    response_schema_version: Literal["1.0"] = "1.0"
    kind: Literal["clarification", "proposal", "unsupported", "explanation"]
    summary: str
    questions: list[PlanningQuestion]
    blockers: list[str]
    assumptions: list[str]
    capabilities_needed: list[str]
    proposal: ProposalView | None


@dataclass(frozen=True)
class PlanningContext:
    workflow_id: UUID
    definition: JsonObject | None = field(default=None, repr=False)
    draft_edit_token: str | None = field(default=None, repr=False)
    columns: tuple[str, ...] = ()
    source_format: Literal["csv", "xlsx"] = "csv"
    sheet_name: str | None = field(default=None, repr=False)
    header_row: int = 1


class PlanningCompileError(ValueError):
    def __init__(self, code: str, issues: tuple[ValidationIssue, ...] = ()) -> None:
        super().__init__(code)
        self.code, self.issues = code, issues


def _pairs(items: list[tuple[str, Any]]) -> JsonObject:
    result: JsonObject = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(_value: str) -> Any:
    raise ValueError


def decode_json(text: str, max_bytes: int = MAX_RESPONSE_BYTES) -> Any:
    try:
        if not isinstance(text, str) or len(text.encode("utf-8")) > max_bytes:
            raise ValueError
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
        pending = [(value, 0)]
        while pending:
            child, depth = pending.pop()
            if depth > 32:
                raise ValueError
            if isinstance(child, float) and not math.isfinite(child):
                raise ValueError
            if isinstance(child, dict):
                pending.extend((item, depth + 1) for item in child.values())
            elif isinstance(child, list):
                pending.extend((item, depth + 1) for item in child)
        return value
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID") from None


def model_output_schema() -> JsonObject:
    # The provider envelope uses only portable, explicitly typed fields. The
    # canonical graph/patch JSON inside it is independently validated below;
    # provider schema support never replaces workflow admission or policy checks.
    def portable(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                ("enum" if key == "const" else key): ([item] if key == "const" else portable(item))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [portable(item) for item in value]
        return value

    schema: JsonObject = portable(ModelResult.model_json_schema())
    return schema


def _safe_strings(result: ModelResult) -> None:
    values = [result.summary, *result.blockers, *result.assumptions, *result.capabilities_needed]
    for question in result.questions:
        values.extend([question.label, *question.choices])
        if any(_SECRET_QUESTION.search(value) for value in [question.label, *question.choices]):
            raise PlanningCompileError("PLANNING_UNSAFE_QUESTION")
    if any(len(value) > 4000 or "\x00" in value for value in values):
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID")


def captured_request_texts(payload: JsonObject) -> tuple[str, ...]:
    """Only original user text and approved answers, never joined across segments."""
    try:
        prompt = payload["prompt"]
        clarifications = payload.get("clarifications", [])
        if not isinstance(prompt, str) or not isinstance(clarifications, list):
            raise ValueError
        texts = [prompt]
        for clarification in clarifications:
            if not isinstance(clarification, dict):
                raise ValueError
            answers = clarification.get("answers")
            if not isinstance(answers, dict) or any(
                not isinstance(answer, str) for answer in answers.values()
            ):
                raise ValueError
            texts.extend(answers.values())
        if sum(len(text.encode("utf-8")) for text in texts) > MAX_CONTEXT_BYTES:
            raise ValueError
        return tuple(texts)
    except (KeyError, ValueError, TypeError, UnicodeError, OverflowError):
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID") from None


def _filter_literal_issues(
    definition: JsonObject, request_texts: tuple[str, ...]
) -> tuple[ValidationIssue, ...]:
    filters = [
        (index, node)
        for index, node in enumerate(definition["nodes"])
        if node["type"] == "table.filter"
    ]
    if not filters:
        return ()
    try:
        if (
            not isinstance(request_texts, tuple)
            or not request_texts
            or any(not isinstance(text, str) for text in request_texts)
            or sum(len(text.encode("utf-8")) for text in request_texts) > MAX_CONTEXT_BYTES
        ):
            raise ValueError
        numbers = {
            Decimal(token.group())
            for text in request_texts
            for token in _REQUEST_DECIMAL.finditer(text)
            if len(token.group()) <= 80
        }
    except (ValueError, TypeError, UnicodeError, OverflowError):
        request_texts = ()
        numbers = set()
    issues: list[ValidationIssue] = []
    for index, node in filters:
        for position, predicate in enumerate(node["config"]["predicates"]):
            value = predicate["value"]
            confirmed = (
                Decimal(value) in numbers
                if predicate["type"] == "decimal"
                else any(value in text for text in request_texts)
                if value
                else any('""' in text or "''" in text for text in request_texts)
            )
            if not confirmed:
                issues.append(
                    ValidationIssue(
                        "PLANNING_FILTER_LITERAL_UNCONFIRMED",
                        f"/nodes/{index}/config/predicates/{position}/value",
                        "Use a comparison value explicitly written in the request "
                        "or an approved answer; otherwise ask for clarification.",
                    )
                )
    return tuple(issues)


def _report_issues(definition: JsonObject, context: PlanningContext) -> tuple[ValidationIssue, ...]:
    issues: list[ValidationIssue] = []
    sources = {"file.read_csv", "file.read_xlsx"}
    supported = sources | {
        "table.filter",
        "table.aggregate",
        "report.render_pdf",
        "artifact.output",
    }
    nodes = definition["nodes"]
    counts = {kind: sum(node["type"] == kind for node in nodes) for kind in supported}
    if (
        any(node["type"] not in supported for node in nodes)
        or sum(counts[kind] for kind in sources) != 1
        or counts["table.aggregate"] < 1
        or counts["table.filter"] > 1
        or counts["report.render_pdf"] != 1
        or counts["artifact.output"] != 1
    ):
        issues.append(
            ValidationIssue(
                "PLANNING_PROFILE_UNSUPPORTED",
                "/nodes",
                "Use one installed file source and report steps.",
            )
        )
    file_input = "source_file"
    if context.definition is not None and set(
        context.definition["input_schema"].get("properties", {})
    ) == {"sales_file"}:
        file_input = "sales_file"
    if set(definition["input_schema"].get("properties", {})) != {file_input}:
        issues.append(
            ValidationIssue(
                "PLANNING_PROFILE_UNSUPPORTED", "/input_schema", "Use the manual file input."
            )
        )
    if definition["connection_bindings"] or (
        definition["policy"]["max_external_actions"] != 0
        or definition["policy"]["max_ai_tokens"] != 0
    ):
        issues.append(
            ValidationIssue(
                "PLANNING_CAPABILITY_UNAVAILABLE",
                "/policy",
                "External actions require their own authorization flow.",
            )
        )
    for index, node in enumerate(nodes):
        for name, binding in node["inputs"].items():
            if binding["source"] == "literal":
                issues.append(
                    ValidationIssue(
                        "PLANNING_LITERAL_DATA_FORBIDDEN",
                        f"/nodes/{index}/inputs/{name}",
                        "Derive report data from the selected file, without model-provided values.",
                    )
                )
    expected_source = {"csv": "file.read_csv", "xlsx": "file.read_xlsx"}.get(context.source_format)
    if expected_source is None or (
        context.source_format == "xlsx"
        and (
            not isinstance(context.sheet_name, str)
            or not 1 <= len(context.sheet_name) <= 31
            or type(context.header_row) is not int
            or not 1 <= context.header_row <= 20
        )
    ):
        issues.append(
            ValidationIssue(
                "PLANNING_CONTEXT_INVALID",
                "/nodes",
                "Select a supported file source and worksheet context.",
            )
        )
    for index, node in enumerate(nodes):
        if node["type"] not in sources:
            continue
        if node["type"] != expected_source:
            issues.append(
                ValidationIssue(
                    "PLANNING_SOURCE_MISMATCH",
                    f"/nodes/{index}/type",
                    "Use the captured source format without substituting another file reader.",
                )
            )
        elif node["type"] == "file.read_xlsx" and (
            node["config"].get("sheet_name") != context.sheet_name
            or node["config"].get("header_row") != context.header_row
        ):
            issues.append(
                ValidationIssue(
                    "PLANNING_SOURCE_MISMATCH",
                    f"/nodes/{index}/config",
                    "Use the selected worksheet and header row "
                    "without changing the captured selection.",
                )
            )
    output = definition["outputs"].get("report", {})
    producer = next((node for node in nodes if node["id"] == output.get("node_id")), None)
    if (
        set(definition["outputs"]) != {"report"}
        or output.get("source") != "node"
        or output.get("pointer") != "/artifact_id"
        or producer is None
        or producer["type"] != "artifact.output"
    ):
        issues.append(
            ValidationIssue(
                "PLANNING_PROFILE_UNSUPPORTED", "/outputs", "Return the private report artifact."
            )
        )
    if issues:
        return tuple(issues)
    by_id = {node["id"]: node for node in nodes}
    following = {edge["from"]: edge["to"] for edge in definition["edges"]}
    current: str | None = definition["entry_node_id"]
    known = set(context.columns)
    previous: JsonObject | None = None
    while current is not None:
        node = by_id[current]
        expected_inputs: JsonObject = {}
        if node["type"] in sources and previous is None:
            expected_inputs = {"artifact_id": {"source": "input", "pointer": f"/{file_input}"}}
        elif previous is not None:
            reference = {"source": "node", "node_id": previous["id"]}
            if (
                node["type"] == "table.filter"
                and previous["type"] in sources
                or node["type"] == "table.aggregate"
                and previous["type"] in sources | {"table.filter", "table.aggregate"}
            ):
                expected_inputs = {"table_artifact": {**reference, "pointer": "/table_artifact"}}
            elif node["type"] == "report.render_pdf" and previous["type"] == "table.aggregate":
                expected_inputs = {"metrics": {**reference, "pointer": "/metrics"}}
            elif node["type"] == "artifact.output" and previous["type"] == "report.render_pdf":
                expected_inputs = {"artifact_id": {**reference, "pointer": "/artifact_id"}}
        if not expected_inputs or node["inputs"] != expected_inputs:
            issues.append(
                ValidationIssue(
                    "PLANNING_DATAFLOW_UNSUPPORTED",
                    "/nodes",
                    "Each report step must consume the preceding step's report data.",
                )
            )
        if node["type"] in sources:
            required = set(node["config"]["required_columns"])
            if known and not required.issubset(known):
                issues.append(
                    ValidationIssue(
                        "PLANNING_COLUMN_UNAVAILABLE",
                        "/nodes",
                        "A proposed required column is absent from the selected file.",
                    )
                )
            known = known or required
        elif node["type"] == "table.filter":
            used = {predicate["column"] for predicate in node["config"]["predicates"]}
            if not used.issubset(known):
                issues.append(
                    ValidationIssue(
                        "PLANNING_COLUMN_UNAVAILABLE",
                        "/nodes",
                        "A proposed filter uses a column unavailable in the selected file.",
                    )
                )
        elif node["type"] == "table.aggregate":
            config = node["config"]
            used = set(config["group_by"]) | {metric["column"] for metric in config["metrics"]}
            if known and not used.issubset(known):
                issues.append(
                    ValidationIssue(
                        "PLANNING_COLUMN_UNAVAILABLE",
                        "/nodes",
                        "A proposed calculation uses a column unavailable at this step.",
                    )
                )
            known = set(config["group_by"]) | {metric["output"] for metric in config["metrics"]}
        previous = node
        current = following.get(current)
    return tuple(issues)


def _describe(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(_describe(item) for item in value)[:1000]
    if isinstance(value, dict):
        if {"column", "operation", "output"}.issubset(value):
            return f"{str(value['operation']).title()} {value['column']} as {value['output']}"
        return "; ".join(
            f"{key.replace('_', ' ')}: {_describe(item)}" for key, item in value.items()
        )[:1000]
    return str(value)[:1000]


def describe_changes(before: JsonObject | None, after: JsonObject) -> list[ChangeView]:
    changes: list[ChangeView] = []
    old = before or {}
    for name in ("name", "description", "policy", "input_schema", "outputs"):
        if old.get(name) != after.get(name):
            changes.append(
                ChangeView(
                    kind="settings",
                    label=name.replace("_", " ").title(),
                    before=_describe(old[name]) if name in old else None,
                    after=_describe(after[name]),
                )
            )
    old_nodes = {node["id"]: node for node in old.get("nodes", [])}
    new_nodes = {node["id"]: node for node in after["nodes"]}
    for identifier, node in new_nodes.items():
        previous = old_nodes.get(identifier)
        if previous is None:
            changes.append(
                ChangeView(
                    kind="add_step",
                    label=node["label"],
                    before=None,
                    after=_describe(node["config"]),
                )
            )
        else:
            for name in ("label", "type", "type_version", "inputs", "config"):
                if previous[name] != node[name]:
                    changes.append(
                        ChangeView(
                            kind="settings",
                            label=f"{node['label']}: {name.replace('_', ' ')}",
                            before=_describe(previous[name]),
                            after=_describe(node[name]),
                        )
                    )
    for identifier, node in old_nodes.items():
        if identifier not in new_nodes:
            changes.append(
                ChangeView(kind="remove_step", label=node["label"], before=node["type"], after=None)
            )
    if old.get("edges", []) != after["edges"]:
        labels = {key: node["label"] for key, node in new_nodes.items()}
        links = [f"{labels[edge['from']]} → {labels[edge['to']]}" for edge in after["edges"]]
        changes.append(
            ChangeView(
                kind="connections",
                label="Step connections",
                before=None,
                after="; ".join(links)[:4000],
            )
        )
    return changes


def compile_candidate(
    text: str,
    context: PlanningContext,
    implementations: ImplementationRegistry,
    *,
    request_texts: tuple[str, ...] = (),
) -> PlanningResultView:
    if has_table_filter(context.definition):
        raise PlanningCompileError("PLANNING_FILTER_CONTEXT_UNSUPPORTED")
    try:
        response = ModelResult.model_validate(decode_json(text))
    except ValidationError as error:
        issues = tuple(
            ValidationIssue(
                "PLANNING_OUTPUT_INVALID",
                "/" + "/".join(map(str, item["loc"])),
                "The model response does not match the planning contract.",
            )
            for item in error.errors(include_input=False)[:20]
        )
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID", issues) from None
    _safe_strings(response)
    if len({question.id for question in response.questions}) != len(response.questions):
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID")
    if response.kind != "proposal":
        if response.proposed_change is not None or (
            response.kind == "clarification" and not response.questions
        ):
            raise PlanningCompileError("PLANNING_OUTPUT_INVALID")
        return PlanningResultView(
            kind=response.kind,
            summary=response.summary,
            questions=response.questions,
            blockers=response.blockers,
            assumptions=response.assumptions,
            capabilities_needed=[],
            proposal=None,
        )
    change = response.proposed_change
    if change is None or response.questions or response.blockers:
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID")
    payload = decode_json(change.payload_json)
    try:
        if context.definition is None:
            if (
                change.mode != "create"
                or change.draft_edit_token is not None
                or not isinstance(payload, dict)
            ):
                raise PlanningCompileError("PLANNING_OUTPUT_INVALID")
            definition = admit_draft(payload, context.workflow_id)
            operations: list[JsonObject] = []
        else:
            if change.mode != "patch" or change.draft_edit_token != context.draft_edit_token:
                raise PlanningCompileError("PLANNING_DRAFT_CONFLICT")
            if not isinstance(payload, list):
                raise PlanningCompileError("PLANNING_OUTPUT_INVALID")
            patch = PatchRequest.model_validate({"operations": payload})
            definition, _ = apply_operations(context.definition, patch.operations)
            operations = [
                operation.model_dump(by_alias=True, exclude_none=True)
                for operation in patch.operations
            ]
        checks = publication_issues(definition, implementations)
        if not checks.valid:
            raise PlanningCompileError("PLANNING_PROPOSAL_INVALID", checks.issues[:100])
        if profile_issues := _report_issues(definition, context):
            raise PlanningCompileError("PLANNING_PROPOSAL_INVALID", profile_issues)
        if literal_issues := _filter_literal_issues(definition, request_texts):
            raise PlanningCompileError("PLANNING_PROPOSAL_INVALID", literal_issues)
    except (WorkflowDocumentError, ValidationError):
        raise PlanningCompileError("PLANNING_PROPOSAL_INVALID") from None
    capabilities = {
        capability
        for node in definition["nodes"]
        for capability in node_manifests()[node["type"], node["type_version"]][
            "required_capabilities"
        ]
    }
    return PlanningResultView(
        kind="proposal",
        summary=response.summary,
        questions=[],
        blockers=response.blockers,
        assumptions=response.assumptions,
        capabilities_needed=sorted(capabilities),
        proposal=ProposalView(
            mode=change.mode,
            definition=definition,
            operations=operations,
            definition_hash=workflow_definition_hash(definition),
            changes=describe_changes(context.definition, definition),
            draft_edit_token=context.draft_edit_token,
        ),
    )


def result_hash(result: PlanningResultView) -> str:
    return canonical_hash(result.model_dump())
