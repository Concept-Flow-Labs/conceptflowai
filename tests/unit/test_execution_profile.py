"""Portable graph validity never silently widens installed runtime semantics."""

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest

from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.workflows.documents import publication_issues
from conceptflowai.workflows.profiles import linear_execution_issues
from conceptflowai.workflows.validation import ValidationResult

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/sales-report.valid.json"


@pytest.fixture
def definition() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())  # type: ignore[no-any-return]


def test_installed_linear_report_profile_remains_supported(definition: dict[str, Any]) -> None:
    assert linear_execution_issues(definition) == ()


@pytest.mark.parametrize("change", ["branch", "cycle", "disconnected", "port", "merge"])
def test_profile_refuses_unsafe_scheduler_shapes_before_ordering(
    definition: dict[str, Any], change: str
) -> None:
    if change == "branch":
        definition["edges"].append({"from": "parse", "port": "true", "to": "pdf"})
    elif change == "cycle":
        definition["edges"][-1]["to"] = "parse"
    elif change == "disconnected":
        definition["edges"].pop(1)
    elif change == "port":
        definition["edges"][0]["port"] = "false"
    else:
        definition["nodes"][1]["type"] = "logic.merge"
    assert linear_execution_issues(definition)
    # Even if the portable validator accepts a richer shape, ordering must fail
    # before building the lossy {source: target} mapping or walking a cycle.
    with (
        patch("conceptflowai.runtime.kernel.validate_workflow", return_value=ValidationResult(())),
        pytest.raises(KernelError) as error,
    ):
        ExecutionKernel._order(definition)
    assert error.value.code == "NODE_PROFILE_UNSUPPORTED"


@pytest.mark.parametrize("location", ["input", "output"])
@pytest.mark.parametrize(
    "binding",
    [
        {"source": "input", "pointer": "/sales_file", "optional": True, "default": "fallback"},
        {"source": "input", "pointer": "/sales_file", "default": "fallback"},
        {"source": "iteration", "pointer": "/item"},
        {"source": "system", "key": "scheduled_occurrence_time"},
    ],
)
def test_profile_refuses_unimplemented_binding_semantics_at_every_boundary(
    definition: dict[str, Any], location: str, binding: dict[str, Any]
) -> None:
    if location == "input":
        definition["nodes"][0]["inputs"]["artifact_id"] = binding
        expected_path = "/nodes/0/inputs/artifact_id"
    else:
        definition["outputs"]["report"] = binding
        expected_path = "/outputs/report"
    issues = linear_execution_issues(definition)
    assert any(issue.path == expected_path for issue in issues)
    with patch(
        "conceptflowai.workflows.documents.validate_workflow", return_value=ValidationResult(())
    ):
        blocked = publication_issues(definition)
    assert any(issue.code == "EXECUTION_PROFILE_UNSUPPORTED" for issue in blocked.issues)


def test_profile_allows_existing_run_id_binding_and_never_mutates_definition(
    definition: dict[str, Any],
) -> None:
    definition["outputs"]["reference"] = {"source": "system", "key": "run_id"}
    before = copy.deepcopy(definition)
    assert linear_execution_issues(definition) == ()
    assert definition == before


def test_valid_conditional_contract_cannot_silently_use_the_linear_runtime() -> None:
    from conceptflowai.workflows.documents import InstalledImplementation
    from conceptflowai.workflows.validation import node_manifests, validate_workflow

    path = FIXTURE.parent / "branch-report.valid.json"
    advanced = json.loads(path.read_text())
    assert validate_workflow(advanced).valid
    installed = {key: InstalledImplementation("1" * 64) for key in node_manifests()}
    assert any(
        issue.code == "EXECUTION_PROFILE_UNSUPPORTED"
        for issue in publication_issues(advanced, installed).issues
    )
    with pytest.raises(KernelError) as error:
        ExecutionKernel().validate_inputs(advanced, {})
    assert error.value.code == "NODE_PROFILE_UNSUPPORTED"


def test_valid_optional_contract_cannot_bypass_installed_binding_support(
    definition: dict[str, Any],
) -> None:
    from conceptflowai.workflows.validation import validate_workflow

    definition["nodes"][0]["inputs"]["artifact_id"].update(
        optional=True, default="unavailable-source"
    )
    assert validate_workflow(definition).valid
    with pytest.raises(KernelError) as error:
        ExecutionKernel().validate_inputs(definition, {"sales_file": "fixture"})
    assert error.value.code == "NODE_PROFILE_UNSUPPORTED"


def test_terminal_branch_checks_workflow_input_and_requires_both_routes() -> None:
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.workflows.validation import validate_workflow

    conditional = json.loads(FIXTURE.with_name("conditional.valid.json").read_text())
    conditional["nodes"][1]["config"]["condition"]["left"] = {"source": "input", "pointer": "/text"}
    kernel = installed_kernel(include_reports=False, ai_node_model="gpt-test-2026-01-15")
    assert publication_issues(conditional, kernel.installed_implementations()).valid
    assert kernel.resolve_node_inputs(conditional, "condition", {"text": "match"}, {}, uuid4()) == {
        "selected_port": "true"
    }
    conditional["outputs"]["result"]["node_id"] = "matched"
    conditional["outputs"]["result"]["pointer"] = "/value"
    assert "BINDING_NOT_AVAILABLE" in {
        issue.code for issue in validate_workflow(conditional).issues
    }
    conditional["edges"][2]["port"] = "true"
    assert "INVALID_BRANCH" in {issue.code for issue in validate_workflow(conditional).issues}


def test_multi_conditions_and_merge_validate_types_and_resolve_only_the_chosen_binding() -> None:
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.workflows.validation import validate_workflow

    document = json.loads(FIXTURE.with_name("multi-merge.valid.json").read_text())
    kernel = installed_kernel(include_reports=False, ai_node_model="gpt-test-2026-01-15")
    assert publication_issues(document, kernel.installed_implementations()).valid
    inputs, run_id = {"text": "match"}, uuid4()
    assert kernel.resolve_node_inputs(
        document, "condition", inputs, {"analyze": {"value": "match"}}, run_id
    ) == {"selected_port": "case_1"}
    assert kernel.resolve_node_inputs(
        document,
        "merge",
        inputs,
        {"condition": {"selected_port": "case_1"}, "matched": {"value": "chosen"}},
        run_id,
    ) == {"value": "chosen"}
    document["nodes"][5]["inputs"]["case_1_value"]["node_id"] = "followup"
    assert "BINDING_SCOPE_MISMATCH" in {issue.code for issue in validate_workflow(document).issues}
    document["nodes"][1]["config"]["cases"][1]["value"] = "match"
    assert "DUPLICATE_MATCH_CASE" in {issue.code for issue in validate_workflow(document).issues}
    document["nodes"][1]["config"]["cases"][1]["value"] = 5
    assert "CONDITION_TYPE_MISMATCH" in {issue.code for issue in validate_workflow(document).issues}
