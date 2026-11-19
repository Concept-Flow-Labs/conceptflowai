"""Closed, value-free selection counts shared by broker and PDF validation."""

from typing import Any


def validated_selection(value: Any, source_row_count: Any) -> dict[str, Any]:
    """Return detached counts or raise a value-free validation failure."""
    if (
        type(source_row_count) is not int
        or not 0 <= source_row_count <= 10_000
        or not isinstance(value, dict)
        or len(value) != 4
        or set(value)
        != {"schema_version", "input_row_count", "matched_row_count", "excluded_row_count"}
        or value["schema_version"] != "1.0"
        or any(
            type(value[key]) is not int or not 0 <= value[key] <= 10_000
            for key in ("input_row_count", "matched_row_count", "excluded_row_count")
        )
        or value["input_row_count"] != value["matched_row_count"] + value["excluded_row_count"]
        or value["input_row_count"] > source_row_count
    ):
        raise ValueError
    return dict(value)
