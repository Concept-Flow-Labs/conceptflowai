"""Executable-profile admission is narrower than portable graph validity."""

from typing import Any

from conceptflowai.workflows.control import CONTROL_TYPES, analyze_control, dag_execution
from conceptflowai.workflows.validation import (
    AI_NODE_OUTPUT_TOKENS,
    JSON_NODE_TYPES,
    ValidationIssue,
    node_manifests,
)


def conditional_execution(document: dict[str, Any]) -> bool:
    return any(node["type"] in CONTROL_TYPES for node in document["nodes"]) and all(
        node["type"] in JSON_NODE_TYPES | CONTROL_TYPES for node in document["nodes"]
    )


def execution_issues(document: dict[str, Any]) -> tuple[ValidationIssue, ...]:
    dag = dag_execution(document)
    if dag and any(
        node["type"] not in JSON_NODE_TYPES | CONTROL_TYPES for node in document["nodes"]
    ):
        return (
            ValidationIssue(
                "EXECUTION_PROFILE_UNSUPPORTED",
                "/nodes",
                "Use JSON steps in a parallel workflow.",
            ),
        )
    if not dag and not conditional_execution(document):
        return linear_execution_issues(document)
    graph = analyze_control(document, node_manifests())
    return (
        *(ValidationIssue(*issue) for issue in graph.issues),
        *_policy_and_binding_issues(document),
    )


def linear_execution_issues(document: dict[str, Any]) -> tuple[ValidationIssue, ...]:
    """Fail closed before a richer contract can reach the linear scheduler.

    This guard is intentionally independent of node installation: a trusted
    implementation registry alone cannot add orchestration semantics.
    """
    nodes = document.get("nodes", [])
    edges = document.get("edges", [])
    ids = {node["id"] for node in nodes}
    by_id = {node["id"]: node for node in nodes}
    incoming: dict[str, str] = {}
    outgoing: dict[str, str] = {}
    graph_supported = bool(ids) and len(ids) == len(nodes) and len(edges) == len(nodes) - 1
    for edge in edges:
        source, target = edge["from"], edge["to"]
        if (
            edge["port"] != "success"
            or source not in ids
            or target not in ids
            or source in outgoing
            or target in incoming
        ):
            graph_supported = False
        outgoing[source] = target
        incoming[target] = source
    visited: set[str] = set()
    ordered: list[dict[str, Any]] = []
    current = document.get("entry_node_id")
    while isinstance(current, str) and current in ids and current not in visited:
        visited.add(current)
        ordered.append(by_id[current])
        current = outgoing.get(current)
    if visited != ids or current is not None or document.get("entry_node_id") in incoming:
        graph_supported = False
    issues: list[ValidationIssue] = []
    if not graph_supported:
        issues.append(
            ValidationIssue(
                "EXECUTION_PROFILE_UNSUPPORTED",
                "/edges",
                "This runtime requires one connected success-only chain without branches or loops.",
            )
        )
    else:
        issues.extend(_table_filter_issues(document, nodes, ordered))
        json_nodes = sum(node["type"] in JSON_NODE_TYPES for node in nodes)
        if 0 < json_nodes < len(nodes):
            issues.append(
                ValidationIssue(
                    "EXECUTION_PROFILE_UNSUPPORTED",
                    "/nodes",
                    "Use a JSON workflow chain or a separate file report.",
                )
            )
    for index, node in enumerate(nodes):
        if node["type"] in CONTROL_TYPES:
            issues.append(
                ValidationIssue(
                    "EXECUTION_PROFILE_UNSUPPORTED",
                    f"/nodes/{index}",
                    "Use branch and merge nodes within a JSON workflow.",
                )
            )
    issues.extend(_policy_and_binding_issues(document))
    return tuple(issues)


def _policy_and_binding_issues(document: dict[str, Any]) -> list[ValidationIssue]:
    nodes = document.get("nodes", [])
    issues: list[ValidationIssue] = []
    ai_steps = sum(node["type"] == "ai.analyze" for node in nodes)
    if ai_steps and document["policy"]["max_ai_tokens"] < ai_steps * AI_NODE_OUTPUT_TOKENS:
        issues.append(
            ValidationIssue(
                "AI_NODE_BUDGET_REQUIRED",
                "/policy/max_ai_tokens",
                f"Allow at least {AI_NODE_OUTPUT_TOKENS} output tokens per AI Node.",
            )
        )
    for index, node in enumerate(nodes):
        for name, binding in node["inputs"].items():
            if _unsupported_binding(binding):
                issues.append(_binding_issue(f"/nodes/{index}/inputs/{name}"))
    for name, binding in document.get("outputs", {}).items():
        if _unsupported_binding(binding):
            issues.append(_binding_issue(f"/outputs/{name}"))
    return issues


def _table_filter_issues(
    document: dict[str, Any], nodes: list[dict[str, Any]], ordered: list[dict[str, Any]]
) -> list[ValidationIssue]:
    filters = [(index, node) for index, node in enumerate(nodes) if node["type"] == "table.filter"]
    if not filters:
        return []
    readers = [node for node in ordered if node["type"] in {"file.read_csv", "file.read_xlsx"}]
    if (
        len(filters) != 1
        or len(readers) != 1
        or len(ordered) < 5
        or ordered[0]["id"] != readers[0]["id"]
        or ordered[1]["id"] != filters[0][1]["id"]
        or any(node["type"] != "table.aggregate" for node in ordered[2:-2])
        or ordered[-2]["type"] != "report.render_pdf"
        or ordered[-1]["type"] != "artifact.output"
    ):
        return [
            ValidationIssue(
                "EXECUTION_PROFILE_UNSUPPORTED",
                "/nodes",
                "Use one reader, one filter, aggregations, a PDF renderer and "
                "private output in that order.",
            )
        ]
    _index, node = filters[0]
    reader = readers[0]
    for previous, consumer in zip(ordered, ordered[1:], strict=False):
        name, pointer = (
            ("metrics", "/metrics")
            if consumer["type"] == "report.render_pdf"
            else ("artifact_id", "/artifact_id")
            if consumer["type"] == "artifact.output"
            else ("table_artifact", "/table_artifact")
        )
        if consumer["inputs"] != {
            name: {"source": "node", "node_id": previous["id"], "pointer": pointer}
        }:
            index = next(index for index, node in enumerate(nodes) if node["id"] == consumer["id"])
            return [
                ValidationIssue(
                    "EXECUTION_PROFILE_UNSUPPORTED",
                    f"/nodes/{index}/inputs/{name}",
                    "Each filtered report step must consume the preceding step's data.",
                )
            ]
    if document.get("outputs") != {
        "report": {"source": "node", "node_id": ordered[-1]["id"], "pointer": "/artifact_id"}
    }:
        return [
            ValidationIssue(
                "EXECUTION_PROFILE_UNSUPPORTED",
                "/outputs",
                "Return the final private report output.",
            )
        ]
    predicates = node["config"].get("predicates")
    required = reader["config"].get("required_columns")
    first_aggregate = ordered[2]["config"]
    group_by = first_aggregate.get("group_by")
    metrics = first_aggregate.get("metrics")
    if (
        not isinstance(predicates, list)
        or not 1 <= len(predicates) <= 20
        or any(
            not isinstance(predicate, dict) or not isinstance(predicate.get("column"), str)
            for predicate in predicates
        )
        or not isinstance(required, list)
        or not 1 <= len(required) <= 100
        or any(not isinstance(column, str) for column in required)
        or len(set(required)) != len(required)
        or not isinstance(group_by, list)
        or any(not isinstance(column, str) for column in group_by)
        or not isinstance(metrics, list)
        or any(
            not isinstance(metric, dict) or not isinstance(metric.get("column"), str)
            for metric in metrics
        )
        or not (
            {predicate["column"] for predicate in predicates}
            | set(group_by)
            | {metric["column"] for metric in metrics}
        ).issubset(required)
    ):
        reader_index = next(index for index, node in enumerate(nodes) if node["id"] == reader["id"])
        return [
            ValidationIssue(
                "EXECUTION_PROFILE_UNSUPPORTED",
                f"/nodes/{reader_index}/config/required_columns",
                "Declare the filter and first calculation's source columns in "
                "the reader's required columns, with at most 100 columns.",
            )
        ]
    return []


def _unsupported_binding(binding: dict[str, Any]) -> bool:
    return (
        "optional" in binding
        or "default" in binding
        or binding.get("source") == "iteration"
        or (binding.get("source") == "system" and binding.get("key") not in {"run_id"})
    )


def _binding_issue(path: str) -> ValidationIssue:
    return ValidationIssue(
        "EXECUTION_PROFILE_UNSUPPORTED",
        path,
        "This runtime does not implement optional, default, iteration or scheduled-time bindings.",
    )
