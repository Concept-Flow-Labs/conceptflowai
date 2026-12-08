"""Structured exclusive-branch analysis for workflow validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

JsonObject = dict[str, Any]
GraphIssue = tuple[str, str, str]
CONDITIONAL_NODE = "logic.if"
MATCH_NODE = "logic.match"
MERGE_NODE = "logic.merge"
JOIN_NODE = "logic.join"
DAG_PROFILE = "dag.v1"
BRANCH_TYPES = frozenset({CONDITIONAL_NODE, MATCH_NODE})
CONTROL_TYPES = BRANCH_TYPES | {MERGE_NODE, JOIN_NODE}


def dag_execution(document: JsonObject) -> bool:
    profile = document.get("policy", {}).get("execution_profile")
    return isinstance(profile, str) and profile == DAG_PROFILE


def branch_ports(node: JsonObject) -> tuple[str, ...]:
    if node["type"] == CONDITIONAL_NODE:
        return ("true", "false")
    cases = node["config"].get("cases")
    if not isinstance(cases, list):
        return ("default",)
    return (
        *(
            case["port"]
            for case in cases
            if isinstance(case, dict) and isinstance(case.get("port"), str)
        ),
        "default",
    )


@dataclass(frozen=True)
class BranchRegion:
    branch_id: str
    merge_id: str
    arms: dict[str, set[str]]


@dataclass(frozen=True)
class ControlGraph:
    nodes: dict[str, JsonObject]
    outgoing: dict[str, list[JsonObject]]
    incoming: dict[str, list[JsonObject]]
    order: dict[str, int]
    dominators: dict[str, set[str]]
    ancestors: dict[str, set[str]]
    regions: tuple[BranchRegion, ...]
    exits: tuple[str, ...]
    issues: tuple[GraphIssue, ...]

    def owned_merge_input(
        self, producer: str, consumer: str | None, input_name: str | None
    ) -> bool:
        for region in self.regions:
            if consumer != region.merge_id:
                continue
            port = (input_name or "").removesuffix("_value")
            arm = region.arms.get(port, set())
            return producer in arm and any(
                producer in self.dominators[edge["from"]]
                for edge in self.incoming[region.merge_id]
                if edge["from"] in arm
            )
        return False

    def opposite_merge_input(
        self, producer: str, consumer: str | None, input_name: str | None
    ) -> bool:
        for region in self.regions:
            if consumer != region.merge_id:
                continue
            port = (input_name or "").removesuffix("_value")
            return port in region.arms and any(
                producer in arm for other, arm in region.arms.items() if other != port
            )
        return False


def analyze_control(
    document: JsonObject, manifests: dict[tuple[str, str], JsonObject]
) -> ControlGraph:
    nodes = {node["id"]: node for node in document["nodes"]}
    outgoing: dict[str, list[JsonObject]] = {node: [] for node in nodes}
    incoming: dict[str, list[JsonObject]] = {node: [] for node in nodes}
    issues: list[GraphIssue] = []
    indexes = {node["id"]: index for index, node in enumerate(document["nodes"])}

    def problem(code: str, path: str, message: str) -> None:
        issues.append((code, path, message))

    if len(nodes) != len(document["nodes"]):
        problem("DUPLICATE_NODE", "/nodes", "Node IDs must be unique.")
    entry = document["entry_node_id"]
    dag = dag_execution(document)
    if entry not in nodes:
        problem("UNKNOWN_ENTRY", "/entry_node_id", "The entry node must exist.")
    for index, edge in enumerate(document["edges"]):
        if edge["from"] not in nodes or edge["to"] not in nodes:
            problem("UNKNOWN_EDGE_NODE", f"/edges/{index}", "Both edge endpoints must exist.")
            continue
        outgoing[edge["from"]].append(edge)
        incoming[edge["to"]].append(edge)
        source = nodes[edge["from"]]
        manifest = manifests.get((source["type"], source["type_version"]))
        ports = (
            branch_ports(source)
            if source["type"] in BRANCH_TYPES
            else manifest["control_ports"]
            if manifest
            else ["success"]
        )
        if edge["port"] not in ports:
            problem("UNKNOWN_PORT", f"/edges/{index}/port", "Choose a declared control port.")
    for identifier, value in nodes.items():
        kind = value["type"]
        before, after = incoming[identifier], outgoing[identifier]
        if kind in BRANCH_TYPES:
            ports = branch_ports(value)
            connected = {edge["port"] for edge in after}
            if len(after) != len(ports) or len(connected) != len(ports) or connected != set(ports):
                problem(
                    "INVALID_BRANCH",
                    f"/nodes/{indexes[identifier]}",
                    "Connect exactly one path per branch route.",
                )
            if len(before) > 1:
                problem(
                    "UNSUPPORTED_CONTROL_FLOW", "/edges", "Only a matching merge can join paths."
                )
        elif kind == MERGE_NODE:
            if len(before) < 2 or (not dag and len(after) > 1):
                problem(
                    "INVALID_MERGE",
                    f"/nodes/{indexes[identifier]}",
                    "A merge requires one incoming path per branch route.",
                )
        elif kind == JOIN_NODE:
            if not dag or len(before) < 2 or len(before) != len({edge["from"] for edge in before}):
                problem(
                    "INVALID_JOIN",
                    f"/nodes/{indexes[identifier]}",
                    "Enable parallel execution and connect at least two distinct upstream steps.",
                )
        elif len(before) > 1 or (not dag and len(after) > 1):
            problem(
                "UNSUPPORTED_CONTROL_FLOW",
                "/edges",
                "Use a Join for parallel paths and a matching Merge for exclusive routes.",
            )
    if entry in incoming and incoming[entry]:
        problem("CYCLIC_GRAPH", "/edges", "The invocation entry cannot have an incoming edge.")
    degree = {identifier: len(edges) for identifier, edges in incoming.items()}
    ready = [identifier for identifier in nodes if degree[identifier] == 0]
    order: dict[str, int] = {}
    while ready:
        current = ready.pop(0)
        order[current] = len(order)
        for edge in outgoing[current]:
            degree[edge["to"]] -= 1
            if degree[edge["to"]] == 0:
                ready.append(edge["to"])
    if len(order) != len(nodes):
        problem("CYCLIC_GRAPH", "/edges", "A workflow scope cannot contain cycles.")
    reachable: set[str] = set()
    pending = [entry] if entry in nodes else []
    while pending:
        identifier = pending.pop()
        if identifier in reachable:
            continue
        reachable.add(identifier)
        pending.extend(edge["to"] for edge in outgoing[identifier])
    if reachable != set(nodes):
        problem(
            "UNREACHABLE_NODE", "/nodes", "Every node must be reachable from the invocation entry."
        )
    dominators: dict[str, set[str]] = {}
    ancestors: dict[str, set[str]] = {}
    if not issues:
        for identifier in order:
            parents = [edge["from"] for edge in incoming[identifier]]
            dominators[identifier] = {identifier} | (
                set.intersection(*(dominators[parent] for parent in parents)) if parents else set()
            )
            ancestors[identifier] = set(parents)
            for parent in parents:
                ancestors[identifier].update(ancestors[parent])
    regions: list[BranchRegion] = []
    claimed_merges: set[str] = set()
    if not issues:
        for identifier, value in nodes.items():
            merge_id = value["config"].get("merge_node_id")
            if value["type"] not in BRANCH_TYPES or merge_id is None:
                continue
            path = f"/nodes/{indexes[identifier]}/config/merge_node_id"
            merge = nodes.get(merge_id) if isinstance(merge_id, str) else None
            if (
                merge is None
                or merge["type"] != MERGE_NODE
                or merge["config"].get("branch_node_id") != identifier
                or merge_id in claimed_merges
            ):
                problem("INVALID_MERGE", path, "Pair each branch with one distinct matching merge.")
                continue
            claimed_merges.add(merge_id)
            arms: dict[str, set[str]] = {}
            valid = identifier in ancestors[merge_id] and len(incoming[merge_id]) == len(
                outgoing[identifier]
            )
            assigned: set[str] = set()
            for edge in outgoing[identifier]:
                members: set[str] = set()
                queue = [edge["to"]]
                while queue:
                    member = queue.pop()
                    if member == merge_id or member in members:
                        continue
                    members.add(member)
                    if not outgoing[member]:
                        valid = False
                    queue.extend(child["to"] for child in outgoing[member])
                arms[edge["port"]] = members
                touches = sum(
                    edge["to"] == merge_id for member in members for edge in outgoing[member]
                )
                if touches + int(edge["to"] == merge_id) != 1 or assigned & members:
                    valid = False
                assigned.update(members)
                for member in members:
                    if any(
                        parent["from"] not in members | {identifier} for parent in incoming[member]
                    ):
                        valid = False
                    if any(child["to"] not in members | {merge_id} for child in outgoing[member]):
                        valid = False
            if not valid:
                problem(
                    "INVALID_BRANCH_SCOPE",
                    path,
                    "Branch arms must stay separate and complete at their declared merge.",
                )
            regions.append(BranchRegion(identifier, merge_id, arms))
        for identifier, value in nodes.items():
            if value["type"] == MERGE_NODE and identifier not in claimed_merges:
                problem(
                    "INVALID_MERGE",
                    f"/nodes/{indexes[identifier]}",
                    "Every merge must belong to its matching branch.",
                )
        for region in regions:
            for arm_nodes in region.arms.values():
                if any(
                    nodes[identifier]["type"] in BRANCH_TYPES
                    and nodes[identifier]["config"].get("merge_node_id") is None
                    for identifier in arm_nodes
                ):
                    problem(
                        "INVALID_BRANCH_SCOPE",
                        "/edges",
                        "A branch inside a paired region must merge within that region.",
                    )
                for nested in regions:
                    if nested.branch_id in arm_nodes and (
                        nested.merge_id not in arm_nodes
                        or any(not members.issubset(arm_nodes) for members in nested.arms.values())
                    ):
                        problem(
                            "INVALID_BRANCH_SCOPE",
                            "/edges",
                            "Nested branch regions must close inside their parent arm.",
                        )
    exits = tuple(identifier for identifier, edges in outgoing.items() if not edges)
    return ControlGraph(
        nodes,
        outgoing,
        incoming,
        order,
        dominators,
        ancestors,
        tuple(regions),
        exits,
        tuple(issues),
    )
