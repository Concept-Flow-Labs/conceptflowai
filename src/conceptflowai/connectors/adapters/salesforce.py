"""Pinned Salesforce REST operations over approved objects and field names."""

from __future__ import annotations

import json
import re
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
    records,
    require_auth,
    selected_fields,
    string_schema,
    text,
)
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import AdapterResult, ConnectorError, RequestPlan

VERSION = "68.0"
_ROOT = "/services/data/v" + VERSION
_OBJECT = r"[A-Za-z][A-Za-z0-9_]{0,99}"
_FIELD = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*){0,3}"
_KINDS = ("delegated", "user", "service", "application")
_ARGS = {
    "salesforce.objects.list": ((), ()),
    "salesforce.objects.describe": (("object",), ()),
    "salesforce.records.query": (("object",), ("fields", "filters", "limit", "cursor")),
    "salesforce.records.get": (("object", "record_id"), ("fields",)),
    "salesforce.records.create": (("object", "fields"), ()),
    "salesforce.records.update": (("object", "record_id", "fields"), ("if_unmodified_since",)),
}


def _field_names(value: Any, policy: ConnectorPolicy, resource: str) -> list[str]:
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 50
        or any(not isinstance(item, str) for item in value)
        or len(value) != len(set(value))
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    result = [identifier(item, _FIELD) for item in value]
    if any(not policy.permits_field(resource, item) for item in result):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    return result


def _literal(value: Any) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) in (int, float):
        return json.dumps(value, allow_nan=False)
    if isinstance(value, str):
        return "'" + text(value, 2000, empty=True).replace("\\", "\\\\").replace("'", "\\'") + "'"
    raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    if operation_id not in _ARGS:
        raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")
    checked_arguments(operation_id, args, policy, *_ARGS[operation_id])
    require_auth(policy, _KINDS, ("api",))
    if operation_id == "salesforce.objects.list":
        return RequestPlan("GET", _ROOT + "/sobjects/")
    object_type = identifier(args["object"], _OBJECT)
    policy.require_resource("objects", object_type)
    if operation_id == "salesforce.objects.describe":
        return RequestPlan("GET", f"{_ROOT}/sobjects/{object_type}/describe")
    if operation_id == "salesforce.records.query":
        fields = _field_names(
            args.get("fields", list(policy.allowed_fields.get(object_type, ()))),
            policy,
            object_type,
        )
        limit = page_limit(args)
        if cursor := cursor_argument(args):
            locator = identifier(cursor, r"[A-Za-z0-9_-]{1,200}")
            return RequestPlan("GET", _ROOT + "/query/" + locator)
        query = "SELECT " + ",".join(fields) + " FROM " + object_type
        if "filters" in args:
            filters = args["filters"]
            if not isinstance(filters, list) or not 1 <= len(filters) <= 20:
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            clauses = []
            operators = {"eq": "=", "ne": "!=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
            for item in filters:
                if (
                    not isinstance(item, dict)
                    or set(item) != {"field", "operator", "value"}
                    or not isinstance(item.get("operator"), str)
                    or item.get("operator") not in operators
                ):
                    raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
                field = _field_names([item["field"]], policy, object_type)[0]
                clauses.append(
                    field + " " + operators[item["operator"]] + " " + _literal(item["value"])
                )
            query += " WHERE " + " AND ".join(clauses)
        query += " LIMIT " + str(limit)
        return RequestPlan("GET", _ROOT + "/query", (("q", query),))
    if operation_id == "salesforce.records.create":
        write_fields = selected_fields(args["fields"], policy, object_type)
        if "Id" in write_fields or any(re.fullmatch(_OBJECT, key) is None for key in write_fields):
            raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
        return RequestPlan("POST", f"{_ROOT}/sobjects/{object_type}/", json_body=write_fields)
    record_id = identifier(args["record_id"], r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?")
    path = f"{_ROOT}/sobjects/{object_type}/{record_id}"
    if operation_id == "salesforce.records.get":
        fields = _field_names(
            args.get("fields", list(policy.allowed_fields.get(object_type, ()))),
            policy,
            object_type,
        )
        return RequestPlan("GET", path, (("fields", ",".join(fields)),))
    write_fields = selected_fields(args["fields"], policy, object_type)
    if "Id" in write_fields or any(re.fullmatch(_OBJECT, key) is None for key in write_fields):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    headers: tuple[tuple[str, str], ...] = ()
    if "if_unmodified_since" in args:
        condition = text(args["if_unmodified_since"], 100)
        if any(ord(char) < 32 or ord(char) == 127 for char in condition):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        headers = (("If-Unmodified-Since", condition),)
    return RequestPlan("PATCH", path, json_body=write_fields, headers=headers)


def _record(value: Any, policy: ConnectorPolicy, object_type: str) -> dict[str, Any]:
    result = mapping(value)
    attributes = mapping(result.get("attributes", {}))
    if attributes.get("type") != object_type:
        raise ConnectorError("CONNECTOR_RESOURCE_FORBIDDEN")
    return allowed_fields(
        {key: value for key, value in result.items() if key != "attributes"}, policy, object_type
    )


def finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    plan(operation_id, args, policy)
    if operation_id == "salesforce.records.update":
        if value is not None:
            raise invalid(dispatched_write=True)
        return AdapterResult({"id": args["record_id"], "updated": True})
    write = operation_id.endswith("create")
    body = mapping(value, write=write)
    if operation_id == "salesforce.records.create":
        if body.get("success") is False:
            raise ConnectorError("CONNECTOR_PROVIDER_REJECTED")
        if (
            body.get("success") is not True
            or not isinstance(body.get("id"), str)
            or body.get("errors") not in (None, [])
        ):
            raise invalid(dispatched_write=True)
        return AdapterResult({"id": body["id"], "success": True})
    if operation_id == "salesforce.objects.list":
        items = [
            item
            for item in records(body.get("sobjects"))
            if policy.permits("objects", str(item.get("name", "")))
        ]
        return AdapterResult(clean({"sobjects": items}))
    object_type = args["object"]
    if operation_id == "salesforce.objects.describe":
        if body.get("name") != object_type:
            raise invalid()
        body["fields"] = [
            item
            for item in records(body.get("fields"))
            if isinstance(item.get("name"), str) and policy.permits_field(object_type, item["name"])
        ]
        # Relationships reveal other objects; only the selected object's field metadata is returned.
        body.pop("childRelationships", None)
        return AdapterResult(clean(body))
    if operation_id == "salesforce.records.get":
        if body.get("Id") is not None and body["Id"] != args["record_id"]:
            raise invalid()
        return AdapterResult(clean(_record(body, policy, object_type)))
    items = records(body.get("records"), maximum=page_limit(args))
    if args.get("cursor") and not items:
        # An opaque server locator does not itself prove its original object scope.
        raise ConnectorError("CONNECTOR_CURSOR_SCOPE_UNVERIFIED")
    filtered = [_record(item, policy, object_type) for item in items]
    next_url = body.get("nextRecordsUrl")
    cursor = None
    if next_url is not None:
        if (
            not isinstance(next_url, str)
            or re.fullmatch(re.escape(_ROOT) + r"/query/[A-Za-z0-9_-]{1,200}", next_url) is None
        ):
            raise invalid()
        cursor = next_url.rsplit("/", 1)[1]
    if (
        type(body.get("done")) is not bool
        or type(body.get("totalSize")) is not int
        or body["totalSize"] < 0
    ):
        raise invalid()
    if body["done"] is False and cursor is None:
        raise invalid()
    has_more = not body["done"]
    return AdapterResult(
        clean(
            {
                "records": filtered,
                "total_size": body["totalSize"],
                "next_cursor": cursor or "",
                "has_more": has_more,
            }
        ),
        next_cursor=cursor,
        has_more=has_more,
    )


_INPUTS = {
    "object": ID_SCHEMA,
    "record_id": ID_SCHEMA,
    "fields": array_schema(ID_SCHEMA, 50),
    "filters": array_schema(OPEN_FIELDS_SCHEMA, 20),
    "limit": LIMIT_SCHEMA,
    "cursor": CURSOR_SCHEMA,
    "if_unmodified_since": string_schema(100, minimum=1),
}
OPERATION_DESCRIPTORS: list[dict[str, Any]] = []
for _id, (_required, _optional) in _ARGS.items():
    _write = _id.endswith(("create", "update"))
    _properties = {key: _INPUTS[key] for key in (*_required, *_optional)}
    if _write:
        _properties["fields"] = OPEN_FIELDS_SCHEMA
    if _id.endswith("list"):
        _output = object_schema(
            {
                "sobjects": array_schema(
                    object_schema(
                        {"name": string_schema(100), "label": string_schema(200)}, ("name",)
                    ),
                    2000,
                )
            }
        )
    elif _id.endswith("describe"):
        _output = object_schema(
            {
                "name": string_schema(100),
                "fields": array_schema(
                    object_schema(
                        {"name": string_schema(100), "type": string_schema(100)}, ("name",)
                    ),
                    2000,
                ),
            }
        )
    elif _id.endswith("query"):
        _output = object_schema(
            {
                "records": array_schema(object_schema({"Id": ID_SCHEMA}, ()), 2000),
                "total_size": {"type": "integer", "minimum": 0},
                **PAGE_OUTPUT,
            }
        )
    elif _id.endswith("get"):
        _output = object_schema({"Id": ID_SCHEMA}, ())
    else:
        _output = object_schema(
            {
                "id": ID_SCHEMA,
                "updated" if _id.endswith("update") else "success": {"type": "boolean"},
            }
        )
    OPERATION_DESCRIPTORS.append(
        {
            "operation_id": _id,
            "provider": "salesforce",
            "label": _id.removeprefix("salesforce.").replace(".", " "),
            "effect": "write" if _write else "read",
            "input_schema": object_schema(_properties, _required),
            "output_schema": _output,
            "auth_modes": ["bearer", "oauth2"],
            "token_kinds": list(_KINDS),
            "oauth_scopes": ["api"],
            "resource_fields": ["objects", "allowed_fields keyed by object API name"],
            "docs_url": "https://developer.salesforce.com/docs/platform/api-rest/guide/"
            + (
                "resources-query.html"
                if _id.endswith("query")
                else "resources-sobject-retrieve-patch.html"
                if _id.endswith("update")
                else "resources-sobject-basic-info.html"
            ),
            "pagination_notes": (
                "REST version68.0; one page only. QueryMore accepts a locator, never an "
                "arbitrary next URL; every returned row's object type is rechecked. Query "
                "filters are bounded typed comparisons joined by AND, not arbitrary SOQL. "
                "Empty cursor pages fail closed when scope cannot be proven."
            ),
            "replay_notes": (
                "Create is not automatically replayed after uncertain dispatch. Updates may "
                "use If-Unmodified-Since; conflicts require fresh review. New OAuth setup "
                "uses an External Client App and org/user API permissions."
            ),
        }
    )
