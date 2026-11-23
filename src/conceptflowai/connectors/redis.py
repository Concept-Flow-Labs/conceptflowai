"""Exact-key Redis string operations for the trusted DB child."""

from typing import Any

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.database import _WRITE_OUTPUT, _object, _text

_MAX_VALUE_BYTES = 65_536
_MAX_TTL_SECONDS = 31_536_000
_SET_INPUT = _object(
    {
        "key": _text(1024),
        "value": {"type": "string", "maxLength": _MAX_VALUE_BYTES},
        "ttl_seconds": {"type": "integer", "minimum": 1, "maximum": _MAX_TTL_SECONDS},
    },
    ["key", "value"],
)
_GET_OUTPUT = _object(
    {"found": {"type": "boolean"}, "value": {"type": "string", "maxLength": _MAX_VALUE_BYTES}},
    ["found"],
)
DOCS = "https://redis.io/docs/latest/develop/data-types/strings/"
OPERATION_DESCRIPTORS: list[dict[str, Any]] = [
    {
        "operation_id": f"redis.{action}",
        "provider": "redis",
        "label": label,
        "description": description,
        "effect": "read" if action == "get" else "write",
        "input_schema": _object({"key": _text(1024)}) if action == "get" else _SET_INPUT,
        "output_schema": _GET_OUTPUT if action == "get" else _WRITE_OUTPUT,
        "auth_modes": ["database"],
        "token_kinds": ["service"],
        "resource_fields": ["keys"],
        "docs_url": DOCS,
        "pagination_notes": "One exact key; no enumeration or pagination.",
        "replay_notes": "SET needs approval and is never automatically retried.",
    }
    for action, label, description in (
        (
            "get",
            "Get a Redis string",
            "Read a bounded UTF-8 value and report whether the key exists.",
        ),
        (
            "set",
            "Set a Redis string",
            "Replace a string at one approved key. The optional TTL sets expiry; omitting it "
            "makes the value persistent and clears any previous TTL.",
        ),
    )
]


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> None:
    policy.require_operation(operation_id)
    if policy.provider != "redis" or policy.auth_mode != "database":
        raise ConnectorError("CONNECTOR_POLICY_MISMATCH")
    key = args.get("key")
    if not isinstance(key, str) or not 1 <= len(key) <= 1024:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    policy.require_resource("keys", key)
    if operation_id == "redis.get" and set(args) == {"key"}:
        return
    if operation_id != "redis.set" or set(args) - {"key", "value", "ttl_seconds"}:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    value = args.get("value")
    ttl = args.get("ttl_seconds")
    try:
        if (
            not isinstance(value, str)
            or len(value.encode("utf-8")) > _MAX_VALUE_BYTES
            or "ttl_seconds" in args
            and (type(ttl) is not int or not 1 <= ttl <= _MAX_TTL_SECONDS)
        ):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    except UnicodeEncodeError:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID") from None


def run(action: str, args: dict[str, Any], client: Any) -> dict[str, Any]:
    if action == "set":
        if client.set(args["key"], args["value"], ex=args.get("ttl_seconds")) is not True:
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=True)
        return {"affected_rows": 1}
    value = client.get(args["key"])
    if value is None:
        return {"found": False}
    if not isinstance(value, bytes) or len(value) > _MAX_VALUE_BYTES:
        raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
    try:
        return {"found": True, "value": value.decode("utf-8")}
    except UnicodeDecodeError:
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID") from None
