"""Versioned table.filter contracts require installed code and a bounded profile."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.workflows.documents import publication_issues, publication_snapshot
from conceptflowai.workflows.portability import report_editor_ready
from conceptflowai.workflows.validation import node_manifests, validate_workflow

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "docs/contracts/table-filter-v1.schema.json"
CORPUS_PATH = ROOT / "docs/contracts/table-filter-v1.cases.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text())
CORPUS = json.loads(CORPUS_PATH.read_text())
WORKFLOW_CASES = json.loads(
    (ROOT / "packages/workflow-schema/fixtures/filter-cases.json").read_text()
)
FILTERED_FIXTURE = ROOT / "packages/workflow-schema/fixtures/filtered-sales-report.valid.json"


def test_filter_configuration_schema_and_installed_ports_match_agreed_contract() -> None:
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(SCHEMA)
    manifest = node_manifests()["table.filter", "1.0.0"]
    assert manifest["status"] == "implemented" and manifest["enabled_for_execution"] is True
    assert manifest["input_schema"] == SCHEMA["$defs"]["input"]
    assert manifest["output_schema"] == SCHEMA["$defs"]["output"]
    expected = {
        key: copy.deepcopy(value)
        for key, value in SCHEMA.items()
        if key not in {"$schema", "$id", "title", "$comment"}
    }
    expected["$defs"] = {
        key: value
        for key, value in expected["$defs"].items()
        if key in {"text_predicate", "decimal_predicate"}
    }
    assert manifest["config_schema"] == expected


def test_shared_filter_configuration_corpus_has_explicit_unique_expectations() -> None:
    assert set(CORPUS) == {"format", "cases", "ports"}
    assert CORPUS["format"] == "conceptflowai-table-filter-config-cases-v1"
    for name in ("cases", "ports"):
        assert isinstance(CORPUS[name], list) and CORPUS[name]
        identifiers: list[str] = []
        for case in CORPUS[name]:
            assert set(case) == (
                {"id", "valid", "config"} if name == "cases" else {"id", "port", "valid", "value"}
            )
            assert isinstance(case["id"], str) and case["id"].strip()
            assert type(case["valid"]) is bool
            if name == "ports":
                assert case["port"] in {"input", "output"}
            identifiers.append(case["id"])
        assert len(identifiers) == len(set(identifiers))
        assert {case["valid"] for case in CORPUS[name]} == {True, False}


@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda case: case["id"])
def test_shared_filter_configuration_schema_cases(case: dict[str, Any]) -> None:
    assert Draft202012Validator(SCHEMA).is_valid(case["config"]) is case["valid"]
    active = node_manifests()["table.filter", "1.0.0"]["config_schema"]
    assert Draft202012Validator(active).is_valid(case["config"]) is case["valid"]


@pytest.mark.parametrize("case", CORPUS["ports"], ids=lambda case: case["id"])
def test_shared_filter_port_schema_cases(case: dict[str, Any]) -> None:
    validator = Draft202012Validator(SCHEMA["$defs"][case["port"]])
    assert validator.is_valid(case["value"]) is case["valid"]


def test_filter_contract_requires_exact_installed_snapshot_before_execution() -> None:
    document = json.loads(FILTERED_FIXTURE.read_text())
    assert validate_workflow(document).valid
    missing = publication_issues(document, {})
    assert not missing.valid
    assert any(issue.code == "NODE_IMPLEMENTATION_UNAVAILABLE" for issue in missing.issues)
    kernel = installed_kernel()
    implementations = kernel.installed_implementations()
    assert ("table.filter", "1.0.0") in implementations
    snapshot = publication_snapshot(document, 1, implementations)
    assert kernel.verify_snapshot(
        snapshot.definition,
        snapshot.definition_hash,
        snapshot.execution_hash,
        snapshot.pinned_dependencies,
    ) == ("parse", "filter", "aggregate", "pdf", "download")
    altered = copy.deepcopy(snapshot.pinned_dependencies)
    next(dependency for dependency in altered if dependency["type"] == "table.filter")[
        "implementation_digest"
    ] = "0" * 64
    with pytest.raises(KernelError) as caught:
        kernel.verify_snapshot(
            snapshot.definition, snapshot.definition_hash, snapshot.execution_hash, altered
        )
    assert caught.value.code == "WORKFLOW_SNAPSHOT_MISMATCH"


def test_unknown_filter_version_remains_unavailable() -> None:
    document = json.loads(FILTERED_FIXTURE.read_text())
    document["nodes"][1]["type_version"] = "9.9.9"
    result = validate_workflow(document)
    assert not result.valid
    assert any(
        issue.code == "UNSUPPORTED_NODE" and issue.path == "/nodes/1" for issue in result.issues
    )


@pytest.mark.parametrize("case", WORKFLOW_CASES, ids=lambda case: case["name"])
def test_shared_filter_workflow_contract_and_server_publication_profile(
    case: dict[str, Any],
) -> None:
    result = validate_workflow(case["document"])
    assert result.valid is case["valid"]
    assert set(case["codes"]) <= {issue.code for issue in result.issues}
    publication = publication_issues(
        case["document"], installed_kernel().installed_implementations()
    )
    assert publication.valid is case["publishable"]
    assert report_editor_ready(case["document"]) is case["editor_ready"]
