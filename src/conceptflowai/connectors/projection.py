"""Bounded declared outputs; provider credentials and signed URLs never become node data."""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from jsonschema import Draft202012Validator

from conceptflowai.connectors.contracts import MAX_BINARY_BYTES, MAX_JSON_BYTES, ConnectorError
from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.contract import encode_json
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded
from conceptflowai.workflows.validation import _input_schema_issues

_SECRET_NAMES = frozenset(
    {
        "token",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "authtoken",
        "authorization",
        "proxyauthorization",
        "apikey",
        "clientsecret",
        "password",
        "passwd",
        "secret",
        "credential",
        "credentials",
        "signedurl",
        "cookie",
        "setcookie",
    }
)
_SIGNED_QUERY = frozenset(
    {
        "token",
        "accesstoken",
        "refreshtoken",
        "apikey",
        "key",
        "signature",
        "sig",
        "xamzsignature",
        "xamzcredential",
        "xgoogsignature",
        "xgoogcredential",
        "awsaccesskeyid",
        "googleaccessid",
    }
)
_REMOVE = object()


def _name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _unsafe_url(value: str) -> bool:
    if not value.lower().startswith(("http://", "https://")):
        return False
    try:
        parsed = urlsplit(value)
        return bool(parsed.username is not None or parsed.password is not None) or any(
            _name(key) in _SIGNED_QUERY
            for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
        )
    except ValueError:
        return True


def sanitize_response(value: Any) -> Any:
    """Remove known authentication fields/download URLs, without claiming general DLP."""
    remaining = [10_000]

    def clean(item: Any, depth: int = 0) -> Any:
        remaining[0] -= 1
        if depth > 32 or remaining[0] < 0:
            raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
        if isinstance(item, dict):
            result: dict[str, Any] = {}
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
                normalized = _name(key)
                if normalized in _SECRET_NAMES or normalized.endswith(("downloadurl", "uploadurl")):
                    continue
                selected = clean(child, depth + 1)
                if selected is not _REMOVE:
                    result[key] = selected
            return result
        if isinstance(item, list):
            result_items = [clean(child, depth + 1) for child in item]
            return [child for child in result_items if child is not _REMOVE]
        if isinstance(item, str) and _unsafe_url(item):
            return _REMOVE
        if item is None or type(item) in {str, int, float, bool}:
            return item
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID")

    result = clean(value)
    if result is _REMOVE:
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
    return result


def binary_envelope(data: bytes, headers: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(data, bytes) or len(data) > MAX_BINARY_BYTES:
        raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
    media_type = (
        next(
            (value for key, value in headers.items() if key.lower() == "content-type"),
            "application/octet-stream",
        )
        .split(";", 1)[0]
        .strip()
        .lower()
    )
    if re.fullmatch(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*", media_type) is None:
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
    return {"content_base64": base64.b64encode(data).decode("ascii"), "media_type": media_type}


def _select(value: Any, pointer: str) -> Any:
    if (
        not isinstance(pointer, str)
        or len(pointer) > 1000
        or re.fullmatch(r"(?:/(?:[^~/]|~[01])*)*", pointer) is None
    ):
        raise ConnectorError("CONNECTOR_RESULT_POINTER_INVALID")
    current = value
    for part in pointer.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            index = int(key)
            if index >= len(current):
                raise ConnectorError("CONNECTOR_RESULT_POINTER_INVALID")
            current = current[index]
        else:
            raise ConnectorError("CONNECTOR_RESULT_POINTER_INVALID")
    return current


def project_result(
    value: Any,
    schema: dict[str, Any],
    *,
    result_pointer: str = "",
    max_bytes: int = MAX_JSON_BYTES,
) -> Any:
    """Select, remove undeclared object fields, then reject actual contract violations."""
    if not isinstance(schema, dict) or _input_schema_issues(schema):
        raise ConnectorError("CONNECTOR_SCHEMA_INVALID")
    if type(max_bytes) is not int or not 0 < max_bytes <= MAX_JSON_BYTES:
        raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
    selected = _select(sanitize_response(value), result_pointer)

    def project(item: Any, expected: dict[str, Any]) -> Any:
        if expected.get("type") == "object" and isinstance(item, dict):
            return {
                key: project(item[key], child)
                for key, child in expected.get("properties", {}).items()
                if key in item
            }
        if expected.get("type") == "array" and isinstance(item, list):
            return [project(child, expected["items"]) for child in item]
        return item

    result = project(selected, schema)
    try:
        _bounded(result)
        encode_json(result, max_bytes, "CONNECTOR_OUTPUT_LIMIT")
        if not Draft202012Validator(schema).is_valid(result):
            raise ConnectorError("CONNECTOR_OUTPUT_SCHEMA_MISMATCH")
    except (
        SandboxError,
        WorkflowDocumentError,
        ValueError,
        TypeError,
        RecursionError,
        UnicodeError,
    ):
        raise ConnectorError("CONNECTOR_OUTPUT_INVALID") from None
    return result


project_output = project_result
