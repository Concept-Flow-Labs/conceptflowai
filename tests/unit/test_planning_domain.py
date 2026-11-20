"""Model text has no draft, credential, effect or registry authority."""

import copy
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.domain import (
    PlanningCompileError,
    PlanningContext,
    compile_candidate,
    decode_json,
    model_output_schema,
    result_hash,
)
from conceptflowai.planning.evaluation import EDIT_FIXTURE
from conceptflowai.workflows.documents import admit_draft


def definition(*, legacy: bool = False) -> dict[str, Any]:
    graph: dict[str, Any] = json.loads((Path(__file__).parents[2] / EDIT_FIXTURE).read_text())
    if not legacy:
        schema = graph["input_schema"]
        schema["properties"]["source_file"] = schema["properties"].pop("sales_file")
        schema["required"] = ["source_file"]
        graph["nodes"][0]["inputs"]["artifact_id"]["pointer"] = "/source_file"
    return graph


def response(payload: Any, *, mode: str = "create", token: str | None = None) -> dict[str, Any]:
    return {
        "response_schema_version": "1.0",
        "kind": "proposal",
        "summary": "Revenue by region.",
        "questions": [],
        "blockers": [],
        "assumptions": ["All rows in the selected CSV."],
        "capabilities_needed": ["fake.permission"],
        "proposed_change": {
            "mode": mode,
            "payload_json": json.dumps(payload),
            "draft_edit_token": token,
        },
    }


def compile(value: dict[str, Any], context: PlanningContext | None = None) -> Any:
    return compile_candidate(
        json.dumps(value),
        context or PlanningContext(uuid4()),
        installed_kernel().installed_implementations(),
    )


def test_create_proposal_is_validated_normalized_and_capabilities_recomputed() -> None:
    identifier = uuid4()
    candidate = response(definition())
    saved = copy.deepcopy(candidate)
    result = compile(
        candidate, PlanningContext(identifier, columns=("region", "product", "revenue"))
    )
    assert result.proposal.definition["workflow_id"] == "wf_" + identifier.hex
    assert result.proposal.definition["revision"] == 0
    assert "fake.permission" not in result.capabilities_needed
    assert result.capabilities_needed == ["artifact.read", "artifact.write"]
    assert result.proposal.changes
    assert len(result_hash(result)) == 64
    assert candidate == saved


@pytest.mark.parametrize("legacy", [False, True])
def test_patch_is_minimal_preserves_file_binding_ids_and_requires_captured_token(
    legacy: bool,
) -> None:
    identifier, token = uuid4(), str(uuid4())
    base = admit_draft(definition(legacy=legacy), identifier)
    context = PlanningContext(identifier, base, token)
    candidate = response(
        [
            {
                "op": "update_node_config",
                "node_id": "aggregate",
                "changes": {"group_by": ["product"]},
            }
        ],
        mode="patch",
        token=token,
    )
    result = compile(candidate, context)
    assert result.proposal.definition["input_schema"] == base["input_schema"]
    assert result.proposal.definition["nodes"][0] == base["nodes"][0]
    assert result.proposal.definition["ui"] == base["ui"]
    assert result.proposal.definition["nodes"][1]["config"]["group_by"] == ["product"]
    assert base["nodes"][1]["config"]["group_by"] == ["region"]
    candidate["proposed_change"]["draft_edit_token"] = str(uuid4())
    with pytest.raises(PlanningCompileError, match="PLANNING_DRAFT_CONFLICT"):
        compile(candidate, context)


def test_new_report_rejects_legacy_file_binding() -> None:
    with pytest.raises(PlanningCompileError) as caught:
        compile(response(definition(legacy=True)))
    assert any(issue.code == "PLANNING_PROFILE_UNSUPPORTED" for issue in caught.value.issues)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["nodes"][0]["inputs"].update(
            artifact_id={"source": "literal", "value": "private"}
        ),
        lambda d: d["nodes"][1]["config"]["metrics"][0].update(column="absent"),
        lambda d: d["nodes"][0]["config"].update(required_columns=["absent"]),
        lambda d: d["policy"].update(max_external_actions=1),
        lambda d: d["nodes"][2]["config"].update(template_id="arbitrary-html"),
        lambda d: d.update(outputs={"report": {"source": "literal", "value": "made-up"}}),
        lambda d: d["nodes"][1].update(type="email.send"),
        lambda d: d["policy"].update(max_parallel_steps=2),
    ],
)
def test_unavailable_or_fabricated_proposals_are_rejected(mutate: Any) -> None:
    document = definition()
    mutate(document)
    with pytest.raises(PlanningCompileError, match="PLANNING_PROPOSAL_INVALID"):
        compile(
            response(document), PlanningContext(uuid4(), columns=("region", "product", "revenue"))
        )


@pytest.mark.parametrize(
    "text",
    [
        '{"x":1,"x":2}',
        '{"x":NaN}',
        '{"x":1e9999}',
        "\ud800",
        "[" * 40 + "0" + "]" * 40,
        "x" * 65537,
    ],
)
def test_decoder_rejects_noncanonical_or_unbounded_model_json(text: str) -> None:
    with pytest.raises(PlanningCompileError, match="PLANNING_OUTPUT_INVALID"):
        decode_json(text)


def test_clarification_is_persistable_without_graph_or_self_reported_authority() -> None:
    candidate = response(None)
    candidate.update(
        kind="clarification",
        proposed_change=None,
        questions=[
            {
                "id": "revenue",
                "label": "Which column contains revenue?",
                "choices": ["net", "gross"],
                "required": True,
            }
        ],
    )
    result = compile(candidate)
    assert result.proposal is None and result.capabilities_needed == []
    candidate["questions"][0]["label"] = "What is your API key?"
    with pytest.raises(PlanningCompileError, match="PLANNING_UNSAFE_QUESTION"):
        compile(candidate)


def test_output_envelope_is_strict_and_all_properties_are_required() -> None:
    schema = model_output_schema()
    for item in [schema, *schema["$defs"].values()]:
        assert item["additionalProperties"] is False
        assert set(item["required"]) == set(item["properties"])


@pytest.mark.parametrize(
    ("index", "inputs"),
    [
        (0, {"artifact_id": {"source": "system", "key": "run_id"}}),
        (3, {"artifact_id": {"source": "input", "pointer": "/source_file"}}),
        (3, {"artifact_id": {"source": "node", "node_id": "parse", "pointer": "/table_artifact"}}),
    ],
)
def test_recipe_cannot_skip_or_substitute_dataflow(index: int, inputs: dict[str, Any]) -> None:
    document = definition()
    document["nodes"][index]["inputs"] = inputs
    with pytest.raises(PlanningCompileError, match="PLANNING_PROPOSAL_INVALID"):
        compile(response(document))


def test_clarification_cannot_solicit_secrets_inside_choices() -> None:
    candidate = response(None)
    candidate.update(
        kind="clarification",
        proposed_change=None,
        questions=[
            {
                "id": "setup",
                "label": "Choose a setup detail",
                "choices": ["Paste your API key", "Later"],
                "required": True,
            }
        ],
    )
    with pytest.raises(PlanningCompileError, match="PLANNING_UNSAFE_QUESTION"):
        compile(candidate)


def xlsx_definition(sheet_name: str = "Sales Q2", header_row: int = 3) -> dict[str, Any]:
    document = definition()
    document["nodes"][0]["type"] = "file.read_xlsx"
    document["nodes"][0]["config"].update(sheet_name=sheet_name, header_row=header_row)
    return document


def xlsx_context(**overrides: Any) -> PlanningContext:
    return PlanningContext(
        uuid4(),
        columns=("region", "product", "revenue"),
        source_format="xlsx",
        sheet_name=overrides.get("sheet_name", "Sales Q2"),
        header_row=overrides.get("header_row", 3),
    )


def test_xlsx_create_uses_exact_captured_source_selection_without_rewriting() -> None:
    context = xlsx_context()
    candidate = response(xlsx_definition())
    saved = copy.deepcopy(candidate)
    result = compile(candidate, context)
    assert result.proposal.definition["nodes"][0]["type"] == "file.read_xlsx"
    assert (
        result.proposal.definition["nodes"][0]["config"] == xlsx_definition()["nodes"][0]["config"]
    )
    assert result.proposal.definition["workflow_id"] == "wf_" + context.workflow_id.hex
    assert result.capabilities_needed == ["artifact.read", "artifact.write"]
    assert candidate == saved
    assert "Sales Q2" not in repr(context)


@pytest.mark.parametrize("graph_xlsx", [False, True])
def test_planner_cannot_substitute_a_different_captured_file_format(graph_xlsx: bool) -> None:
    context = PlanningContext(uuid4()) if graph_xlsx else xlsx_context()
    candidate = response(xlsx_definition() if graph_xlsx else definition())
    saved = copy.deepcopy(candidate)
    with pytest.raises(PlanningCompileError) as error:
        compile(candidate, context)
    assert error.value.code == "PLANNING_PROPOSAL_INVALID"
    assert any(issue.code == "PLANNING_SOURCE_MISMATCH" for issue in error.value.issues)
    assert candidate == saved


@pytest.mark.parametrize(
    "changes", [{"sheet_name": "Other sheet"}, {"sheet_name": "sales q2"}, {"header_row": 1}]
)
def test_xlsx_model_cannot_change_selected_sheet_or_header(changes: dict[str, Any]) -> None:
    document = xlsx_definition()
    document["nodes"][0]["config"].update(changes)
    with pytest.raises(PlanningCompileError) as error:
        compile(response(document), xlsx_context())
    assert any(issue.code == "PLANNING_SOURCE_MISMATCH" for issue in error.value.issues)


@pytest.mark.parametrize(
    "selection",
    [
        {"sheet_name": None},
        {"sheet_name": ""},
        {"header_row": True},
        {"header_row": 0},
        {"header_row": 21},
    ],
)
def test_xlsx_incomplete_or_invalid_captured_selection_cannot_authorize_a_proposal(
    selection: dict[str, Any],
) -> None:
    with pytest.raises(PlanningCompileError) as error:
        compile(response(xlsx_definition()), xlsx_context(**selection))
    assert any(issue.code == "PLANNING_CONTEXT_INVALID" for issue in error.value.issues)


def test_xlsx_edit_preserves_source_while_changing_only_aggregation() -> None:
    identifier, token = uuid4(), str(uuid4())
    base = admit_draft(xlsx_definition(), identifier)
    context = PlanningContext(
        identifier, base, token, ("region", "product", "revenue"), "xlsx", "Sales Q2", 3
    )
    operations = [
        {"op": "update_node_config", "node_id": "aggregate", "changes": {"group_by": ["product"]}}
    ]
    result = compile(response(operations, mode="patch", token=token), context)
    assert result.proposal.definition["nodes"][0] == base["nodes"][0]
    assert result.proposal.definition["nodes"][1]["config"]["group_by"] == ["product"]
    assert result.proposal.definition["ui"] == base["ui"]
    operations[0].update(node_id="parse", changes={"sheet_name": "Other sheet"})
    with pytest.raises(PlanningCompileError) as error:
        compile(response(operations, mode="patch", token=token), context)
    assert any(issue.code == "PLANNING_SOURCE_MISMATCH" for issue in error.value.issues)
    assert base["nodes"][0]["config"]["sheet_name"] == "Sales Q2"


def test_report_recipe_allows_one_source_only_and_preserves_immediate_dataflow() -> None:
    document = xlsx_definition()
    second_source = copy.deepcopy(definition()["nodes"][0])
    second_source["id"] = "second_parse"
    document["nodes"].insert(1, second_source)
    document["edges"][0]["to"] = "second_parse"
    document["edges"].insert(1, {"from": "second_parse", "port": "success", "to": "aggregate"})
    document["nodes"][2]["inputs"]["table_artifact"]["node_id"] = "second_parse"
    with pytest.raises(PlanningCompileError) as error:
        compile(response(document), xlsx_context())
    assert any(issue.code == "PLANNING_PROFILE_UNSUPPORTED" for issue in error.value.issues)
    document = xlsx_definition()
    document["nodes"][3]["inputs"]["artifact_id"] = {
        "source": "node",
        "node_id": "parse",
        "pointer": "/table_artifact",
    }
    with pytest.raises(PlanningCompileError) as error:
        compile(response(document), xlsx_context())
    assert any(issue.code == "PLANNING_DATAFLOW_UNSUPPORTED" for issue in error.value.issues)
