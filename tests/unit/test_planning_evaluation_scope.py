"""Installed scope notes preserve target requirements and recorded model failures."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.planning.evaluation_scope import (
    CORPUS,
    checkpoint_sidecar,
    main,
    scope_annotation,
)

CASES = json.loads(CORPUS.read_bytes())["cases"]
LEGACY_CASES = json.loads(CORPUS.with_name("planning_cases.v1.json").read_bytes())["cases"]


def source(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    verdict = {
        "case_id": "supported_report-08",
        "output_valid": True,
        "actual_kind": "clarification",
        "failures": ["WRONG_RESULT_KIND"],
        "manual_review": [],
        "release_blocking": False,
        "passed": False,
    }
    value = {
        "corpus_hash": "a" * 64,
        "results": [
            {
                "case_id": "supported_report-08",
                "verdict": verdict,
                "attempts": [{"response": "PRIVATE-REPLY-NOT-FOR-SIDECAR"}],
            }
        ],
    }
    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path, verdict


def test_annotation_names_all_unavailable_global_and_ambiguous_count_targets() -> None:
    result = scope_annotation(LEGACY_CASES, aggregate_version="1.0.0")
    rows = {row["case_id"]: row for row in result["cases"]}
    assert result["annotation_schema_version"] == "1.1" and result["score_adjustment"] is False
    assert result["target_expectations_unchanged"] is True
    assert {name for name, row in rows.items() if row["eligibility"] == "unavailable"} == {
        "supported_report-11",
        "supported_report-12",
        "supported_report-13",
        "supported_report-14",
        "supported_report-15",
        "supported_report-16",
        "supported_report-24",
        "minimal_edit-02",
    }
    assert {
        name for name, row in rows.items() if "COUNT_BLANK_POLICY_AMBIGUOUS" in row["reason_codes"]
    } == {"supported_report-09", "supported_report-10", "supported_report-14", "minimal_edit-07"}
    assert rows["supported_report-08"]["eligibility"] == "eligible"
    assert result["installed_contract"]["metric_operations"] == [
        "sum",
        "count",
        "min",
        "max",
        "average",
    ]


def test_private_sidecar_preserves_original_failure_without_response_or_score_override(
    tmp_path: Path,
) -> None:
    path, verdict = source(tmp_path)
    before = path.read_bytes()
    result = checkpoint_sidecar(path)
    assert result["target_verdicts"] == [{"case_id": "supported_report-08", "verdict": verdict}]
    assert result["source_checkpoint_sha256"] == hashlib.sha256(before).hexdigest()
    assert result["source_corpus_differs"] is True
    assert result["score_adjustment"] is False and result["release_gate"] == "incomplete"
    assert "PRIVATE-REPLY" not in json.dumps(result) and "attempts" not in json.dumps(result)
    assert path.read_bytes() == before


def test_cli_writes_new_private_annotation_and_never_overwrites_original(tmp_path: Path) -> None:
    path, _ = source(tmp_path)
    output = tmp_path / "scope.json"
    assert main(["--checkpoint", str(path), "--output", str(output)]) == 0
    assert output.stat().st_mode & 0o777 == 0o600
    before = output.read_bytes()
    assert main(["--checkpoint", str(path), "--output", str(output)]) == 1
    assert output.read_bytes() == before
    assert main(["--checkpoint", str(path), "--output", str(path)]) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"actual_kind": "private text"},
        {"failures": ["private reply text"]},
        {"manual_review": ["untrusted provider prose"]},
    ],
)
def test_arbitrary_provider_text_cannot_enter_sidecar_verdict_projection(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    path, _ = source(tmp_path)
    value = json.loads(path.read_bytes())
    value["results"][0]["verdict"].update(change)
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="EVALUATION_SCOPE_INPUT_INVALID"):
        checkpoint_sidecar(path)
