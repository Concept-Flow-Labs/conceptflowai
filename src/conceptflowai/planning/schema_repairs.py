"""Deterministic, value-preserving adapters for plain object field names."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from conceptflowai.sandbox import source_hash
from conceptflowai.workflows.schema_compatibility import is_schema_assignable

SCHEMA_ADAPTER_LABEL = "Match connected field names"


def _words(key: str) -> tuple[str, ...]:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
    return tuple(re.split(r"[-_ ]+", words.casefold()))


def field_rename(
    source: dict[str, Any], target: dict[str, Any]
) -> tuple[dict[str, str], dict[str, Any]] | None:
    if (
        source.get("type") != "object"
        or target.get("type") != "object"
        or source.get("additionalProperties") is not False
        or target.get("additionalProperties") is not False
        or not isinstance(source.get("properties"), dict)
        or not isinstance(target.get("properties"), dict)
        or {"enum", "const"} & source.keys()
        or is_schema_assignable(source, target)
    ):
        return None
    before, after = source["properties"], target["properties"]
    if len(before) != len(after) or any(
        not re.fullmatch(r"[A-Za-z0-9]+(?:[-_ ][A-Za-z0-9]+)*", key) for key in [*before, *after]
    ):
        return None
    targets = {_words(key): key for key in after}
    if len(targets) != len(after) or set(targets) != {_words(key) for key in before}:
        return None
    names = {key: targets[_words(key)] for key in before}
    renamed = {
        **source,
        "properties": {names[key]: schema for key, schema in before.items()},
        "required": [names[key] for key in source.get("required", [])],
    }
    return (names, renamed) if is_schema_assignable(renamed, target) else None


def connection_repairs(
    definition: dict[str, Any], node_id: str
) -> tuple[list[dict[str, Any]], list[str]]:
    nodes = {node["id"]: node for node in definition["nodes"]}
    operations: list[dict[str, Any]] = []
    messages: list[str] = []
    for edge in definition["edges"]:
        previous, following = edge["from"], edge["to"]
        if node_id not in {previous, following} or edge["port"] != "success":
            continue
        producer, consumer = nodes[previous], nodes[following]
        binding = consumer["inputs"].get("value")
        if binding != {"source": "node", "node_id": previous, "pointer": "/value"}:
            continue
        source = producer["config"].get("output_schema")
        target = consumer["config"].get("input_schema")
        if not isinstance(source, dict) or not isinstance(target, dict):
            continue
        repair = field_rename(source, target)
        if not repair:
            continue
        names, output_schema = repair
        identity = uuid5(NAMESPACE_URL, f"{definition['workflow_id']}:{previous}:{following}")
        bridge = "schema_" + identity.hex
        if bridge in nodes:
            continue
        code = (
            "def main(**values):\n    names = "
            + json.dumps(names)
            + ("\n    return {names[key]: value for key, value in values.items()}\n")
        )
        operations.extend(
            [
                {
                    "op": "disconnect_control",
                    "from_node_id": previous,
                    "to_node_id": following,
                    "port": "success",
                },
                {
                    "op": "add_node",
                    "node": {
                        "id": bridge,
                        "label": SCHEMA_ADAPTER_LABEL,
                        "type": "python.function",
                        "type_version": "1.0.0",
                        "config": {
                            "source": code,
                            "input_schema": source,
                            "output_schema": output_schema,
                            "approved_source_hash": source_hash(code),
                        },
                        "inputs": {"value": binding},
                    },
                },
                {
                    "op": "set_binding",
                    "node_id": following,
                    "input_name": "value",
                    "binding": {"source": "node", "node_id": bridge, "pointer": "/value"},
                },
                {
                    "op": "connect_control",
                    "from_node_id": previous,
                    "to_node_id": bridge,
                    "port": "success",
                },
                {
                    "op": "connect_control",
                    "from_node_id": bridge,
                    "to_node_id": following,
                    "port": "success",
                },
            ]
        )
        messages.extend(
            f"Mapped {key} to {name} while preserving its value."
            for key, name in names.items()
            if key != name
        )
    return operations, messages
