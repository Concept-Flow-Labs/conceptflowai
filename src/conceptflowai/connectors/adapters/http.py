"""JSON requests to exact operator-approved HTTPS origins and paths."""

from collections.abc import Mapping
from typing import Any

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import AdapterResult, ConnectorError, RequestPlan
from conceptflowai.connectors.projection import sanitize_response
from conceptflowai.connectors.transport import request_target
from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.contract import decode_json, encode_json

_METHODS = {"get_json": "GET", "post_json": "POST", "put_json": "PUT", "patch_json": "PATCH"}
WEBHOOK_SEND = "webhook.send_json"


def plan(operation_id: str, arguments: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    policy.require_operation(operation_id)
    provider, _, action = operation_id.partition(".")
    webhook = operation_id == WEBHOOK_SEND
    if provider != policy.provider or not (webhook or provider == "http" and action in _METHODS):
        raise ConnectorError("CONNECTOR_OPERATION_FORBIDDEN")
    fields = {"path", "body", "body_json"}
    if not webhook:
        fields.update({"query", "headers"})
    if set(arguments) - fields:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    path = arguments.get("path")
    if not isinstance(path, str):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    policy.require_resource("path", path)
    query, headers = arguments.get("query", {}), arguments.get("headers", {})
    if (
        not isinstance(query, dict)
        or not isinstance(headers, dict)
        or len(query) > 50
        or len(headers) > 20
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    for name, value in query.items():
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not policy.permits_field("query", name)
        ):
            raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    for name, value in headers.items():
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not policy.permits_field("headers", name)
        ):
            raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    if "body" in arguments and "body_json" in arguments:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    body = arguments.get("body")
    try:
        if "body_json" in arguments:
            text = arguments["body_json"]
            if not isinstance(text, str):
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            body = decode_json(text.encode(), 131072, "SANDBOX_INPUT_INVALID")
        if body is not None:
            encode_json(body, 131072, "SANDBOX_INPUT_INVALID")
    except (SandboxError, UnicodeError):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID") from None
    if action == "get_json" and ("body" in arguments or "body_json" in arguments):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    if action != "get_json" and (
        not isinstance(body, dict) or any(not policy.permits_field("body", key) for key in body)
    ):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    result = RequestPlan(
        "POST" if webhook else _METHODS[action],
        path,
        tuple(query.items()),
        json_body=body,
        headers=tuple(headers.items()),
        response_kind="status" if webhook else "json",
    )
    request_target(result)
    return result


def finish(
    operation_id: str,
    arguments: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
    *,
    status_code: int = 200,
) -> AdapterResult:
    policy.require_operation(operation_id)
    if operation_id == WEBHOOK_SEND and policy.provider == "webhook" and 200 <= status_code < 300:
        return AdapterResult({"status_code": status_code})
    if (
        operation_id not in {"http." + action for action in _METHODS}
        or not 200 <= status_code < 300
    ):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    # Use result_pointer=/body and an explicit closed schema for service fields.
    return AdapterResult({"status_code": status_code, "body": sanitize_response(value)})


def _descriptor(action: str) -> dict[str, Any]:
    method = _METHODS[action]
    return {
        "operation_id": "http." + action,
        "provider": "http",
        "label": method + " approved JSON endpoint",
        "description": (
            "One bounded JSON request to an exact operator-approved origin/path. "
            "Default result reports HTTP status; declare output fields at result_pointer=/body "
            "to consume service data. Query/header/body fields require exact operator allowlists. "
            "No automatic pagination or redirects."
        ),
        "effect": "read" if method == "GET" else "write",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": 2048},
                "query": {"type": "object", "properties": {}, "additionalProperties": True},
                "headers": {"type": "object", "properties": {}, "additionalProperties": True},
                **(
                    {
                        "body": {"type": "object", "properties": {}, "additionalProperties": True},
                        "body_json": {"type": "string", "maxLength": 131072},
                    }
                    if method != "GET"
                    else {}
                ),
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "output_schema": {
            "type": "object",
            "properties": {"status_code": {"type": "integer", "minimum": 200, "maximum": 299}},
            "required": ["status_code"],
            "additionalProperties": False,
        },
        "auth_modes": ["none", "bearer", "api_key", "basic"],
        "token_kinds": ["none", "service", "api_key"],
        "resource_fields": ["path"],
        "docs_url": "https://www.rfc-editor.org/rfc/rfc9110.html",
        "pagination_notes": (
            "One request only. Expose the service cursor in a declared schema and make a "
            "separately reviewed call for another page."
        ),
        "replay_notes": (
            "No automatic resend after an uncertain dispatched mutation. GET assumes the "
            "operator-approved endpoint has read semantics; HTTP success means API acceptance, "
            "not completion of an asynchronous business process."
        ),
    }


OPERATION_DESCRIPTORS = [_descriptor(action) for action in _METHODS]

_POST = _descriptor("post_json")
WEBHOOK_DESCRIPTOR = {
    **_POST,
    "operation_id": WEBHOOK_SEND,
    "provider": "webhook",
    "label": "Send JSON webhook",
    "description": (
        "POST a JSON object to one approved HTTPS destination after action approval. "
        "Body fields require an exact allowlist. Any 2xx status is an acknowledgement."
    ),
    "input_schema": {
        **_POST["input_schema"],
        "properties": {
            key: value
            for key, value in _POST["input_schema"]["properties"].items()
            if key in {"path", "body", "body_json"}
        },
    },
    "pagination_notes": "One POST; the response body is discarded.",
    "replay_notes": "No redirects or automatic resend after a dispatched delivery is uncertain.",
}
