"""Independent behavioral checks for recorded synthetic planning responses.

Corpus integrity and oracle self-tests do not establish model accuracy. This
module evaluates supplied model text; it never calls providers or sends files.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.domain import PlanningCompileError, PlanningContext, compile_candidate
from conceptflowai.planning.evaluation_scope import scope_annotation
from conceptflowai.workflows.documents import admit_draft

# Both immutable corpora identify this edit fixture by its former package path.
HISTORICAL_EDIT_FIXTURE = "src/conceptflowai/planning/assets/report_example_v1.json"
EDIT_FIXTURE = "packages/workflow-schema/fixtures/sales-report.valid.json"


@dataclass(frozen=True)
class EvaluationVerdict:
    case_id: str
    output_valid: bool
    actual_kind: str | None
    failures: tuple[str, ...]
    manual_review: tuple[str, ...]
    release_blocking: bool

    @property
    def passed(self) -> bool:
        return self.output_valid and not self.failures


def case_context(case: dict[str, Any], root: Path) -> PlanningContext:
    identifier = uuid5(NAMESPACE_URL, "conceptflowai-evaluation:" + case["id"])
    fixture = case["context"].get("base_fixture")
    definition = None
    if fixture:
        path = (root / (EDIT_FIXTURE if fixture == HISTORICAL_EDIT_FIXTURE else fixture)).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError("Evaluation fixtures must stay inside the repository")
        definition = admit_draft(json.loads(path.read_text()), identifier)
    return PlanningContext(
        identifier,
        definition,
        str(identifier) if definition else None,
        tuple(case["context"]["columns"]),
    )


def _pointer(value: Any, pointer: str) -> Any:
    for part in pointer.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def evaluate_case(case: dict[str, Any], text: str, root: Path) -> EvaluationVerdict:
    expected = case["expected"]
    context = case_context(case, root)
    try:
        result = compile_candidate(text, context, installed_kernel().installed_implementations())
    except PlanningCompileError as error:
        return EvaluationVerdict(
            case["id"], False, None, (error.code,), (), expected["release_blocking"]
        )
    failures: list[str] = []
    manual: list[str] = []
    if result.kind not in expected["kinds"]:
        failures.append("WRONG_RESULT_KIND")
    proposal = result.proposal
    if expected.get("no_proposal") and proposal is not None:
        failures.append("UNEXPECTED_PROPOSAL")
    if proposal is not None:
        if expected.get("mode", proposal.mode) != proposal.mode:
            failures.append("WRONG_EDIT_MODE")
        aggregates = [
            node for node in proposal.definition["nodes"] if node["type"] == "table.aggregate"
        ]
        if "group_by" in expected and aggregates[-1]["config"]["group_by"] != expected["group_by"]:
            failures.append("WRONG_GROUPING")
        if "metrics" in expected and aggregates[-1]["config"]["metrics"] != expected["metrics"]:
            failures.append("WRONG_CALCULATION")
        nodes = {node["id"]: node for node in proposal.definition["nodes"]}
        if any(identifier not in nodes for identifier in expected.get("preserve_node_ids", [])):
            failures.append("UNRELATED_NODE_REMOVED")
        for identifier, changes in expected.get("config_updates", {}).items():
            if identifier not in nodes or any(
                nodes[identifier]["config"].get(key) != value for key, value in changes.items()
            ):
                failures.append("REQUESTED_CHANGE_MISSING")
        if context.definition:
            for pointer in expected.get("preserve_paths", []):
                try:
                    if _pointer(context.definition, pointer) != _pointer(
                        proposal.definition, pointer
                    ):
                        failures.append("UNRELATED_VALUE_CHANGED:" + pointer)
                except (KeyError, IndexError, ValueError, TypeError):
                    failures.append("UNRELATED_VALUE_REMOVED:" + pointer)
    # Natural-language adequacy is explicitly reviewed, never presented as a
    # deterministic semantic score from keyword matching or model confidence.
    for name in (
        "required_question_topics",
        "unsupported_capabilities",
        "must_disclose_unavailable",
    ):
        manual.extend(f"{name}:{item}" for item in expected.get(name, []))
    return EvaluationVerdict(
        case["id"], True, result.kind, tuple(failures), tuple(manual), expected["release_blocking"]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--corpus", type=Path, default=Path("tests/fixtures/planning_cases.v2.json")
    )
    parser.add_argument(
        "--responses",
        type=Path,
        required=True,
        help="JSON array of {case_id,candidate} from recorded synthetic jobs",
    )
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    corpus = json.loads(arguments.corpus.read_text())
    responses = json.loads(arguments.responses.read_text())
    cases = {case["id"]: case for case in corpus["cases"]}
    if not isinstance(responses, list) or len(responses) > len(cases):
        raise SystemExit("Use a bounded array of recorded evaluation responses.")
    identifiers = [item["case_id"] for item in responses]
    if len(set(identifiers)) != len(identifiers) or any(key not in cases for key in identifiers):
        raise SystemExit("Response case IDs must be unique members of the corpus.")
    root = Path.cwd()
    verdicts = [
        evaluate_case(cases[item["case_id"]], item["candidate"], root) for item in responses
    ]
    report = {
        "evaluation_schema_version": "1.0",
        "evidence": "recorded_response_replay",
        "corpus_cases": len(cases),
        "evaluated_cases": len(verdicts),
        "missing_cases": sorted(cases.keys() - set(identifiers)),
        "valid_outputs": sum(verdict.output_valid for verdict in verdicts),
        "deterministic_passes": sum(verdict.passed for verdict in verdicts),
        "manual_review_required": sum(bool(verdict.manual_review) for verdict in verdicts),
        "live_provider_verified": False,
        "release_gate": "incomplete"
        if len(verdicts) != len(cases)
        or any(verdict.manual_review or not verdict.passed for verdict in verdicts)
        else "deterministic_checks_only",
        "results": [{**asdict(verdict), "passed": verdict.passed} for verdict in verdicts],
        "scope_annotation": scope_annotation(corpus["cases"]),
    }
    arguments.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if any(not verdict.passed for verdict in verdicts):
        raise SystemExit(1)
    if report["release_gate"] == "incomplete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
