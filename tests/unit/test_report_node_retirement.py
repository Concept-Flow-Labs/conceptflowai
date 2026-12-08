"""Retired reports remain loadable as records and cannot start new work."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.service import PlanningRequest, PlanningService, PlanningServiceError
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.runtime.service import RunAdmissionLimits, prepare_run
from conceptflowai.workflows.documents import CreateWorkflowRequest, WorkflowDocumentError
from conceptflowai.workflows.repository import RevisionRecord
from conceptflowai.workflows.service import WorkflowService
from conceptflowai.workflows.validation import RETIRED_REPORT_NODE_TYPES, _contract_path

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/sales-report.valid.json"
ACTIVE_NODE_TYPES = {
    "python.function",
    "connector.operation",
    "ai.analyze",
    "data.map_fields",
    "logic.if",
    "logic.join",
    "logic.match",
    "logic.merge",
}


def test_only_supported_types_are_advertised_and_installed() -> None:
    registry = json.loads(_contract_path("manifests.json").read_text())
    assert {node["type"] for node in registry["nodes"]} == ACTIVE_NODE_TYPES
    assert {node["type"] for node in registry["retired_nodes"]} == RETIRED_REPORT_NODE_TYPES
    kernel = installed_kernel(
        python_image_digest="sha256:" + "a" * 64,
        connector_broker_digest="b" * 64,
        ai_node_model="synthetic-model",
    )
    assert {kind for kind, _version in kernel.installed_implementations()} == ACTIVE_NODE_TYPES


@pytest.mark.parametrize("kind", sorted(RETIRED_REPORT_NODE_TYPES))
def test_create_and_run_reject_each_retired_type(kind: str) -> None:
    definition = json.loads(FIXTURE.read_text())
    definition["nodes"] = [
        {
            "type": kind,
            **{key: value for key, value in definition["nodes"][0].items() if key != "type"},
        }
    ]
    repository = Mock()

    def create(*args: Any) -> Any:
        return args[4](uuid4())

    repository.create.side_effect = create
    service = WorkflowService(repository)
    with pytest.raises(WorkflowDocumentError, match="retired") as caught:
        service.create(
            uuid4(),
            uuid4(),
            CreateWorkflowRequest(name="Retired report", definition=definition),
            "create",
        )
    assert caught.value.code == "WORKFLOW_NODE_RETIRED"
    assert caught.value.issues[0].path == "/nodes/0/type"

    with pytest.raises(KernelError) as blocked:
        prepare_run(
            cast(RevisionRecord, SimpleNamespace(definition=definition)),
            {},
            installed_kernel(),
            RunAdmissionLimits(),
        )
    assert blocked.value.code == "WORKFLOW_NODE_RETIRED"


def test_workflow_planning_cannot_submit_a_retired_report() -> None:
    repository = Mock()
    repository.replay.return_value = None
    service = PlanningService(Mock(), repository, Mock(), {})
    request = PlanningRequest(provider="example", model="example", prompt="Create a report")

    with pytest.raises(PlanningServiceError) as caught:
        service.accept(uuid4(), uuid4(), request, "retired")
    assert caught.value.code == "REPORT_PLANNING_RETIRED"
    repository.accept.assert_not_called()
