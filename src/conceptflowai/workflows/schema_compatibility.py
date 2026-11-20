"""Conservative assignability for the bounded workflow JSON Schema dialect.

True means every value admitted by the source is admitted by the target. This
does not implement arbitrary JSON Schema containment; unsupported schemas and
relationships that cannot be proved by these rules return False.
"""

import math
from typing import Any, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

Schema = dict[str, Any]
Number = int | float
_ANNOTATIONS = {"title", "description"}
_COMMON = {"type", "enum", "const"} | _ANNOTATIONS
_KEYWORDS = {
    "object": {"properties", "required", "additionalProperties"},
    "array": {"items", "minItems", "maxItems", "uniqueItems"},
    "string": {"minLength", "maxLength"},
    "number": {"minimum", "maximum"},
    "integer": {"minimum", "maximum"},
    "boolean": set(),
    "null": set(),
}


def _json_value(value: Any, depth: int = 0) -> bool:
    if depth > 32:
        return False
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _json_value(child, depth + 1) for key, child in value.items()
        )
    if isinstance(value, list):
        return all(_json_value(child, depth + 1) for child in value)
    if isinstance(value, float):
        return math.isfinite(value) and abs(value) <= 9_007_199_254_740_991
    if type(value) is int:
        return abs(value) <= 9_007_199_254_740_991
    return isinstance(value, str | int | bool | type(None))


def _supported(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    if kind is None:
        # Empty schemas are used by contract-only generic ports.
        return set(schema) <= _ANNOTATIONS
    if not isinstance(kind, str) or kind not in _KEYWORDS:
        return False
    if set(schema) - (_COMMON | _KEYWORDS[kind]):
        return False
    if kind == "array":
        return "items" in schema and _supported(schema["items"])
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        return (
            isinstance(properties, dict)
            and isinstance(required, list)
            and all(isinstance(name, str) for name in required)
            and set(required) <= set(properties)
            and isinstance(schema.get("additionalProperties", True), bool)
            and all(_supported(child) for child in properties.values())
        )
    return True


def _valid_schema(schema: Schema) -> bool:
    if not _json_value(schema) or not _supported(schema):
        return False
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, ValueError, TypeError, RecursionError):
        return False
    return True


def _numeric_bounds(schema: Schema) -> tuple[Number | None, Number | None]:
    lower, upper = schema.get("minimum"), schema.get("maximum")
    assert lower is None or isinstance(lower, int | float)
    assert upper is None or isinstance(upper, int | float)
    if schema["type"] == "integer":
        lower = math.ceil(lower) if lower is not None else None
        upper = math.floor(upper) if upper is not None else None
    return lower, upper


def _length_bounds(schema: Schema, suffix: str) -> tuple[int, int | None]:
    lower, upper = schema.get("min" + suffix, 0), schema.get("max" + suffix)
    # JSON Schema integer keywords also admit integral JSON numbers such as 1.0.
    # Schema validation has already rejected fractional and negative lengths.
    assert isinstance(lower, int | float)
    assert upper is None or isinstance(upper, int | float)
    return int(lower), int(upper) if upper is not None else None


def _empty_bounds(schema: Schema) -> bool:
    kind = schema.get("type")
    if kind in {"integer", "number"}:
        lower, upper = _numeric_bounds(schema)
        return lower is not None and upper is not None and lower > upper
    if kind in {"string", "array"}:
        minimum, maximum = _length_bounds(schema, "Length" if kind == "string" else "Items")
        return maximum is not None and minimum > maximum
    return False


def _finite_values(schema: Schema) -> list[Any] | None:
    if "const" in schema:
        return [schema["const"]]
    if "enum" in schema:
        return cast(list[Any], schema["enum"])
    kind = schema.get("type")
    if kind == "boolean":
        return [False, True]
    if kind == "null":
        return [None]
    if kind in {"integer", "number"}:
        lower, upper = _numeric_bounds(schema)
        if lower is not None and upper is not None and lower == upper:
            return [lower]
    if kind == "string" and schema.get("maxLength") == 0:
        return [""]
    if kind == "array" and schema.get("maxItems") == 0:
        return [[]]
    if (
        kind == "object"
        and schema.get("additionalProperties") is False
        and not schema.get("properties")
    ):
        return [{}]
    return None


def _bounds_contained(
    source: tuple[Number | None, Number | None],
    target: tuple[Number | None, Number | None],
) -> bool:
    lower, upper = source
    target_lower, target_upper = target
    return (target_lower is None or (lower is not None and lower >= target_lower)) and (
        target_upper is None or (upper is not None and upper <= target_upper)
    )


def _objects_assignable(source: Schema, target: Schema) -> bool:
    source_properties = cast(dict[str, Schema], source.get("properties", {}))
    target_properties = cast(dict[str, Schema], target.get("properties", {}))
    if not set(target.get("required", [])) <= set(source.get("required", [])):
        return False
    source_open = source.get("additionalProperties", True)
    target_open = target.get("additionalProperties", True)
    if not target_open and source_open:
        return False
    for name, selected in source_properties.items():
        if name in target_properties:
            if not _assignable(selected, target_properties[name]):
                return False
        elif not target_open:
            return False
    if source_open:
        for name, selected in target_properties.items():
            if name not in source_properties and not _assignable({}, selected):
                return False
    return True


def _assignable(source: Schema, target: Schema) -> bool:
    finite = _finite_values(source)
    if finite is not None:
        admitted = Draft202012Validator(source)
        expected = Draft202012Validator(target)
        return all(expected.is_valid(value) for value in finite if admitted.is_valid(value))
    if _empty_bounds(source) or target.get("type") is None:
        return True
    source_type, target_type = source.get("type"), target.get("type")
    if "const" in target or "enum" in target:
        return False
    if source_type != target_type and (source_type, target_type) != ("integer", "number"):
        return False
    if source_type in {"integer", "number"}:
        return _bounds_contained(_numeric_bounds(source), _numeric_bounds(target))
    if source_type == "string":
        return _bounds_contained(_length_bounds(source, "Length"), _length_bounds(target, "Length"))
    if source_type == "array":
        if not _bounds_contained(_length_bounds(source, "Items"), _length_bounds(target, "Items")):
            return False
        if target.get("uniqueItems") is True and source.get("uniqueItems") is not True:
            maximum = source.get("maxItems")
            if maximum is None or maximum > 1:
                return False
        return _assignable(source["items"], target["items"])
    if source_type == "object":
        return _objects_assignable(source, target)
    return False


def is_schema_assignable(source: Schema, target: Schema) -> bool:
    """Prove source-to-target compatibility, rejecting unsupported schema features."""
    return _valid_schema(source) and _valid_schema(target) and _assignable(source, target)
