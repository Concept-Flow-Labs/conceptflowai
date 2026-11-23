"""Bounded, top-level MongoDB document operations for the trusted DB child."""

import importlib
import re
from dataclasses import dataclass, field
from typing import Any

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.database import (
    _OPERATORS,
    _WRITE_OUTPUT,
    _identifier,
    _json,
    _object,
    _scalar,
    _text,
)

MAX_DOCUMENTS = 100
_OBJECT_ID = re.compile(r"[0-9a-fA-F]{24}\Z")
_FILTER = _object(
    {
        "field": _text(),
        "operator": {"type": "string", "enum": list(_OPERATORS)},
        "value_json": _text(65_536),
    }
)
_SCHEMAS = {
    "find": _object(
        {
            "collection": _text(),
            "fields": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "uniqueItems": True,
                "items": _text(),
            },
            "filters": {"type": "array", "maxItems": 20, "items": _FILTER},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_DOCUMENTS},
        },
        ["collection", "fields"],
    ),
    "insert": _object({"collection": _text(), "values_json": _text(65_536)}),
    "update": _object(
        {
            "collection": _text(),
            "values_json": _text(65_536),
            "id_json": _text(65_536),
            "object_id": {"type": "boolean"},
        },
        ["collection", "values_json", "id_json"],
    ),
}
_FIND_OUTPUT = _object(
    {
        "document_count": {"type": "integer", "minimum": 0, "maximum": MAX_DOCUMENTS},
        "truncated": {"type": "boolean"},
    }
)
DOCS = "https://www.mongodb.com/docs/languages/python/pymongo-driver/current/crud/"
OPERATION_DESCRIPTORS = [
    {
        "operation_id": f"mongodb.{action}",
        "provider": "mongodb",
        "label": label,
        "description": description,
        "effect": "read" if action == "find" else "write",
        "input_schema": _SCHEMAS[action],
        "output_schema": _FIND_OUTPUT if action == "find" else _WRITE_OUTPUT,
        "auth_modes": ["database"],
        "token_kinds": ["service"],
        "resource_fields": ["collections"],
        "docs_url": DOCS,
        "pagination_notes": "One bounded result; find signals truncation at the selected limit.",
        "replay_notes": "Writes need approval and are never automatically retried.",
        "limits": {"max_page_items": MAX_DOCUMENTS},
    }
    for action, label, description in (
        (
            "find",
            "Find approved MongoDB documents",
            "Match scalar comparisons on approved fields. Declare documents in the output "
            "schema to consume projected top-level fields.",
        ),
        ("insert", "Insert a MongoDB document", "Insert one document with approved scalar fields."),
        (
            "update",
            "Update a MongoDB document",
            "Set approved scalar fields on one document identified by its immutable _id. "
            "Set object_id for a 24-digit hexadecimal BSON ObjectId.",
        ),
    )
]


@dataclass(frozen=True)
class DocumentPlan:
    collection: str = field(repr=False)
    fields: tuple[str, ...] = ()
    filters: tuple[tuple[str, str, Any], ...] = field(default=(), repr=False)
    limit: int = MAX_DOCUMENTS
    values: dict[str, Any] = field(default_factory=dict, repr=False)
    identity: Any = field(default=None, repr=False)
    object_id: bool = False


def _allowed_field(value: Any, collection: str, policy: ConnectorPolicy) -> str:
    name = _identifier(value)
    if not policy.permits_field(collection, name):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    return name


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> DocumentPlan:
    policy.require_operation(operation_id)
    provider, _, action = operation_id.partition(".")
    if provider != "mongodb" or policy.provider != provider or policy.auth_mode != "database":
        raise ConnectorError("CONNECTOR_POLICY_MISMATCH")
    schema = _SCHEMAS.get(action)
    if schema is None or not set(schema["required"]) <= args.keys() <= schema["properties"].keys():
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    collection = _identifier(args["collection"])
    policy.require_resource("collections", collection)
    if action == "find":
        fields, filters, limit = args["fields"], args.get("filters", []), args.get("limit", 100)
        if (
            not isinstance(fields, list)
            or not 1 <= len(fields) <= 50
            or not isinstance(filters, list)
            or len(filters) > 20
            or type(limit) is not int
            or not 1 <= limit <= MAX_DOCUMENTS
        ):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        selected = tuple(_allowed_field(name, collection, policy) for name in fields)
        if len(set(selected)) != len(selected):
            raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
        conditions = []
        for item in filters:
            if (
                not isinstance(item, dict)
                or set(item) != {"field", "operator", "value_json"}
                or not isinstance(item["operator"], str)
                or item["operator"] not in _OPERATORS
            ):
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            name = _allowed_field(item["field"], collection, policy)
            value = _json(item["value_json"])
            if not _scalar(value):
                raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
            conditions.append((name, "$" + item["operator"], value))
        return DocumentPlan(collection, selected, tuple(conditions), limit)

    values = _json(args["values_json"])
    if (
        not isinstance(values, dict)
        or not 1 <= len(values) <= 50
        or any(not _scalar(value) for value in values.values())
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    for name in values:
        _allowed_field(name, collection, policy)
    if action == "insert":
        return DocumentPlan(collection, values=values)
    _allowed_field("_id", collection, policy)
    if "_id" in values:
        raise ConnectorError("CONNECTOR_PRIMARY_KEY_IMMUTABLE")
    identity = _json(args["id_json"])
    object_id = args.get("object_id", False)
    if (
        type(object_id) is not bool
        or type(identity) not in {str, int}
        or (object_id and (not isinstance(identity, str) or not _OBJECT_ID.fullmatch(identity)))
    ):
        raise ConnectorError("CONNECTOR_ARGUMENT_INVALID")
    return DocumentPlan(collection, values=values, identity=identity, object_id=object_id)


def run(action: str, selected: DocumentPlan, collection: Any, *, timeout_ms: int) -> dict[str, Any]:
    from conceptflowai.connectors.database import normalize_cell

    bson = importlib.import_module("bson")

    def normalize(value: Any, depth: int = 0) -> Any:
        if depth > 32:
            raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
        if isinstance(value, (bson.ObjectId, bson.Decimal128)):
            value = str(value)
        if isinstance(value, bson.Int64):
            value = int(value)
        if isinstance(value, list):
            return [normalize(item, depth + 1) for item in value]
        if isinstance(value, dict):
            return {name: normalize(item, depth + 1) for name, item in value.items()}
        return normalize_cell(value, depth)

    if action == "find":
        clauses = [{name: {op: value}} for name, op, value in selected.filters]
        projection = dict.fromkeys(selected.fields, 1)
        projection.setdefault("_id", 0)
        with collection.find(
            {"$and": clauses} if clauses else {},
            projection,
            limit=selected.limit + 1,
            max_time_ms=timeout_ms,
        ) as cursor:
            rows = list(cursor)
        if len(rows) > selected.limit + 1:
            raise ConnectorError("CONNECTOR_OUTPUT_LIMIT")
        documents = [
            {name: normalize(row[name]) for name in selected.fields if name in row}
            for row in rows[: selected.limit]
        ]
        return {
            "documents": documents,
            "document_count": len(documents),
            "truncated": len(rows) > selected.limit,
        }
    if action == "insert":
        result = collection.insert_one(selected.values)
        if not result.acknowledged:
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=True)
        return {"affected_rows": 1}
    identity = bson.ObjectId(selected.identity) if selected.object_id else selected.identity
    result = collection.update_one({"_id": {"$eq": identity}}, {"$set": selected.values})
    return {"affected_rows": result.modified_count}
