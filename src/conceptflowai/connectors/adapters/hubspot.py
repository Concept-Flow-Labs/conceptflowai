"""HubSpot 2026-09 CRM operations with fixed object/property authority."""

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
    identifier,
    invalid,
    mapping,
    object_schema,
    page_limit,
    provider_cursor,
    records,
    require_any_scope,
    require_auth,
    selected_fields,
    string_schema,
    text,
)
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import AdapterResult, ConnectorError, RequestPlan
from conceptflowai.workflows.documents import canonical_json

VERSION = "2026-09"
_ROOT = "/crm/objects/" + VERSION
_KINDS = ("delegated", "user", "service")
_ARGS = {
    "hubspot.records.list": (("object",), ("fields", "limit", "cursor")),
    "hubspot.records.search": (
        ("object",),
        ("fields", "query", "filter_groups", "sorts", "limit", "cursor"),
    ),
    "hubspot.records.get": (("object", "record_id"), ("fields",)),
    "hubspot.records.create": (("object", "properties"), ()),
    "hubspot.records.update": (("object", "record_id", "properties"), ()),
}


def _fields(value: Any, policy: ConnectorPolicy, object_type: str) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > 100
        or any(not isinstance(item, str) for item in value)
        or len(value) != len(set(value))
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    fields = [identifier(item, r"[A-Za-z][A-Za-z0-9_]{0,99}") for item in value]
    if any(not policy.permits_field(object_type, item) for item in fields):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    return fields


def _scope(policy: ConnectorPolicy, object_type: str, *, write: bool) -> None:
    suffix = "write" if write else "read"
    if object_type == "tickets":
        require_any_scope(policy, ("tickets", "crm.objects.tickets." + suffix))
    elif object_type in {"contacts", "companies", "deals"}:
        require_any_scope(policy, (f"crm.objects.{object_type}.{suffix}",))
    else:
        require_any_scope(policy, ("crm.objects.custom." + suffix,))


def _filter_groups(value: Any, policy: ConnectorPolicy, resource: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 1 <= len(value) <= 5:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    groups = []
    for group in value:
        if (
            not isinstance(group, dict)
            or set(group) != {"filters"}
            or not isinstance(group["filters"], list)
            or not 1 <= len(group["filters"]) <= 5
        ):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        filters = []
        for item in group["filters"]:
            if (
                not isinstance(item, dict)
                or set(item) != {"property", "operator", "value"}
                or not isinstance(item.get("operator"), str)
                or item.get("operator")
                not in {
                    "EQ",
                    "NEQ",
                    "LT",
                    "LTE",
                    "GT",
                    "GTE",
                    "CONTAINS_TOKEN",
                    "NOT_CONTAINS_TOKEN",
                }
            ):
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            field = _fields([item["property"]], policy, resource)[0]
            filters.append(
                {
                    "propertyName": field,
                    "operator": item["operator"],
                    "value": text(item["value"], 1000, empty=True),
                }
            )
        groups.append({"filters": filters})
    return groups


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    if operation_id not in _ARGS:
        raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")
    checked_arguments(operation_id, args, policy, *_ARGS[operation_id])
    require_auth(policy, _KINDS)
    object_type = identifier(args["object"], r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
    policy.require_resource("objects", object_type)
    write = operation_id.endswith(("create", "update"))
    _scope(policy, object_type, write=write)
    path = _ROOT + "/" + object_type
    if write:
        properties = selected_fields(args["properties"], policy, object_type)
        if any(key in {"hs_object_id", "objectId", "id"} for key in properties):
            raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
        if operation_id.endswith("update"):
            record_id = identifier(args["record_id"])
            return RequestPlan(
                "PATCH", path + "/" + record_id, json_body={"properties": properties}
            )
        return RequestPlan("POST", path, json_body={"properties": properties})
    fields = _fields(
        args.get("fields", list(policy.allowed_fields.get(object_type, ()))), policy, object_type
    )
    if operation_id.endswith("get"):
        record_id = identifier(args["record_id"])
        return RequestPlan(
            "GET", path + "/" + record_id, (("properties", ",".join(fields)),) if fields else ()
        )
    limit = page_limit(args)
    cursor = cursor_argument(args)
    if operation_id.endswith("list"):
        query = [("limit", str(limit)), ("archived", "false")]
        if fields:
            query.append(("properties", ",".join(fields)))
        if cursor:
            query.append(("after", cursor))
        return RequestPlan("GET", path, tuple(query))
    body: dict[str, Any] = {"limit": limit, "properties": fields}
    if cursor:
        body["after"] = cursor
    if "query" in args:
        body["query"] = text(args["query"], 1000)
    if "filter_groups" in args:
        body["filterGroups"] = _filter_groups(args["filter_groups"], policy, object_type)
    if "sorts" in args:
        sorts = args["sorts"]
        if not isinstance(sorts, list) or not 1 <= len(sorts) <= 5:
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        for sort in sorts:
            if not isinstance(sort, str):
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            _fields([sort.removeprefix("-")], policy, object_type)
        body["sorts"] = sorts
    if len(canonical_json(body)) > 3000:
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return RequestPlan("POST", path + "/search", json_body=body)


def _record(value: Any, policy: ConnectorPolicy, object_type: str) -> dict[str, Any]:
    result = mapping(value)
    if not isinstance(result.get("id"), str):
        raise invalid()
    result["properties"] = allowed_fields(result.get("properties", {}), policy, object_type)
    return result


def finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    plan(operation_id, args, policy)
    write = operation_id.endswith(("create", "update"))
    body = mapping(value, write=write)
    if operation_id.endswith(("get", "create", "update")):
        if "record_id" in args and body.get("id") != args["record_id"]:
            raise invalid(dispatched_write=write)
        try:
            result = _record(body, policy, args["object"])
        except ConnectorError:
            raise invalid(dispatched_write=write) from None
        return AdapterResult(clean(result))
    items = [
        _record(item, policy, args["object"])
        for item in records(body.get("results"), maximum=page_limit(args))
    ]
    paging = mapping(body.get("paging", {}))
    next_page = mapping(paging.get("next", {}))
    # Only the opaque offset is consumed; provider-supplied links never become destinations.
    cursor = provider_cursor(next_page.get("after"))
    if next_page and cursor is None:
        raise invalid()
    has_more = cursor is not None
    result = {"results": items, "next_cursor": cursor or "", "has_more": has_more}
    return AdapterResult(clean(result), next_cursor=cursor, has_more=has_more)


_INPUTS = {
    "object": ID_SCHEMA,
    "record_id": ID_SCHEMA,
    "fields": array_schema(ID_SCHEMA),
    "properties": OPEN_FIELDS_SCHEMA,
    "query": string_schema(1000, minimum=1),
    "filter_groups": array_schema(OPEN_FIELDS_SCHEMA, 5),
    "sorts": array_schema(string_schema(100, minimum=1), 5),
    "limit": LIMIT_SCHEMA,
    "cursor": CURSOR_SCHEMA,
}
_RECORD = object_schema(
    {
        "id": ID_SCHEMA,
        "createdAt": string_schema(100),
        "updatedAt": string_schema(100),
        "archived": {"type": "boolean"},
    },
    ("id",),
)
OPERATION_DESCRIPTORS: list[dict[str, Any]] = []
for _id, (_required, _optional) in _ARGS.items():
    _write = _id.endswith(("create", "update"))
    OPERATION_DESCRIPTORS.append(
        {
            "operation_id": _id,
            "provider": "hubspot",
            "label": _id.removeprefix("hubspot.").replace(".", " "),
            "effect": "write" if _write else "read",
            "input_schema": object_schema(
                {key: _INPUTS[key] for key in (*_required, *_optional)}, _required
            ),
            "output_schema": _RECORD
            if _id.endswith(("get", "create", "update"))
            else object_schema({"results": array_schema(_RECORD), **PAGE_OUTPUT}),
            "auth_modes": ["bearer", "oauth2"],
            "token_kinds": list(_KINDS),
            "oauth_scopes": [],
            "resource_fields": ["objects", "allowed_fields keyed by object API name"],
            "docs_url": "https://developers.hubspot.com/docs/api-reference/latest/crm/"
            + (
                "search-the-crm"
                if _id.endswith("search")
                else "objects/contacts/"
                + (
                    "create-contact"
                    if _id.endswith("create")
                    else "update-contact"
                    if _id.endswith("update")
                    else "get-contacts"
                )
            ),
            "pagination_notes": (
                "CRM version2026-09; one bounded page. Only next.after is consumed, never "
                "next.link. Search can be eventually indexed and is capped locally "
                "at100records/3000UTF8requestbytes; typed filter groups support scalar "
                "comparisons and token containment."
            ),
            "replay_notes": (
                "Object-specific CRM read/write scope is checked dynamically. No automatic "
                "replay after uncertain create/update. Search is eventually consistent and "
                "cannot establish that an uncertain write did not happen. Associations, "
                "deletion, batch writes and sensitive-data scopes are not implicit."
            ),
        }
    )
