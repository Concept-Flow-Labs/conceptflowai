import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import NodeContext
from conceptflowai.workflows.documents import publication_snapshot
from conceptflowai.workflows.validation import validate_workflow

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/map-fields.valid.json"


@pytest.fixture
def definition() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(FIXTURE.read_text())
    return document


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("include_note", [False, True])
def test_field_mapping_runs_with_builtin_runtime(
    definition: dict[str, Any], automatic: bool, include_note: bool
) -> None:
    if automatic:
        definition["nodes"][0]["config"].pop("fields")
    else:
        definition["nodes"][0]["config"]["fields"].append({"source": "note", "target": "memo"})
    kernel = installed_kernel()
    snapshot = publication_snapshot(definition, 1, kernel.installed_implementations())
    assert kernel.verify_snapshot(
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    ) == ("map",)
    sample: dict[str, Any] = {"reference": "record", "count": 3}
    expected: dict[str, Any] = {"id": "record", "count": 3}
    if include_note:
        sample["note"] = "Optional"
        expected["memo"] = "Optional"
    context = NodeContext(uuid4(), uuid4(), uuid4(), uuid4())
    resolved = kernel.resolve_node_inputs(snapshot.definition, "map", sample, {}, context.run_id)
    result = kernel.execute_node(snapshot.definition, "map", resolved, context)
    assert kernel.resolve_outputs(snapshot.definition, sample, {"map": result}, context.run_id) == {
        "result": sample if automatic else expected
    }


@pytest.mark.parametrize(
    "fields",
    [
        [{"source": "unknown", "target": "other"}],
        [{"source": "reference", "target": "id"}, {"source": "count", "target": "id"}],
    ],
)
def test_field_mapping_rejects_undeclared_or_duplicate_fields(
    definition: dict[str, Any], fields: list[dict[str, str]]
) -> None:
    definition["nodes"][0]["config"]["fields"] = fields
    assert "INVALID_FIELD_MAPPING" in {issue.code for issue in validate_workflow(definition).issues}
