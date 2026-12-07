"""Draft previews can pin an executable prefix without altering the draft."""

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.runtime.repository import RunRepository
from conceptflowai.runtime.service import PreviewRequest, RunService, preview_through_node
from conceptflowai.workflows.documents import WorkflowDocumentError
from conceptflowai.workflows.models import WorkflowDraft
from conceptflowai.workflows.validation import validate_workflow
from tests.unit.test_connector_workflow import DIGEST
from tests.unit.test_connector_workflow import definition as connector_definition
from tests.unit.test_scheduling_service import settings

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/multi-merge.valid.json"


@pytest.fixture
def draft() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(FIXTURE.read_text())
    return document


def test_preview_through_merge_keeps_each_route_and_ignores_unfinished_continuation(
    draft: dict[str, Any],
) -> None:
    draft["nodes"][-1]["config"] = {}
    original = copy.deepcopy(draft)

    scoped = preview_through_node(draft, "merge")

    assert validate_workflow(scoped).valid
    assert scoped["nodes"] == draft["nodes"][:-1]
    assert scoped["edges"] == [edge for edge in draft["edges"] if edge["from"] != "merge"]
    assert scoped["outputs"] == {
        "result": {"source": "node", "node_id": "merge", "pointer": "/value"}
    }
    assert scoped["input_schema"] == draft["input_schema"]
    assert draft == original


def test_preview_removes_account_bindings_outside_its_scope(draft: dict[str, Any]) -> None:
    for node, alias in ((draft["nodes"][0], "read"), (draft["nodes"][-1], "write")):
        node["type"] = "connector.operation"
        node["config"] = {"connection_alias": alias}
    draft["connection_bindings"] = {"read": "first-grant", "write": "second-grant"}

    scoped = preview_through_node(draft, draft["entry_node_id"])

    assert scoped["connection_bindings"] == {"read": "first-grant"}
    assert [node["id"] for node in scoped["nodes"]] == [draft["entry_node_id"]]
    assert scoped["edges"] == []


@pytest.mark.parametrize(
    ("target", "code"),
    [
        ("matched", "PREVIEW_STEP_INSIDE_BRANCH"),
        ("condition", "PREVIEW_STEP_INVALID"),
        ("missing", "PREVIEW_STEP_INVALID"),
    ],
)
def test_preview_rejects_open_branches_and_invalid_targets(
    draft: dict[str, Any], target: str, code: str
) -> None:
    with pytest.raises(WorkflowDocumentError) as error:
        preview_through_node(draft, target)
    assert error.value.code == code


def test_scoped_preview_rejects_connector_write_before_admission() -> None:
    document = connector_definition("http.post_json")
    repository = Mock(spec=RunRepository)
    repository.preview.side_effect = lambda *args: args[-1](WorkflowDraft(definition=document))
    service = RunService(settings(), repository, installed_kernel(connector_broker_digest=DIGEST))

    with pytest.raises(KernelError) as error:
        service.preview(uuid4(), uuid4(), "token", PreviewRequest(through_node_id="request"), "key")
    assert error.value.code == "WORKFLOW_PREVIEW_READ_ONLY"
