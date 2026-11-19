"""Versioned installed-profile notes, independent of provider answers or scores.

These notes explain target-product oracles that the installed report contract
cannot yet satisfy. They never change target verdicts, feed model prompts, remove
cases from a denominator, or grant a release pass.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.validation import node_manifests

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "tests/fixtures/planning_cases.v2.json"
MAX_CHECKPOINT_BYTES = 33_554_432


def _contains(value: Any, key: str, wanted: Any) -> bool:
    if isinstance(value, dict):
        return value.get(key, object()) == wanted or any(
            _contains(child, key, wanted) for child in value.values()
        )
    return isinstance(value, list) and any(_contains(child, key, wanted) for child in value)


def _operations(value: Any) -> set[str]:
    if isinstance(value, dict):
        found = (
            {value["operation"]}
            if {"column", "operation", "output"}.issubset(value)
            and isinstance(value["operation"], str)
            else set()
        )
        return found.union(*(_operations(child) for child in value.values()))
    if isinstance(value, list):
        return set().union(*(_operations(child) for child in value))
    return set()


def scope_annotation(
    cases: list[dict[str, Any]], *, aggregate_version: str = "1.1.0"
) -> dict[str, Any]:
    schema = node_manifests()["table.aggregate", aggregate_version]["config_schema"]["properties"]
    contract = {
        "aggregate_type_version": aggregate_version,
        "count_nonempty_policy": "skip_blank_strings" if aggregate_version == "1.1.0" else None,
        "minimum_group_columns": schema["group_by"].get("minItems", 0),
        "null_policy": schema["null_policy"]["const"],
        "metric_operations": schema["metrics"]["items"]["properties"]["operation"]["enum"],
    }
    rows = []
    for case in cases:
        reasons = []
        unavailable = contract["minimum_group_columns"] > 0 and _contains(
            case["expected"], "group_by", []
        )
        if unavailable:
            reasons.append("GLOBAL_AGGREGATION_UNAVAILABLE")
        if _operations(case["expected"]) - set(contract["metric_operations"]):
            unavailable = True
            reasons.append("METRIC_OPERATION_UNAVAILABLE")
        if (
            contract["null_policy"] == "reject"
            and _contains(case["expected"], "operation", "count")
            and re.search(r"non-?empty", case["prompt"], re.IGNORECASE)
        ):
            reasons.append(
                "COUNT_BLANK_POLICY_AMBIGUOUS"
                if aggregate_version == "1.0.0"
                else "COUNT_NONEMPTY_ORACLE_VERSION_MISMATCH"
            )
        rows.append(
            {
                "case_id": case["id"],
                "eligibility": "unavailable"
                if unavailable
                else "policy_review"
                if reasons
                else "eligible",
                "reason_codes": reasons,
            }
        )
    return {
        "annotation_schema_version": "1.1",
        "installed_profile": "manual-grouped-report-v1"
        if aggregate_version == "1.0.0"
        else "manual-report-v2",
        "installed_contract": contract,
        "installed_contract_hash": canonical_hash(contract),
        "target_expectations_unchanged": True,
        "score_adjustment": False,
        "cases": rows,
    }


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in items}) != len(items):
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    return dict(items)


def _checkpoint(path: Path) -> tuple[dict[str, Any], str]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > MAX_CHECKPOINT_BYTES
        ):
            raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
        data = source.read(MAX_CHECKPOINT_BYTES + 1)
    if len(data) > MAX_CHECKPOINT_BYTES:
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    value = json.loads(data, object_pairs_hook=_pairs)
    if not isinstance(value, dict):
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    return value, hashlib.sha256(data).hexdigest()


def _verdict(value: Any, case: dict[str, Any]) -> dict[str, Any] | None:
    if value is None:
        return None
    keys = {
        "case_id",
        "output_valid",
        "actual_kind",
        "failures",
        "manual_review",
        "release_blocking",
        "passed",
    }
    if (
        not isinstance(value, dict)
        or set(value) != keys
        or value["case_id"] != case["id"]
        or any(
            type(value[key]) is not bool for key in ("output_valid", "release_blocking", "passed")
        )
        or value["actual_kind"]
        not in (None, "proposal", "clarification", "unsupported", "explanation")
        or not isinstance(value["failures"], list)
        or len(value["failures"]) > 100
        or any(
            not isinstance(code, str)
            or re.fullmatch(r"[A-Z][A-Z0-9_]*(?::/[A-Za-z0-9_~/.-]+)?", code) is None
            or len(code) > 500
            for code in value["failures"]
        )
    ):
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    allowed = {
        f"{name}:{item}"
        for name in (
            "required_question_topics",
            "unsupported_capabilities",
            "must_disclose_unavailable",
        )
        for item in case["expected"].get(name, [])
    }
    if (
        not isinstance(value["manual_review"], list)
        or len(value["manual_review"]) > 100
        or any(item not in allowed for item in value["manual_review"])
    ):
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    return value


def checkpoint_sidecar(
    path: Path, *, corpus_path: Path = CORPUS, aggregate_version: str = "1.1.0"
) -> dict[str, Any]:
    checkpoint, digest = _checkpoint(path)
    data = corpus_path.read_bytes()
    cases = json.loads(data)["cases"]
    by_id = {case["id"]: case for case in cases}
    results = checkpoint.get("results")
    if not isinstance(results, list) or len(results) > 100:
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    preserved = []
    seen = set()
    for result in results:
        case_id = result.get("case_id") if isinstance(result, dict) else None
        if not isinstance(case_id, str) or case_id not in by_id or case_id in seen:
            raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
        seen.add(case_id)
        preserved.append(
            {"case_id": case_id, "verdict": _verdict(result.get("verdict"), by_id[case_id])}
        )
    source_hash = checkpoint.get("corpus_hash")
    if not isinstance(source_hash, str) or re.fullmatch("[0-9a-f]{64}", source_hash) is None:
        raise ValueError("EVALUATION_SCOPE_INPUT_INVALID")
    return {
        "scope_sidecar_schema_version": "1.0",
        "source_checkpoint_sha256": digest,
        "source_corpus_hash": source_hash,
        "annotation_corpus_hash": hashlib.sha256(data).hexdigest(),
        "source_corpus_differs": source_hash != hashlib.sha256(data).hexdigest(),
        "target_verdicts_unchanged": True,
        "score_adjustment": False,
        "provider_calls": 0,
        "release_gate": "incomplete",
        "scope_annotation": scope_annotation(cases, aggregate_version=aggregate_version),
        "target_verdicts": preserved,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--aggregate-version", choices=("1.0.0", "1.1.0"), default="1.1.0")
    args = parser.parse_args(argv)
    try:
        if args.checkpoint.resolve() == args.output.resolve():
            raise ValueError("EVALUATION_SCOPE_OUTPUT_EXISTS")
        result = checkpoint_sidecar(args.checkpoint, aggregate_version=args.aggregate_version)
        descriptor = os.open(
            args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "w") as output:
            json.dump(result, output, sort_keys=True, allow_nan=False)
            output.write("\n")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print("EVALUATION_SCOPE_ANNOTATION_FAILED")
        return 1
    print(
        json.dumps(
            {
                "status": "annotated",
                "score_adjustment": False,
                "provider_calls": 0,
                "release_gate": "incomplete",
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
