"""Structured exclusive-branch analysis for workflow validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

JsonObject = dict[str, Any]
GraphIssue = tuple[str, str, str]


@dataclass(frozen=True)
class BranchRegion:
    branch_id: str
    merge_id: str
    true_nodes: frozenset[str]
    false_nodes: frozenset[str]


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
            arm = (
                region.true_nodes
                if input_name == "true_value"
                else (region.false_nodes if input_name == "false_value" else frozenset())
            )
            return producer in arm
        return False

    def opposite_merge_input(
        self, producer: str, consumer: str | None, input_name: str | None
    ) -> bool:
        for region in self.regions:
            if consumer != region.merge_id:
                continue
            opposite = (
                region.false_nodes
                if input_name == "true_value"
                else (region.true_nodes if input_name == "false_value" else frozenset())
            )
            return producer in opposite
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
        ports = manifest["control_ports"] if manifest else ["success"]
        if edge["port"] not in ports:
            problem("UNKNOWN_PORT", f"/edges/{index}/port", "Choose a declared control port.")
    for identifier, value in nodes.items():
        kind = value["type"]
        before, after = incoming[identifier], outgoing[identifier]
        if kind == "logic.if":
            if len(after) != 2 or {edge["port"] for edge in after} != {"true", "false"}:
                problem(
                    "INVALID_BRANCH",
                    f"/nodes/{indexes[identifier]}",
                    "A branch requires exactly one true and false path.",
                )
            if len(before) > 1:
                problem(
                    "UNSUPPORTED_CONTROL_FLOW", "/edges", "Only a matching merge can join paths."
                )
        elif kind == "logic.merge":
            if len(before) != 2 or len(after) > 1:
                problem(
                    "INVALID_MERGE",
                    f"/nodes/{indexes[identifier]}",
                    "A matching merge requires two incoming branch paths.",
                )
        elif len(before) > 1 or len(after) > 1:
            problem(
                "UNSUPPORTED_CONTROL_FLOW",
                "/edges",
                "Use matching exclusive branches; general forks and joins are unavailable.",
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
            if value["type"] != "logic.if":
                continue
            if "merge_node_id" not in value["config"]:
                continue
            merge_id = value["config"].get("merge_node_id")
            path = f"/nodes/{indexes[identifier]}/config/merge_node_id"
            merge = nodes.get(merge_id) if isinstance(merge_id, str) else None
            if (
                merge is None
                or merge["type"] != "logic.merge"
                or merge["config"].get("branch_node_id") != identifier
                or merge_id in claimed_merges
            ):
                problem("INVALID_MERGE", path, "Pair each branch with one distinct matching merge.")
                continue
            claimed_merges.add(merge_id)
            arms: dict[str, set[str]] = {}
            valid = True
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
                if merge_id not in ancestors or identifier not in ancestors[merge_id]:
                    valid = False
                for member in members:
                    if any(
                        parent["from"] not in members | {identifier} for parent in incoming[member]
                    ):
                        valid = False
                    if any(child["to"] not in members | {merge_id} for child in outgoing[member]):
                        valid = False
            if arms["true"] & arms["false"]:
                valid = False
            if not valid:
                problem(
                    "INVALID_BRANCH_SCOPE",
                    path,
                    "Branch arms must stay separate and complete at their declared merge.",
                )
            regions.append(
                BranchRegion(
                    identifier, merge_id, frozenset(arms["true"]), frozenset(arms["false"])
                )
            )
        for identifier, value in nodes.items():
            if value["type"] == "logic.merge" and identifier not in claimed_merges:
                problem(
                    "INVALID_MERGE",
                    f"/nodes/{indexes[identifier]}",
                    "Every merge must belong to its matching branch.",
                )
        for region in regions:
            for arm_nodes in (region.true_nodes, region.false_nodes):
                if any(
                    nodes[identifier]["type"] == "logic.if"
                    and "merge_node_id" not in nodes[identifier]["config"]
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
                        or not (nested.true_nodes | nested.false_nodes).issubset(arm_nodes)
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
