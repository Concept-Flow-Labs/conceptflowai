"""Bounded model proposals compiled into existing, authorized draft contracts."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from conceptflowai.workflows.documents import (
    canonical_hash,
)
from conceptflowai.workflows.validation import (
    ValidationIssue,
)

JsonObject = dict[str, Any]
RESPONSE_SCHEMA_VERSION = "1.0"
MAX_RESPONSE_BYTES = 65_536
_SECRET_QUESTION = re.compile(
    r"\b(api[\s_-]*key|password|access[\s_-]*token|refresh[\s_-]*token|"
    r"client[\s_-]*secret|private[\s_-]*key)\b",
    re.IGNORECASE,
)
_INTERNAL_PLANNING_DETAILS = re.compile(
    r"\b(?:draft[\s_-]+edit[\s_-]+token|edit[\s_-]+token|payload_json|"
    r"validator(?:['’]s)?\s+(?:details|errors?|feedback|output|logs?)|"
    r"stack[\s_-]+trace|(?:branching|planning)_[a-z_]*(?:invalid|conflict|changed))\b",
    re.IGNORECASE,
)


def internal_planning_details(text: str) -> bool:
    return bool(_INTERNAL_PLANNING_DETAILS.search(text))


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


def internal_planning_questions(questions: list[PlanningQuestion]) -> bool:
    return any(
        internal_planning_details(text)
        for question in questions
        for text in [question.label, *question.choices]
    )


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
    if internal_planning_questions(result.questions):
        raise PlanningCompileError("PLANNING_CLARIFICATION_INVALID")
    if any(len(value) > 4000 or "\x00" in value for value in values):
        raise PlanningCompileError("PLANNING_OUTPUT_INVALID")


def result_hash(result: PlanningResultView) -> str:
    return canonical_hash(result.model_dump())
