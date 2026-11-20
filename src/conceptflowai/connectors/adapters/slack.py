"""Scoped Slack Web API requests; no credential values enter adapter arguments."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from conceptflowai.connectors.adapters.saas_common import (
    CURSOR_SCHEMA,
    ID_SCHEMA,
    LIMIT_SCHEMA,
    PAGE_OUTPUT,
    array_schema,
    checked_arguments,
    clean,
    cursor_argument,
    identifier,
    invalid,
    mapping,
    object_schema,
    page_limit,
    provider_cursor,
    records,
    require_any_scope,
    require_auth,
    string_schema,
    text,
)
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import AdapterResult, ConnectorError, RequestPlan

_READ = {"channels:read", "groups:read", "im:read", "mpim:read"}
_HISTORY = {"channels:history", "groups:history", "im:history", "mpim:history"}
_KINDS = ("bot", "user", "delegated")
_TIMESTAMP = r"[0-9]{1,16}\.[0-9]{1,9}"
_ARGS = {
    "slack.conversations.list": ((), ("limit", "cursor")),
    "slack.conversations.info": (("channel_id",), ()),
    "slack.conversations.history": (("channel_id",), ("limit", "cursor", "oldest", "latest")),
    "slack.messages.search": (("query",), ("limit", "cursor")),
    "slack.messages.create": (("channel_id", "text"), ("thread_ts",)),
    "slack.messages.update": (("channel_id", "message_ts", "text"), ()),
}


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    if operation_id not in _ARGS:
        raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")
    checked_arguments(operation_id, args, policy, *_ARGS[operation_id])
    require_auth(policy, _KINDS)
    if operation_id.startswith("slack.conversations."):
        require_any_scope(policy, _HISTORY if operation_id.endswith("history") else _READ)
    elif operation_id.endswith("search"):
        require_auth(policy, ("user", "delegated"), ("search:read",))
    else:
        require_auth(policy, _KINDS, ("chat:write",))
    channel = None
    if "channel_id" in args:
        channel = identifier(args["channel_id"], r"[CGD][A-Z0-9]{1,79}")
        policy.require_resource("channels", channel)
    if operation_id == "slack.conversations.list":
        query = [("limit", str(page_limit(args))), ("exclude_archived", "true")]
        cursor = cursor_argument(args)
        if cursor:
            query.append(("cursor", cursor))
        return RequestPlan("GET", "/api/conversations.list", tuple(query))
    if operation_id == "slack.conversations.info":
        assert channel is not None
        return RequestPlan("GET", "/api/conversations.info", (("channel", channel),))
    if operation_id == "slack.conversations.history":
        assert channel is not None
        query = [("channel", channel), ("limit", str(page_limit(args)))]
        cursor = cursor_argument(args)
        if cursor:
            query.append(("cursor", cursor))
        for name in ("oldest", "latest"):
            if name in args:
                query.append((name, identifier(args[name], _TIMESTAMP)))
        return RequestPlan("GET", "/api/conversations.history", tuple(query))
    if operation_id == "slack.messages.search":
        query = [("query", text(args["query"], 2000)), ("count", str(page_limit(args)))]
        cursor = cursor_argument(args)
        if cursor:
            query.append(("cursor", cursor))
        return RequestPlan("GET", "/api/search.messages", tuple(query))
    assert channel is not None
    body: dict[str, Any] = {"channel": channel, "text": text(args["text"], 4000)}
    if operation_id == "slack.messages.create":
        body.update(unfurl_links=False, unfurl_media=False, link_names=False, mrkdwn=False)
        if "thread_ts" in args:
            body["thread_ts"] = identifier(args["thread_ts"], _TIMESTAMP)
        return RequestPlan("POST", "/api/chat.postMessage", json_body=body)
    body["ts"] = identifier(args["message_ts"], _TIMESTAMP)
    body["as_user"] = True
    return RequestPlan("POST", "/api/chat.update", json_body=body)


def _success(value: Any, *, write: bool) -> dict[str, Any]:
    body = mapping(value, write=write)
    if body.get("ok") is True:
        return body
    if body.get("ok") is not False or not isinstance(body.get("error"), str):
        raise invalid(dispatched_write=write)
    error = body["error"]
    if error in {
        "invalid_auth",
        "token_revoked",
        "token_expired",
        "account_inactive",
        "not_authed",
    }:
        raise ConnectorError("CONNECTOR_AUTH_REQUIRED")
    if error in {"missing_scope", "not_allowed_token_type"}:
        raise ConnectorError("CONNECTOR_SCOPE_REQUIRED")
    if error in {"cant_update_message", "not_in_channel", "channel_not_found", "restricted_action"}:
        raise ConnectorError("CONNECTOR_RESOURCE_FORBIDDEN")
    if error in {"ratelimited", "rate_limited"}:
        raise ConnectorError("CONNECTOR_RATE_LIMITED", retryable=True)
    if error == "message_not_found":
        raise ConnectorError("CONNECTOR_RESOURCE_NOT_FOUND")
    raise ConnectorError("CONNECTOR_PROVIDER_REJECTED")


def finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    plan(operation_id, args, policy)
    write = operation_id in {"slack.messages.create", "slack.messages.update"}
    body = _success(value, write=write)
    if operation_id == "slack.conversations.info":
        channel = mapping(body.get("channel"))
        if channel.get("id") != args["channel_id"]:
            raise invalid()
        return AdapterResult(clean(channel))
    if write:
        if body.get("channel") != args["channel_id"] or not isinstance(body.get("ts"), str):
            raise invalid(dispatched_write=True)
        if operation_id.endswith("update") and body["ts"] != args["message_ts"]:
            raise invalid(dispatched_write=True)
        return AdapterResult(
            clean({key: body[key] for key in ("channel", "ts", "text", "message") if key in body})
        )
    metadata = mapping(body.get("response_metadata", {}))
    cursor = provider_cursor(metadata.get("next_cursor"))
    if operation_id == "slack.conversations.list":
        items = [
            item
            for item in records(body.get("channels"), maximum=page_limit(args))
            if policy.permits("channels", str(item.get("id", "")))
        ]
        result = {"channels": items}
    elif operation_id == "slack.messages.search":
        messages = mapping(body.get("messages"))
        items = [
            item
            for item in records(messages.get("matches"), maximum=page_limit(args))
            if isinstance(item.get("channel"), dict)
            and policy.permits("channels", str(item["channel"].get("id", "")))
        ]
        cursor = (
            provider_cursor(messages.get("pagination", {}).get("next_cursor"))
            if isinstance(messages.get("pagination", {}), dict)
            else cursor
        )
        result = {"messages": items}
    else:
        result = {"messages": records(body.get("messages"), maximum=page_limit(args))}
    has_more = bool(cursor) or body.get("has_more") is True
    return AdapterResult(
        clean(result | {"next_cursor": cursor or "", "has_more": has_more}),
        next_cursor=cursor,
        has_more=has_more,
    )


_CHANNEL = object_schema(
    {"id": ID_SCHEMA, "name": string_schema(200), "is_private": {"type": "boolean"}}, ("id",)
)
_MESSAGE = object_schema(
    {"ts": string_schema(30), "text": string_schema(40_000), "user": string_schema(100)}, ("ts",)
)
OPERATION_DESCRIPTORS: list[dict[str, Any]] = []
for _id, (_required, _optional) in _ARGS.items():
    _properties: dict[str, Any] = {
        "channel_id": ID_SCHEMA,
        "query": string_schema(2000, minimum=1),
        "text": string_schema(4000, minimum=1),
        "message_ts": string_schema(30, minimum=1),
        "thread_ts": string_schema(30, minimum=1),
        "oldest": string_schema(30, minimum=1),
        "latest": string_schema(30, minimum=1),
        "limit": LIMIT_SCHEMA,
        "cursor": CURSOR_SCHEMA,
    }
    _write = _id in {"slack.messages.create", "slack.messages.update"}
    _output = (
        object_schema({"channel": ID_SCHEMA, "ts": string_schema(30)}, ("channel", "ts"))
        if _write
        else _CHANNEL
        if _id.endswith("info")
        else object_schema(
            {
                ("channels" if _id.endswith("list") else "messages"): array_schema(
                    _CHANNEL if _id.endswith("list") else _MESSAGE
                ),
                **PAGE_OUTPUT,
            }
        )
    )
    OPERATION_DESCRIPTORS.append(
        {
            "operation_id": _id,
            "provider": "slack",
            "label": _id.removeprefix("slack.").replace(".", " "),
            "effect": "write" if _write else "read",
            "input_schema": object_schema(
                {key: _properties[key] for key in (*_required, *_optional)}, _required
            ),
            "output_schema": _output,
            "auth_modes": ["bearer", "oauth2"],
            "token_kinds": ["user", "delegated"] if _id.endswith("search") else list(_KINDS),
            "oauth_scopes": ["search:read"]
            if _id.endswith("search")
            else ["chat:write"]
            if _write
            else ["channels:history"]
            if _id.endswith("history")
            else ["channels:read"],
            "scope_alternatives": [
                [scope] for scope in sorted(_HISTORY if _id.endswith("history") else _READ)
            ]
            if _id.startswith("slack.conversations.")
            else [],
            "resource_fields": ["channels"],
            "docs_url": "https://docs.slack.dev/reference/methods/"
            + {
                "slack.messages.create": "chat.postMessage",
                "slack.messages.update": "chat.update",
                "slack.messages.search": "search.messages",
            }.get(_id, _id.removeprefix("slack."))
            + "/",
            "pagination_notes": (
                "One bounded page. Opaque cursors are explicit inputs. Channel lists/search "
                "results are filtered to approved channels; search requires a user grant and "
                "can be incomplete after filtering."
            ),
            "replay_notes": (
                "Do not replay an uncertain dispatched write. Updating is limited by Slack to "
                "the authenticated user's or bot's own messages."
            ),
        }
    )
