"""Notion 2026-03-11 pages/data-source operations with exact resource grants."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from conceptflowai.connectors.adapters.saas_common import (
    CURSOR_SCHEMA,
    ID_SCHEMA,
    LIMIT_SCHEMA,
    OPEN_FIELDS_SCHEMA,
    PAGE_OUTPUT,
    allowed_fields,
    array_schema,
    checked_arguments,
    clean,
    cursor_argument,
    invalid,
    mapping,
    object_schema,
    page_limit,
    provider_cursor,
    records,
    require_auth,
    selected_fields,
    string_schema,
    text,
    uuid_identifier,
)
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import AdapterResult, ConnectorError, RequestPlan

VERSION = "2026-03-11"
_HEADERS = (("Notion-Version", VERSION),)
_KINDS = ("delegated", "user", "service")
_ARGS = {
    "notion.pages.search": ((), ("query", "limit", "cursor")),
    "notion.pages.get": (("page_id",), ()),
    "notion.pages.create": (("parent_type", "parent_id", "properties"), ("paragraphs",)),
    "notion.pages.update": (("page_id", "properties"), ()),
    "notion.blocks.list": (("block_id",), ("limit", "cursor")),
    "notion.blocks.append": (("block_id", "paragraphs"), ()),
    "notion.data_sources.get": (("data_source_id",), ()),
    "notion.data_sources.query": (("data_source_id",), ("filter", "sorts", "limit", "cursor")),
}


def _paragraphs(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return [
        {
            "object": "block",
            "type": "paragraph",
            "paragraph": {
                "rich_text": [{"type": "text", "text": {"content": text(item, 2000, empty=True)}}]
            },
        }
        for item in value
    ]


def _filter(value: Any, policy: ConnectorPolicy, resource: str) -> None:
    if not isinstance(value, dict) or not value:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    if set(value) in ({"and"}, {"or"}):
        children = next(iter(value.values()))
        if not isinstance(children, list) or not 1 <= len(children) <= 20:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        for child in children:
            _filter(child, policy, resource)
    elif "property" in value:
        if not isinstance(value["property"], str) or not policy.permits_field(
            resource, value["property"]
        ):
            raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
        if set(value) - {
            "property",
            "type",
            "title",
            "rich_text",
            "number",
            "checkbox",
            "select",
            "multi_select",
            "status",
            "date",
            "people",
            "relation",
            "formula",
            "rollup",
            "unique_id",
            "url",
            "email",
            "phone_number",
        }:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    elif isinstance(value.get("timestamp"), str) and value["timestamp"] in {
        "created_time",
        "last_edited_time",
    }:
        if set(value) - {"timestamp", "created_time", "last_edited_time"}:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    else:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    if operation_id not in _ARGS:
        raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")
    checked_arguments(operation_id, args, policy, *_ARGS[operation_id])
    capability = (
        "insert_content"
        if operation_id.endswith(("create", "append"))
        else "update_content"
        if operation_id.endswith("update")
        else "read_content"
    )
    require_auth(policy, _KINDS, (capability,))
    if operation_id == "notion.pages.search":
        body: dict[str, Any] = {"page_size": page_limit(args)}
        if "query" in args:
            body["query"] = text(args["query"], 2000)
        if cursor := cursor_argument(args):
            body["start_cursor"] = cursor
        return RequestPlan("POST", "/v1/search", json_body=body, headers=_HEADERS)
    if operation_id == "notion.pages.create":
        if not isinstance(args["parent_type"], str) or args["parent_type"] not in {
            "page",
            "data_source",
        }:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        parent = uuid_identifier(args["parent_id"])
        policy.require_resource(
            "pages" if args["parent_type"] == "page" else "data_sources", parent
        )
        body = {
            "parent": {args["parent_type"] + "_id": parent},
            "properties": selected_fields(args["properties"], policy, parent),
        }
        if "paragraphs" in args:
            body["children"] = _paragraphs(args["paragraphs"])
        return RequestPlan("POST", "/v1/pages", json_body=body, headers=_HEADERS)
    if operation_id.startswith("notion.pages."):
        identifier = uuid_identifier(args["page_id"])
        policy.require_resource("pages", identifier)
        if operation_id.endswith("update"):
            return RequestPlan(
                "PATCH",
                "/v1/pages/" + identifier,
                json_body={"properties": selected_fields(args["properties"], policy, identifier)},
                headers=_HEADERS,
            )
        return RequestPlan("GET", "/v1/pages/" + identifier, headers=_HEADERS)
    if operation_id.startswith("notion.blocks."):
        identifier = uuid_identifier(args["block_id"])
        policy.require_resource("blocks", identifier)
        if operation_id.endswith("append"):
            return RequestPlan(
                "PATCH",
                f"/v1/blocks/{identifier}/children",
                json_body={"children": _paragraphs(args["paragraphs"])},
                headers=_HEADERS,
            )
        query = [("page_size", str(page_limit(args)))]
        if cursor := cursor_argument(args):
            query.append(("start_cursor", cursor))
        return RequestPlan(
            "GET", f"/v1/blocks/{identifier}/children", tuple(query), headers=_HEADERS
        )
    identifier = uuid_identifier(args["data_source_id"])
    policy.require_resource("data_sources", identifier)
    if operation_id.endswith("get"):
        return RequestPlan("GET", "/v1/data_sources/" + identifier, headers=_HEADERS)
    body = {"page_size": page_limit(args)}
    if cursor := cursor_argument(args):
        body["start_cursor"] = cursor
    if "filter" in args:
        _filter(args["filter"], policy, identifier)
        body["filter"] = args["filter"]
    if "sorts" in args:
        sorts = args["sorts"]
        if not isinstance(sorts, list) or not 1 <= len(sorts) <= 10:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        for sort in sorts:
            if (
                not isinstance(sort, dict)
                or not isinstance(sort.get("direction"), str)
                or sort["direction"] not in {"ascending", "descending"}
                or set(sort) not in ({"direction", "property"}, {"direction", "timestamp"})
            ):
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            if "property" in sort and not policy.permits_field(identifier, sort["property"]):
                raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
            if "timestamp" in sort and sort["timestamp"] not in {
                "created_time",
                "last_edited_time",
            }:
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        body["sorts"] = sorts
    return RequestPlan(
        "POST", f"/v1/data_sources/{identifier}/query", json_body=body, headers=_HEADERS
    )


def _rich_text(value: Any) -> str:
    if not isinstance(value, list) or len(value) > 100:
        raise invalid()
    fragments = []
    for piece in value:
        if not isinstance(piece, dict):
            raise invalid()
        selected = piece.get("plain_text")
        if selected is None and isinstance(piece.get("text"), dict):
            selected = piece["text"].get("content")
        if not isinstance(selected, str):
            raise invalid()
        fragments.append(selected)
    return "".join(fragments)


def _page(value: Any, policy: ConnectorPolicy, field_scope: str) -> dict[str, Any]:
    result = mapping(value)
    if not isinstance(result.get("id"), str) or result.get("object") != "page":
        raise invalid()
    properties = allowed_fields(result.get("properties", {}), policy, field_scope)
    result["properties"] = properties
    result["title"] = ""
    for item in properties.values():
        if (
            isinstance(item, dict)
            and item.get("type") == "title"
            and isinstance(item.get("title"), list)
        ):
            result["title"] = _rich_text(item["title"])
            break
    return result


def _block(value: Any) -> dict[str, Any]:
    result = mapping(value)
    if not isinstance(result.get("id"), str) or not isinstance(result.get("type"), str):
        raise invalid()
    payload = result.get(result["type"], {})
    fragments = payload.get("rich_text", []) if isinstance(payload, dict) else []
    result["text"] = _rich_text(fragments)
    return result


def _finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    plan(operation_id, args, policy)
    write = operation_id.endswith(("create", "update", "append"))
    body = mapping(value, write=write)
    if body.get("object") == "error":
        raise ConnectorError("CONNECTOR_PROVIDER_REJECTED")
    if operation_id in {"notion.pages.get", "notion.pages.update", "notion.pages.create"}:
        if operation_id.endswith("create"):
            scope = args["parent_id"]
            parent = mapping(body.get("parent", {}), write=True)
            if parent.get(args["parent_type"] + "_id") != scope:
                raise invalid(dispatched_write=True)
        else:
            scope = args["page_id"]
            if body.get("id") != scope:
                raise invalid(dispatched_write=write)
        try:
            result = _page(body, policy, scope)
        except ConnectorError:
            raise invalid(dispatched_write=write) from None
        return AdapterResult(clean(result))
    if operation_id == "notion.data_sources.get":
        if body.get("id") != args["data_source_id"] or body.get("object") != "data_source":
            raise invalid()
        body["properties"] = allowed_fields(
            body.get("properties", {}), policy, args["data_source_id"]
        )
        body["title"] = _rich_text(body.get("title", []))
        return AdapterResult(clean(body))
    items = records(body.get("results"), maximum=100)
    if operation_id == "notion.pages.search":
        allowed = []
        for item in items:
            key = str(item.get("id", ""))
            if item.get("object") == "page" and policy.permits("pages", key):
                allowed.append(_page(item, policy, key))
            elif item.get("object") == "data_source" and policy.permits("data_sources", key):
                selected = dict(item)
                selected["properties"] = allowed_fields(item.get("properties", {}), policy, key)
                selected["title"] = _rich_text(item.get("title", []))
                allowed.append(selected)
        items = allowed
    elif operation_id == "notion.data_sources.query":
        items = [_page(item, policy, args["data_source_id"]) for item in items]
    else:
        items = [_block(item) for item in items]
    cursor = provider_cursor(body.get("next_cursor"))
    if type(body.get("has_more")) is not bool or (body["has_more"] and cursor is None):
        raise invalid()
    has_more = body["has_more"]
    incomplete = (
        isinstance(body.get("request_status"), dict)
        and body["request_status"].get("type") == "incomplete"
    )
    result = {
        "results": items,
        "next_cursor": cursor or "",
        "has_more": has_more,
        "incomplete": incomplete,
    }
    return AdapterResult(clean(result), next_cursor=cursor, has_more=has_more)


def finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    try:
        return _finish(operation_id, args, policy, value, response_headers)
    except ConnectorError as error:
        if (
            operation_id.endswith(("create", "update", "append"))
            and error.code == "CONNECTOR_RESPONSE_INVALID"
        ):
            raise invalid(dispatched_write=True) from None
        raise


_PAGE = object_schema(
    {"id": ID_SCHEMA, "object": string_schema(20), "title": string_schema(40_000)}, ("id", "object")
)
_BLOCK = object_schema(
    {"id": ID_SCHEMA, "type": string_schema(100), "text": string_schema(40_000)},
    ("id", "type", "text"),
)
_INPUTS = {
    "query": string_schema(2000, minimum=1),
    "page_id": ID_SCHEMA,
    "block_id": ID_SCHEMA,
    "data_source_id": ID_SCHEMA,
    "parent_id": ID_SCHEMA,
    "parent_type": {"type": "string", "enum": ["page", "data_source"]},
    "properties": OPEN_FIELDS_SCHEMA,
    "filter": OPEN_FIELDS_SCHEMA,
    "sorts": array_schema(OPEN_FIELDS_SCHEMA, 10),
    "paragraphs": array_schema(string_schema(2000), 100),
    "limit": LIMIT_SCHEMA,
    "cursor": CURSOR_SCHEMA,
}
OPERATION_DESCRIPTORS: list[dict[str, Any]] = []
for _id, (_required, _optional) in _ARGS.items():
    _write = _id.endswith(("create", "update", "append"))
    _single = _id in {
        "notion.pages.get",
        "notion.pages.create",
        "notion.pages.update",
        "notion.data_sources.get",
    }
    OPERATION_DESCRIPTORS.append(
        {
            "operation_id": _id,
            "provider": "notion",
            "label": _id.removeprefix("notion.").replace(".", " "),
            "description": (
                "Requires explicitly shared Notion resources and the configured integration's "
                "read_content, insert_content or update_content capability as appropriate. "
                "These are integration rights, not OAuth scope strings; the account policy "
                "records the reviewed capability in its scopes list."
            ),
            "effect": "write" if _write else "read",
            "input_schema": object_schema(
                {key: _INPUTS[key] for key in (*_required, *_optional)}, _required
            ),
            "output_schema": _PAGE
            if _single
            else object_schema(
                {
                    "results": array_schema(_BLOCK if ".blocks." in _id else _PAGE),
                    **PAGE_OUTPUT,
                    "incomplete": {"type": "boolean"},
                }
            ),
            "auth_modes": ["bearer", "oauth2"],
            "token_kinds": list(_KINDS),
            "oauth_scopes": [],
            "resource_fields": [
                "pages",
                "data_sources",
                "blocks",
                "allowed_fields keyed by resource UUID",
            ],
            "docs_url": "https://developers.notion.com/reference/"
            + {
                "notion.pages.search": "post-search",
                "notion.pages.get": "retrieve-a-page",
                "notion.pages.create": "post-page",
                "notion.pages.update": "patch-page",
                "notion.blocks.list": "get-block-children",
                "notion.blocks.append": "patch-block-children",
                "notion.data_sources.get": "retrieve-a-data-source",
                "notion.data_sources.query": "query-a-data-source",
            }[_id],
            "pagination_notes": (
                "One page/one block level only. Explicit cursor; shared exact resources and "
                "allowed property names only. Search is by title. Query incomplete status is "
                "retained; no implicit traversal beyond provider limits."
            ),
            "replay_notes": (
                "Create/append can duplicate content; never automatically replay uncertain "
                "writes. Property update allows only approved property names, never "
                "trash/archive/erase/template controls. API version is pinned to 2026-03-11."
            ),
        }
    )
