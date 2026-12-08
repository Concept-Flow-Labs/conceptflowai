"""Derive the output contract for a bounded field projection."""

from typing import Any

FIELD_MAPPING_NODE = "data.map_fields"


def field_mapping_schema(config: dict[str, Any]) -> dict[str, Any] | None:
    source = config.get("input_schema")
    mappings = config.get("fields", [])
    if not isinstance(source, dict) or not isinstance(mappings, list):
        return None
    if not mappings:
        return source
    properties = source.get("properties")
    required = source.get("required", [])
    if (
        source.get("type") != "object"
        or not isinstance(properties, dict)
        or not isinstance(required, list)
    ):
        return None
    selected = {}
    required_targets = []
    for mapping in mappings:
        if not isinstance(mapping, dict):
            return None
        name, target = mapping.get("source"), mapping.get("target")
        if (
            not isinstance(name, str)
            or name not in properties
            or not isinstance(target, str)
            or not 1 <= len(target) <= 128
            or target in selected
        ):
            return None
        selected[target] = properties[name]
        if name in required:
            required_targets.append(target)
    return {
        "type": "object",
        "properties": selected,
        "required": required_targets,
        "additionalProperties": False,
    }
