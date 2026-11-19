"""XLSX planner admission captures authorized metadata before reserving model usage."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.artifacts.formats import (
    CSV_MEDIA_TYPE,
    CSV_UPLOAD_PROFILE,
    XLSX_MEDIA_TYPE,
    XLSX_UPLOAD_PROFILE,
)
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.config import Settings
from conceptflowai.planning.prompts import request_for
from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.repository import PlanningRepository, PlanningSubmission
from conceptflowai.planning.service import (
    PlanningRequest,
    PlanningService,
    PlanningServiceError,
    planning_command,
)
from conceptflowai.workflows.documents import InstalledImplementation, admit_draft, canonical_hash
from conceptflowai.workflows.repository import WorkflowRepository
from tests.unit.test_planning_configuration import planning_configuration, synthetic_policy
from tests.unit.test_planning_domain import definition, xlsx_definition
from tests.unit.test_xlsx_selection import inspection, workbook_data


@pytest.fixture(autouse=True)
def forbid_provider_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    from conceptflowai.planning.providers import HttpPlanningProvider

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Planner admission may enqueue only, never dispatch a model")

    monkeypatch.setattr(HttpPlanningProvider, "generate", forbidden)
    monkeypatch.setattr(HttpPlanningProvider, "stream", forbidden)


@dataclass
class Harness:
    service: PlanningService
    repository: MagicMock
    artifacts: MagicMock
    workflows: MagicMock
    user_id: UUID
    workspace_id: UUID
    artifact_id: UUID
    artifact: SimpleNamespace


def harness() -> Harness:
    configuration = planning_configuration(planning_providers=(synthetic_policy(),))
    settings = SimpleNamespace(
        **configuration.model_dump(),
        report_nodes_enabled=True,
        provider_policies=configuration.provider_policies,
    )
    repository = MagicMock(spec=PlanningRepository)
    repository.replay.return_value = None
    artifacts = MagicMock(spec=ArtifactRepository)
    workflows = MagicMock(spec=WorkflowRepository)
    user, workspace, artifact_id = uuid4(), uuid4(), uuid4()
    artifact = SimpleNamespace(
        owner_user_id=user,
        workspace_id=workspace,
        state="READY",
        origin="UPLOAD",
        media_type=XLSX_MEDIA_TYPE,
        profile=XLSX_UPLOAD_PROFILE,
        file_name="PRIVATE_WORKBOOK_NAME.xlsx",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        preview=inspection(workbook_data(header=2, extra_sheet=True)),
    )
    artifacts.get.return_value = artifact
    implementations = {
        (name, "1.0.0"): InstalledImplementation(
            "1" * 64, {"template:sales_digest_v1": "2" * 64} if name == "report.render_pdf" else {}
        )
        for name in (
            "file.read_csv",
            "file.read_xlsx",
            "table.aggregate",
            "report.render_pdf",
            "artifact.output",
        )
    }
    return Harness(
        PlanningService(
            cast(Settings, settings), repository, workflows, artifacts, implementations
        ),
        repository,
        artifacts,
        workflows,
        user,
        workspace,
        artifact_id,
        artifact,
    )


def request(state: Harness, **changes: Any) -> PlanningRequest:
    values: dict[str, Any] = {
        "provider": "openai",
        "model": "exact-synthetic-model",
        "prompt": "Sum revenue by region across all rows.",
        "artifact_id": state.artifact_id,
        "sheet_name": "Sales",
        "header_row": 2,
        "allow_external_processing": True,
    }
    return PlanningRequest(**{**values, **changes})


def submit(state: Harness, value: PlanningRequest | None = None) -> PlanningSubmission:
    state.service.accept(
        state.user_id, state.workspace_id, value or request(state), "synthetic-key"
    )
    return cast(PlanningSubmission, state.repository.accept.call_args.args[4])


def draft(state: Harness, *, xlsx: bool = True) -> tuple[UUID, str, dict[str, Any]]:
    identifier, token = uuid4(), str(uuid4())
    document = admit_draft(xlsx_definition("Saved sheet", 3) if xlsx else definition(), identifier)
    state.workflows.get.return_value = (
        SimpleNamespace(workspace_id=state.workspace_id),
        SimpleNamespace(definition=document, draft_edit_token=token),
    )
    return identifier, token, document


def test_authorized_xlsx_submission_sends_only_exact_selected_metadata_and_consent() -> None:
    state = harness()
    saved = copy.deepcopy(state.artifact.preview)
    submission = submit(state)
    context = submission.input_payload["context"]
    assert (
        context["source_format"] == "xlsx"
        and context["sheet_name"] == "Sales"
        and context["header_row"] == 2
    )
    assert context["columns"] == ["region", "revenue"]
    assert submission.consent_scope == {
        "external_processing": True,
        "prompt": True,
        "current_draft": False,
        "csv_columns": False,
        "file_columns": True,
        "csv_rows": False,
        "worksheet_metadata": True,
        "file_rows": False,
    }
    encoded = json.dumps(submission.input_payload)
    assert "PRIVATE_" not in encoded
    assert str(state.artifact_id) not in encoded
    assert submission.input_metadata["artifact_id"] == str(state.artifact_id)
    wire = request_body(
        ProviderProfile.OPENAI_RESPONSES,
        request_for(
            submission.input_payload,
            model="exact-synthetic-model",
            max_output_tokens=4096,
            timeout_seconds=60,
        ),
    )
    assert b"PRIVATE_" not in wire and b"synthetic-private-key" not in wire
    assert str(state.artifact_id).encode() not in wire
    assert state.artifact.preview == saved
    state.artifacts.get.assert_called_once_with(state.user_id, state.artifact_id)
    state.workflows.get.assert_not_called()
    state.repository.accept.assert_called_once()


def test_model_submission_path_never_decompresses_workbook(monkeypatch: pytest.MonkeyPatch) -> None:
    import zipfile

    import openpyxl

    import conceptflowai.artifacts.xlsx_parser as parser_module

    state = harness()

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Planner API must use inspected metadata")

    monkeypatch.setattr(zipfile, "ZipFile", forbidden)
    monkeypatch.setattr(openpyxl, "load_workbook", forbidden)
    monkeypatch.setattr(parser_module, "parse", forbidden)
    assert submit(state).input_payload["context"]["columns"] == ["region", "revenue"]


@pytest.mark.parametrize(
    "changes",
    [
        {"owner_user_id": uuid4()},
        {"workspace_id": uuid4()},
        {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
        {"state": "SCAN_PENDING"},
        {"origin": "GENERATED"},
        {"media_type": "application/octet-stream"},
        {"profile": CSV_UPLOAD_PROFILE},
        {"preview": None},
    ],
)
def test_unavailable_or_mismatched_artifact_context_fails_before_budget(
    changes: dict[str, Any],
) -> None:
    state = harness()
    for name, value in changes.items():
        setattr(state.artifact, name, value)
    with pytest.raises(PlanningServiceError, match="PLANNING_CONTEXT_UNAVAILABLE"):
        submit(state)
    state.repository.accept.assert_not_called()


def test_missing_artifact_is_not_disclosed_and_cannot_reserve_budget() -> None:
    state = harness()
    state.artifacts.get.return_value = None
    with pytest.raises(PlanningServiceError, match="PLANNING_CONTEXT_UNAVAILABLE"):
        submit(state)
    state.repository.accept.assert_not_called()


@pytest.mark.parametrize(
    "selection,code",
    [
        ({"sheet_name": None}, "XLSX_SHEET_REQUIRED"),
        ({"sheet_name": "Other sheet"}, "XLSX_SHEET_NOT_FOUND"),
        ({"sheet_name": "sales"}, "XLSX_SHEET_NOT_FOUND"),
        ({"header_row": 20}, "XLSX_HEADER_ROW_UNAVAILABLE"),
    ],
)
def test_invalid_xlsx_selection_fails_before_budget(selection: dict[str, Any], code: str) -> None:
    state = harness()
    with pytest.raises(PlanningServiceError, match=code):
        submit(state, request(state, **selection))
    state.repository.accept.assert_not_called()


def test_unsupported_sheet_cannot_be_selected_for_planning() -> None:
    state = harness()
    state.artifact.preview["sheets"][0].update(
        eligible=False, error_code="XLSX_FORMULA_UNSUPPORTED"
    )
    with pytest.raises(PlanningServiceError, match="XLSX_SHEET_UNSUPPORTED"):
        submit(state)
    state.repository.accept.assert_not_called()


def test_external_processing_consent_precedes_private_context_lookup_and_budget() -> None:
    state = harness()
    with pytest.raises(PlanningServiceError, match="PLANNING_CONSENT_REQUIRED"):
        submit(state, request(state, allow_external_processing=False))
    state.artifacts.get.assert_not_called()
    state.repository.accept.assert_not_called()


def test_existing_xlsx_without_new_artifact_captures_saved_selection_without_rewriting_graph() -> (
    None
):
    state = harness()
    identifier, token, document = draft(state)
    saved = copy.deepcopy(document)
    submission = submit(
        state,
        PlanningRequest(
            provider="openai",
            model="exact-synthetic-model",
            prompt="Group by product.",
            workflow_id=identifier,
            draft_edit_token=token,
            allow_external_processing=True,
        ),
    )
    assert submission.input_payload["context"]["source_format"] == "xlsx"
    assert submission.input_payload["context"]["sheet_name"] == "Saved sheet"
    assert submission.input_payload["context"]["header_row"] == 3
    assert submission.input_payload["context"]["definition"] == saved == document
    assert (
        submission.target_workflow_id == identifier
        and submission.expected_draft_edit_token == token
    )
    assert (
        submission.consent_scope["worksheet_metadata"] and submission.consent_scope["current_draft"]
    )
    state.artifacts.get.assert_not_called()


@pytest.mark.parametrize(
    "selection", [{"sheet_name": "Other sheet", "header_row": 3}, {"header_row": 2}]
)
def test_existing_source_selection_cannot_change_without_validated_new_artifact(
    selection: dict[str, Any],
) -> None:
    state = harness()
    identifier, token, _ = draft(state)
    value = request(
        state,
        workflow_id=identifier,
        draft_edit_token=token,
        artifact_id=None,
        sheet_name=selection.get("sheet_name"),
        header_row=selection["header_row"],
    )
    with pytest.raises(PlanningServiceError):
        submit(state, value)
    state.repository.accept.assert_not_called()


@pytest.mark.parametrize("selection", [{"sheet_name": "Sales"}, {"header_row": 2}])
def test_nonworkbook_selection_cannot_be_silently_ignored(selection: dict[str, Any]) -> None:
    state = harness()
    with pytest.raises(PlanningServiceError):
        submit(
            state,
            request(
                state,
                artifact_id=None,
                sheet_name=selection.get("sheet_name"),
                header_row=selection.get("header_row", 1),
            ),
        )
    state.repository.accept.assert_not_called()


def test_selected_csv_clears_sheet_context_without_rewriting_existing_graph() -> None:
    state = harness()
    identifier, token, document = draft(state)
    state.artifact.media_type, state.artifact.profile = CSV_MEDIA_TYPE, CSV_UPLOAD_PROFILE
    state.artifact.preview = {"columns": ["region", "revenue"], "rows": [["PRIVATE_CSV_ROW", "1"]]}
    submission = submit(
        state,
        request(
            state, workflow_id=identifier, draft_edit_token=token, sheet_name=None, header_row=1
        ),
    )
    context = submission.input_payload["context"]
    assert (
        context["source_format"] == "csv"
        and context["sheet_name"] is None
        and context["header_row"] == 1
    )
    assert context["definition"] == document and document["nodes"][0]["type"] == "file.read_xlsx"
    assert (
        not submission.consent_scope["worksheet_metadata"]
        and submission.consent_scope["csv_columns"]
    )
    assert "PRIVATE_CSV_ROW" not in json.dumps(submission.input_payload)


@pytest.mark.parametrize("stale", [False, True])
def test_existing_draft_scope_and_token_are_checked_before_artifact_lookup_and_budget(
    stale: bool,
) -> None:
    state = harness()
    identifier, token, _ = draft(state)
    if stale:
        token = str(uuid4())
    else:
        state.workflows.get.return_value[0].workspace_id = uuid4()
    with pytest.raises(PlanningServiceError):
        submit(state, request(state, workflow_id=identifier, draft_edit_token=token))
    state.artifacts.get.assert_not_called()
    state.repository.accept.assert_not_called()


def test_legacy_csv_request_fingerprint_is_identical_when_new_fields_are_defaulted() -> None:
    selected = uuid4()
    legacy: dict[str, Any] = {
        "provider": "openai",
        "model": "exact-synthetic-model",
        "prompt": "Sum revenue.",
        "workflow_id": None,
        "draft_edit_token": None,
        "artifact_id": str(selected),
        "allow_external_processing": True,
    }
    implicit = PlanningRequest(**legacy)
    explicit = PlanningRequest(**legacy, sheet_name=None, header_row=1)
    assert planning_command(implicit) == planning_command(explicit) == legacy
    assert canonical_hash(planning_command(implicit)) == canonical_hash(legacy)
    first = PlanningRequest(**legacy, sheet_name="Sales", header_row=1)
    other = PlanningRequest(**legacy, sheet_name="Other", header_row=1)
    later = PlanningRequest(**legacy, sheet_name="Sales", header_row=2)
    assert (
        len({canonical_hash(planning_command(value)) for value in [implicit, first, other, later]})
        == 4
    )


@pytest.mark.parametrize("header", [True, 0, 21, 1.5])
def test_request_rejects_invalid_header_types_and_bounds(header: Any) -> None:
    with pytest.raises(ValidationError):
        PlanningRequest(
            provider="openai", model="exact-synthetic-model", prompt="Report", header_row=header
        )


def test_exact_saved_selection_can_be_repeated_without_inspecting_a_new_artifact() -> None:
    state = harness()
    identifier, token, document = draft(state)
    submission = submit(
        state,
        request(
            state,
            workflow_id=identifier,
            draft_edit_token=token,
            artifact_id=None,
            sheet_name="Saved sheet",
            header_row=3,
        ),
    )
    assert submission.input_payload["context"]["sheet_name"] == "Saved sheet"
    assert submission.input_payload["context"]["header_row"] == 3
    assert submission.input_payload["context"]["definition"] == document
    state.artifacts.get.assert_not_called()
