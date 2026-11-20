"""Minimal disclosure and bounded native-schema serialization using real catalog data."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.config import Settings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.domain import PROMPT_VERSION, model_output_schema
from conceptflowai.planning.prompts import INSTRUCTIONS, catalog_snapshot, prompt_hash, request_for
from conceptflowai.planning.provider_types import MAX_REQUEST_BYTES, ProviderError, ProviderProfile
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.repository import PlanningRepository, PlanningSubmission
from conceptflowai.planning.service import PlanningRequest, PlanningService
from conceptflowai.workflows.documents import PatchRequest, admit_draft, canonical_hash
from conceptflowai.workflows.repository import WorkflowRepository
from conceptflowai.workflows.validation import workflow_schema
from tests.unit.test_planning_configuration import planning_configuration, synthetic_policy
from tests.unit.test_planning_domain import definition as report_definition


def payload(*, existing: bool = False) -> dict[str, Any]:
    identifier = uuid4()
    definition = None
    if existing:
        definition = admit_draft(report_definition(legacy=True), identifier)
    return {
        "prompt": "Sum revenue by region across all rows in the selected CSV.",
        "context": {
            "workflow_id": str(identifier),
            "definition": definition,
            "draft_edit_token": str(uuid4()) if existing else None,
            "columns": ["region", "product", "revenue"],
        },
        "catalog": catalog_snapshot(installed_kernel().installed_implementations()),
        "patch_schema": PatchRequest.model_json_schema(),
        "clarifications": [],
        "model_policy_hash": "operator-metadata-excluded-from-prompt",
    }


def model_request(value: dict[str, Any], **overrides: Any) -> Any:
    return request_for(
        value, model="gpt-6-luna", max_output_tokens=4096, timeout_seconds=60, **overrides
    )


def test_new_workflow_prompt_uses_contracts_without_prefilled_steps_or_columns() -> None:
    value = payload()
    value["prompt"] = "Create a workflow"
    value["context"]["columns"] = []
    value.update(api_key="SYNTHETIC_SECRET_SENTINEL", preview_rows=[["SYNTHETIC_ROW_SENTINEL"]])
    request = model_request(value)
    packet = json.loads(request.messages[0].content)
    assert set(packet) == {
        "user_request",
        "data_context",
        "installed_catalog",
        "graph_schema",
    }
    assert packet["data_context"] == value["context"]
    sent = packet["installed_catalog"]
    captured = value["catalog"]
    assert sent["registry_hash"] == captured["registry_hash"]
    assert sent["implementation_pins"] == captured["implementation_pins"]
    for received, installed in zip(sent["nodes"], captured["nodes"], strict=True):
        assert "label" in installed
        assert received == {key: item for key, item in installed.items() if key != "label"}
    assert packet["graph_schema"] == workflow_schema()
    Draft202012Validator.check_schema(packet["graph_schema"])
    assert "region" not in request.messages[0].content
    assert "revenue" not in request.messages[0].content
    assert "sales report" not in request.messages[0].content.lower()
    assert "source_file" in request.instructions
    assert "SYNTHETIC_SECRET_SENTINEL" not in request.messages[0].content
    assert "SYNTHETIC_ROW_SENTINEL" not in request.messages[0].content
    assert value["model_policy_hash"] not in request.messages[0].content


def test_existing_draft_prompt_captures_exact_definition_and_edit_token() -> None:
    value = payload(existing=True)
    saved = copy.deepcopy(value)
    packet = json.loads(model_request(value).messages[0].content)
    assert "example_graph" not in packet
    assert packet["patch_schema"] == PatchRequest.model_json_schema()
    assert packet["data_context"] == value["context"]
    assert value == saved


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("profile", list(ProviderProfile))
def test_real_catalog_patch_schema_and_native_result_envelope_fit_wire_limit(
    existing: bool, profile: ProviderProfile
) -> None:
    request = model_request(payload(existing=existing))
    encoded = request_body(profile, request)
    assert len(encoded) <= MAX_REQUEST_BYTES
    native = json.loads(encoded)
    assert native["model"] == "gpt-6-luna"
    assert request.output_schema == model_output_schema()
    Draft202012Validator.check_schema(request.output_schema)


def test_native_result_envelope_has_required_closed_objects_and_local_refs() -> None:
    schema = model_output_schema()
    pending = [schema]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            assert not (
                {"oneOf", "allOf", "not", "if", "then", "else", "patternProperties"} & item.keys()
            )
            if item.get("type") == "object":
                assert item["additionalProperties"] is False
                assert set(item["required"]) == set(item["properties"])
            if "$ref" in item:
                assert item["$ref"].startswith("#/$defs/")
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    change = schema["$defs"]["ModelChange"]
    assert change["properties"]["payload_json"]["type"] == "string"
    assert {item["type"] for item in change["properties"]["draft_edit_token"]["anyOf"]} == {
        "string",
        "null",
    }


def test_catalog_advertises_only_installed_implementations() -> None:
    catalog = payload()["catalog"]
    assert {node["type"] for node in catalog["nodes"]} == {
        "file.read_csv",
        "file.read_xlsx",
        "table.aggregate",
        "table.filter",
        "report.render_pdf",
        "artifact.output",
    }
    assert catalog["registry_hash"] == canonical_hash(
        {key: value for key, value in catalog.items() if key != "registry_hash"}
    )
    assert len(prompt_hash()) == 64 and prompt_hash() == prompt_hash()


def test_repair_context_keeps_actual_candidate_and_safe_validation_issues() -> None:
    repair = {
        "candidate": "{malformed synthetic JSON",
        "issues": [
            {
                "code": "PLANNING_OUTPUT_INVALID",
                "path": "/proposed_change",
                "message": "Invalid proposal",
            }
        ],
    }
    request = model_request(payload(), repairs=(repair,))
    assert [message.role for message in request.messages] == ["user", "assistant", "user"]
    assert request.messages[1].content == repair["candidate"]
    assert json.loads(request.messages[2].content)["validation_issues"] == repair["issues"]


def test_oversized_context_and_repair_fail_before_provider_dispatch() -> None:
    value = payload()
    value["prompt"] = "é" * 32_768
    with pytest.raises(ValueError, match="PLANNING_CONTEXT_TOO_LARGE"):
        model_request(value)
    request = model_request(payload(), repairs=({"candidate": "x" * 32_768, "issues": []},))
    with pytest.raises(ProviderError, match="REQUEST_INVALID") as error:
        request_body(ProviderProfile.OPENAI_RESPONSES, request)
    assert not error.value.usage_unknown


def test_artifact_submission_discloses_headers_without_sample_rows_or_artifact_bodies() -> None:
    user_id, workspace_id, artifact_id = uuid4(), uuid4(), uuid4()
    configurations = planning_configuration(planning_providers=(synthetic_policy(),))
    settings = SimpleNamespace(
        **configurations.model_dump(),
        report_nodes_enabled=True,
        provider_policies=configurations.provider_policies,
    )
    artifacts = MagicMock(spec=ArtifactRepository)
    artifacts.get.return_value = SimpleNamespace(
        owner_user_id=user_id,
        workspace_id=workspace_id,
        state="READY",
        origin="UPLOAD",
        media_type="text/csv",
        profile="csv-upload-v1",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        preview={
            "columns": ["region", "product", "revenue"],
            "rows": [["SYNTHETIC_ROW_MUST_STAY_PRIVATE", "private", "123.45"]],
        },
    )
    repository = MagicMock(spec=PlanningRepository)
    repository.replay.return_value = None
    workflows = MagicMock(spec=WorkflowRepository)
    service = PlanningService(
        cast(Settings, settings),
        repository,
        workflows,
        artifacts,
        installed_kernel().installed_implementations(),
    )
    service.accept(
        user_id,
        workspace_id,
        PlanningRequest(
            provider="openai",
            model="exact-synthetic-model",
            prompt="Sum revenue by region.",
            artifact_id=artifact_id,
            allow_external_processing=True,
        ),
        "synthetic-idempotency-key",
    )
    submission = cast(PlanningSubmission, repository.accept.call_args.args[4])
    assert submission.consent_scope["csv_rows"] is False
    assert submission.consent_scope["csv_columns"] is True
    assert submission.input_payload["context"]["columns"] == ["region", "product", "revenue"]
    assert "SYNTHETIC_ROW_MUST_STAY_PRIVATE" not in json.dumps(submission.input_payload)
    wire = request_body(ProviderProfile.OPENAI_RESPONSES, model_request(submission.input_payload))
    assert b"SYNTHETIC_ROW_MUST_STAY_PRIVATE" not in wire
    assert b"synthetic-private-key" not in wire
    artifacts.get.assert_called_once_with(user_id, artifact_id)
    workflows.get.assert_not_called()


def test_xlsx_prompt_discloses_only_captured_selection_with_the_graph_contract() -> None:
    value = payload()
    value["context"].update(
        source_format="xlsx",
        sheet_name="Selected revenue",
        header_row=4,
        filename="PRIVATE-WORKBOOK.xlsx",
        artifact_id="PRIVATE-ARTIFACT-ID",
        rows=[["PRIVATE-ROW"]],
        sheets=[{"sheet_name": "PRIVATE-UNSELECTED-SHEET"}],
    )
    saved = copy.deepcopy(value)
    request = model_request(value)
    packet = json.loads(request.messages[0].content)
    assert packet["data_context"] == {
        key: item
        for key, item in value["context"].items()
        if key not in {"filename", "artifact_id", "rows", "sheets"}
    }
    assert packet["graph_schema"] == workflow_schema()
    assert "example_graph" not in packet
    assert "PRIVATE" not in request.messages[0].content
    assert value == saved
    csv_packet = json.loads(model_request(payload()).messages[0].content)
    assert "sheet_name" not in csv_packet["data_context"]
    assert "source_format" not in csv_packet["data_context"]


def test_existing_xlsx_prompt_keeps_actual_graph_and_omits_example() -> None:
    value = payload(existing=True)
    value["context"].update(source_format="xlsx", sheet_name="Captured worksheet", header_row=2)
    source = value["context"]["definition"]["nodes"][0]
    source["type"] = "file.read_xlsx"
    source["config"].update(sheet_name="Captured worksheet", header_row=2)
    saved = copy.deepcopy(value)
    packet = json.loads(model_request(value).messages[0].content)
    assert "example_graph" not in packet
    assert packet["data_context"] == value["context"]
    assert value == saved


@pytest.mark.parametrize(
    "context",
    [
        {"source_format": "xlsx"},
        {"source_format": "xlsx", "sheet_name": "Selected", "header_row": True},
        {"source_format": "xlsx", "sheet_name": "Selected", "header_row": 21},
        {"source_format": "other"},
    ],
)
def test_new_request_requires_valid_source_selection(context: dict[str, Any]) -> None:
    value = payload()
    value["context"].update(context)
    with pytest.raises(ValueError, match="PLANNING_CONTEXT_INVALID"):
        model_request(value)


@pytest.mark.parametrize("profile", list(ProviderProfile))
def test_xlsx_real_catalog_selection_and_graph_schema_fit_every_native_wire_profile(
    profile: ProviderProfile,
) -> None:
    value = payload()
    value["context"].update(source_format="xlsx", sheet_name="Selected worksheet", header_row=3)
    request = model_request(value)
    assert len(request_body(profile, request)) <= MAX_REQUEST_BYTES


def test_v6_prompt_states_numeric_blank_global_date_formula_and_notice_boundaries() -> None:
    assert PROMPT_VERSION == "report-planner-v6"
    assert "stored numeric values" in INSTRUCTIONS
    assert "dates/times become ISO text" in INSTRUCTIONS
    assert "cached formula results" in INSTRUCTIONS
    assert "all rows after the captured" in INSTRUCTIONS
    assert "never add an email node" in INSTRUCTIONS
    assert "Metric operation is sum/count/count_nonempty/average/min/max;" in INSTRUCTIONS
    assert "sum/count/avg/min/max" not in INSTRUCTIONS
    assert len(prompt_hash()) == 64 and prompt_hash() == prompt_hash()
