"""Registered version edits preserve draft structure and reviewed change visibility."""

import copy
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.domain import PlanningContext, compile_candidate, describe_changes
from conceptflowai.workflows.documents import (
    PatchRequest,
    WorkflowDocumentError,
    admit_draft,
    apply_operations,
)
from conceptflowai.workflows.validation import validate_workflow, workflow_definition_hash

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/sales-report.valid.json"


def version_edit(node_id: str = "aggregate", version: str = "1.1.0") -> dict[str, Any]:
    return {"op": "set_node_version", "node_id": node_id, "type_version": version}


@pytest.fixture
def document() -> dict[str, Any]:
    return admit_draft(json.loads(FIXTURE.read_text()), uuid4())


def apply(document: dict[str, Any], *operations: dict[str, Any]) -> dict[str, Any]:
    request = PatchRequest.model_validate({"operations": list(operations)})
    return apply_operations(document, request.operations)[0]


def test_registered_version_change_preserves_every_other_draft_field(
    document: dict[str, Any],
) -> None:
    original = copy.deepcopy(document)
    expected = copy.deepcopy(document)
    expected["nodes"][1]["type_version"] = "1.1.0"
    upgraded = apply(document, version_edit())
    assert upgraded == expected
    assert document == original
    assert validate_workflow(upgraded).valid
    assert workflow_definition_hash(upgraded) != workflow_definition_hash(document)
    assert apply(upgraded, version_edit(version="1.0.0")) == original


def test_global_nonempty_upgrade_is_one_atomic_patch_without_node_recreation(
    document: dict[str, Any],
) -> None:
    original = copy.deepcopy(document)
    configuration = {
        "group_by": [],
        "metrics": [{"column": "revenue", "operation": "count_nonempty", "output": "count"}],
    }
    upgraded = apply(
        document,
        version_edit(),
        {"op": "update_node_config", "node_id": "aggregate", "changes": configuration},
    )
    expected = copy.deepcopy(original)
    expected["nodes"][1]["type_version"] = "1.1.0"
    expected["nodes"][1]["config"].update(configuration)
    assert upgraded == expected
    assert document == original
    assert validate_workflow(upgraded).valid
    downgraded = apply(upgraded, version_edit(version="1.0.0"))
    assert downgraded["nodes"][1]["config"] == upgraded["nodes"][1]["config"]
    assert not validate_workflow(downgraded).valid  # Never silently repairs incompatible settings.


@pytest.mark.parametrize(
    "operation,code,status",
    [
        (version_edit(version="9.9.9"), "UNSUPPORTED_NODE_VERSION", 422),
        (version_edit(node_id="parse"), "UNSUPPORTED_NODE_VERSION", 422),
        (version_edit(node_id="missing"), "UNKNOWN_NODE", 409),
    ],
)
def test_version_registration_is_scoped_to_existing_node_type_and_batch_is_atomic(
    document: dict[str, Any], operation: dict[str, Any], code: str, status: int
) -> None:
    original = copy.deepcopy(document)
    with pytest.raises(WorkflowDocumentError) as error:
        apply(document, {"op": "set_metadata", "name": "Must not survive"}, operation)
    assert error.value.code == code and error.value.status == status
    assert document == original


@pytest.mark.parametrize("value", [None, True, False, 1, 1.1, [], {}, "", "x" * 51])
def test_version_edit_requires_a_bounded_strict_string(value: Any) -> None:
    operation = {**version_edit(), "type_version": value}
    with pytest.raises(ValidationError):
        PatchRequest.model_validate({"operations": [operation]})


@pytest.mark.parametrize(
    "operation",
    [
        {"op": "set_node_version", "node_id": "aggregate"},
        {"op": "set_node_version", "type_version": "1.1.0"},
        {**version_edit(), "type": "artifact.output"},
        {**version_edit(), "workflow_id": "foreign"},
        {**version_edit(), "node_id": "../aggregate"},
    ],
)
def test_version_edit_cannot_change_type_identity_or_arbitrary_fields(
    operation: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        PatchRequest.model_validate({"operations": [operation]})


def test_version_only_review_exposes_old_and_new_version_without_fake_add_remove(
    document: dict[str, Any],
) -> None:
    upgraded = apply(document, version_edit())
    changes = describe_changes(document, upgraded)
    assert len(changes) == 1
    assert changes[0].kind == "settings"
    assert changes[0].label == document["nodes"][1]["label"] + ": type version"
    assert changes[0].before == "1.0.0" and changes[0].after == "1.1.0"
    assert describe_changes(upgraded, upgraded) == []


def test_reviewed_version_patch_compiles_without_changing_node_order_or_layout(
    document: dict[str, Any],
) -> None:
    token = str(uuid4())
    context = PlanningContext(
        UUID(document["workflow_id"][3:]), document, token, columns=("region", "product", "revenue")
    )
    response = {
        "response_schema_version": "1.0",
        "kind": "proposal",
        "summary": "Upgrade the calculation step's registered version.",
        "questions": [],
        "blockers": [],
        "assumptions": ["Keep all existing report behavior."],
        "capabilities_needed": [],
        "proposed_change": {
            "mode": "patch",
            "payload_json": json.dumps([version_edit()]),
            "draft_edit_token": token,
        },
    }
    result = compile_candidate(
        json.dumps(response), context, installed_kernel().installed_implementations()
    )
    assert result.proposal is not None
    assert result.proposal.definition == apply(document, version_edit())
    assert result.proposal.operations == [version_edit()]
    assert result.proposal.draft_edit_token == token
    assert result.proposal.changes[0].before == "1.0.0"
    assert result.proposal.changes[0].after == "1.1.0"
