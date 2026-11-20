"""Small credential-free request and response guards shared by SaaS adapters."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import MAX_CURSOR_LENGTH, ConnectorError
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded, _storage_json_size


def invalid(*, dispatched_write: bool = False) -> ConnectorError:
    return ConnectorError("CONNECTOR_RESPONSE_INVALID", outcome_unknown=dispatched_write)


def checked_arguments(
    operation: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    required: Iterable[str],
    optional: Iterable[str] = (),
) -> None:
    policy.require_operation(operation)
    if operation.partition(".")[0] != policy.provider:
        raise ConnectorError("CONNECTOR_POLICY_MISMATCH")
    require_provider_origin(policy)
    if (
        not isinstance(args, dict)
        or not set(required) <= set(args)
        or set(args) - set(required) - set(optional)
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    try:
        _bounded(args)
        if _storage_json_size(args) > 262_144:
            raise ValueError
    except (WorkflowDocumentError, ValueError, TypeError, RecursionError, UnicodeError):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID") from None


def require_provider_origin(policy: ConnectorPolicy) -> None:
    """Prevent an operator typo from sending provider credentials to another host."""
    fixed_hosts = {"slack": "slack.com", "notion": "api.notion.com", "hubspot": "api.hubapi.com"}
    try:
        parsed = urlsplit(policy.base_url)
        hostname = parsed.hostname or ""
        valid = (
            parsed.scheme == "https"
            and parsed.port in {None, 443}
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
        )
        if policy.provider == "salesforce":
            valid = (
                valid
                and re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+my\.salesforce\.com", hostname)
                is not None
            )
        else:
            valid = valid and hostname == fixed_hosts.get(policy.provider)
        if not valid:
            raise ValueError
    except ValueError:
        raise ConnectorError("CONNECTOR_ORIGIN_FORBIDDEN") from None


def require_auth(policy: ConnectorPolicy, kinds: Iterable[str], scopes: Iterable[str] = ()) -> None:
    if policy.auth_mode not in {"bearer", "oauth2"} or policy.token_kind not in set(kinds):
        raise ConnectorError("CONNECTOR_AUTH_MODE_UNSUPPORTED")
    if not set(scopes) <= set(policy.scopes):
        raise ConnectorError("CONNECTOR_SCOPE_REQUIRED")


def require_any_scope(policy: ConnectorPolicy, scopes: Iterable[str]) -> None:
    if not set(scopes).intersection(policy.scopes):
        raise ConnectorError("CONNECTOR_SCOPE_REQUIRED")


def text(value: Any, maximum: int = 4096, *, empty: bool = False) -> str:
    if not isinstance(value, str) or not int(not empty) <= len(value) <= maximum:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return value


def identifier(value: Any, pattern: str = r"[A-Za-z0-9_-]{1,200}") -> str:
    selected = text(value, 200)
    if re.fullmatch(pattern, selected) is None:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return selected


def uuid_identifier(value: Any) -> str:
    selected = text(value, 36)
    try:
        result = str(UUID(selected))
    except ValueError:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID") from None
    if result != selected:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return result


def page_limit(args: dict[str, Any], maximum: int = 100) -> int:
    selected = args.get("limit", min(maximum, 100))
    if type(selected) is not int or not 1 <= selected <= maximum:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return selected


def cursor_argument(args: dict[str, Any]) -> str | None:
    selected = args.get("cursor")
    return text(selected, MAX_CURSOR_LENGTH) if selected is not None else None


def mapping(value: Any, *, write: bool = False) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise invalid(dispatched_write=write)
    return dict(value)


def records(value: Any, *, maximum: int = 2000) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > maximum:
        raise invalid()
    return [mapping(item) for item in value]


def provider_cursor(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if (
        not isinstance(value, str)
        or len(value) > MAX_CURSOR_LENGTH
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise invalid()
    return value


def selected_fields(
    value: Any, policy: ConnectorPolicy, resource: str, *, nonempty: bool = True
) -> dict[str, Any]:
    if not isinstance(value, dict) or (nonempty and not value):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    if len(value) > 100 or any(
        not isinstance(key, str) or not policy.permits_field(resource, key) for key in value
    ):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    return dict(value)


def allowed_fields(value: Any, policy: ConnectorPolicy, resource: str) -> dict[str, Any]:
    selected = mapping(value)
    return {key: child for key, child in selected.items() if policy.permits_field(resource, key)}


def clean(value: Any) -> Any:
    from conceptflowai.connectors.projection import sanitize_response

    return sanitize_response(value)


def string_schema(maximum: int = 4096, *, minimum: int = 0) -> dict[str, Any]:
    return {"type": "string", "minLength": minimum, "maxLength": maximum}


def object_schema(
    properties: Mapping[str, Any], required: Iterable[str] | None = None
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(properties) if required is None else list(required),
        "additionalProperties": False,
    }


def array_schema(items: dict[str, Any], maximum: int = 100) -> dict[str, Any]:
    return {"type": "array", "items": items, "maxItems": maximum}


ID_SCHEMA = string_schema(200, minimum=1)
CURSOR_SCHEMA = string_schema(MAX_CURSOR_LENGTH, minimum=1)
LIMIT_SCHEMA = {"type": "integer", "minimum": 1, "maximum": 100}
OPEN_FIELDS_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": True}
PAGE_OUTPUT = {"next_cursor": string_schema(MAX_CURSOR_LENGTH), "has_more": {"type": "boolean"}}
