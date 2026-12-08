import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.sdk import Workflow, WorkflowDocumentError, validate_definition
from conceptflowai.standalone import cli
from conceptflowai.workflows.documents import publication_issues

SCHEMA = {
    "type": "object",
    "properties": {"label": {"type": "string"}, "count": {"type": "integer"}},
    "required": ["label", "count"],
    "additionalProperties": False,
}


def new_workflow(key: str = "workspace/workflow") -> Workflow:
    return Workflow(key, name="Typed workflow", input_schema=SCHEMA)


def test_compile_is_deterministic_and_uses_the_canonical_contract() -> None:
    workflow = new_workflow().map_fields("rename", fields={"name": "label"}).map_fields("format")
    document = workflow.compile()
    assert validate_definition(document).valid
    assert (
        document
        == new_workflow()
        .map_fields("rename", fields={"name": "label"})
        .map_fields("format")
        .compile()
    )
    assert (
        document["workflow_id"]
        != new_workflow("other").map_fields("rename").compile()["workflow_id"]
    )
    assert document["edges"] == [{"from": "rename", "to": "format", "port": "success"}]
    assert document["nodes"][1]["inputs"]["value"]["node_id"] == "rename"
    assert document["nodes"][1]["config"]["input_schema"]["required"] == ["name"]
    assert document["outputs"]["result"]["node_id"] == "format"
    document["nodes"].clear()
    assert len(workflow.compile()["nodes"]) == 2


def test_sdk_action_compiles_but_needs_source_review_for_publication() -> None:
    document = (
        new_workflow()
        .action(
            "compute",
            source='def main(inputs):\n    return inputs["count"]',
            output_schema={"type": "integer"},
        )
        .compile()
    )
    implementations = installed_kernel(
        python_image_digest="sha256:" + "0" * 64
    ).installed_implementations()
    assert {issue.code for issue in publication_issues(document, implementations).issues} == {
        "PYTHON_REVIEW_REQUIRED",
    }


def test_sdk_compiles_parallel_dependencies_and_a_typed_join_result() -> None:
    document = (
        new_workflow()
        .parallel(max_steps=2, max_attempts=3)
        .map_fields("start")
        .map_fields("left", fields={"name": "label"}, after="start")
        .map_fields("right", fields={"total": "count"}, after="start")
        .join("collect", after=["right", "left"], trigger_rule="all_terminal")
        .map_fields("export")
        .compile()
    )
    assert document["policy"]["max_parallel_steps"] == 2
    assert document["policy"]["max_attempts"] == 3
    assert document["edges"] == [
        {"from": parent, "to": step, "port": "success"}
        for parent, step in [
            ("start", "left"),
            ("start", "right"),
            ("right", "collect"),
            ("left", "collect"),
            ("collect", "export"),
        ]
    ]
    assert document["nodes"][-1]["config"]["input_schema"]["required"] == ["results"]
    with pytest.raises(ValueError, match="distinct upstream"):
        new_workflow().map_fields("start").join("collect", after=["start", "start"])


def test_sdk_reuses_mapping_diagnostics() -> None:
    with pytest.raises(WorkflowDocumentError) as caught:
        new_workflow().map_fields("mapping", fields={"result": "missing"}).compile()
    assert "INVALID_FIELD_MAPPING" in {issue.code for issue in caught.value.issues}


def test_cli_compiles_and_validates_without_opening_a_workspace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    resolve_home = Mock(side_effect=AssertionError("Should not inspect the app home"))
    monkeypatch.setattr(cli, "_home", resolve_home)
    project = tmp_path / "workflow.py"
    project.write_text(
        "from conceptflowai.sdk import Workflow\n"
        f"workflow = Workflow('workspace/test', name='Test', input_schema={SCHEMA!r})\n"
        "workflow.map_fields('mapped')\n"
        "print('Loaded project')\n"
    )
    assert cli.main(["workflow", "compile", str(project)]) == 0
    command = capsys.readouterr()
    assert command.err == "Loaded project\n"
    document = json.loads(command.out)
    assert document["nodes"][0]["id"] == "mapped"
    compiled = tmp_path / "workflow.json"
    compiled.write_text(command.out)
    assert cli.main(["workflow", "validate", str(compiled)]) == 0
    assert json.loads(capsys.readouterr().out) == {"valid": True, "issues": []}
    document["nodes"][0]["config"]["fields"] = [{"source": "unknown", "target": "alias"}]
    compiled.write_text(json.dumps(document))
    assert cli.main(["workflow", "validate", str(compiled)]) == 2
    result = json.loads(capsys.readouterr().out)
    assert "INVALID_FIELD_MAPPING" in {issue["code"] for issue in result["issues"]}
    resolve_home.assert_not_called()


def test_cli_rejects_an_invalid_project_without_printing_partial_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "workflow.py"
    project.write_text("workflow = object()\n")
    assert cli.main(["workflow", "compile", str(project)]) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert "Define a Workflow named workflow" in result.err
