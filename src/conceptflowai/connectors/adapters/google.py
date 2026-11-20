"""Bounded Google Drive/Sheets requests; no credentials, HTTP or hidden pagination.

Official contracts checked 20 November 2026. Drive file access is constrained by
OAuth grants and exact operator resource IDs; drive.file is not whole-drive access.
Sheet ranges are application restrictions, not Google OAuth scope boundaries.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from jsonschema import Draft202012Validator

from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import (
    MAX_BINARY_BYTES,
    MAX_CURSOR_LENGTH,
    MAX_JSON_BYTES,
    AdapterResult,
    ConnectorError,
    RequestPlan,
)
from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.contract import encode_json
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded, canonical_json

DRIVE_DOCS = "https://developers.google.com/workspace/drive/api/reference/rest/v3/files"
SHEETS_DOCS = "https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
DRIVE_FILE = DRIVE_SCOPE + ".file"
DRIVE_READ = DRIVE_SCOPE + ".readonly"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SHEETS_READ = SHEETS_SCOPE + ".readonly"
_ID = re.compile(r"[A-Za-z0-9_-]{1,200}\Z")
_MEDIA = re.compile(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+\Z")
_FILE_FIELDS = "id,name,mimeType,size,modifiedTime,parents,version,md5Checksum,description"
_EXPORT_TYPES = (
    "application/pdf",
    "text/plain",
    "text/csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
)


def _text(maximum: int = 200, minimum: int = 1) -> dict[str, Any]:
    return {"type": "string", "minLength": minimum, "maxLength": maximum}


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


_FILE_OUTPUT = _object(
    {
        "id": _text(),
        "name": _text(1024, 0),
        "mime_type": _text(),
        "size_bytes": _text(30, 0),
        "modified_at": _text(),
        "parent_ids": {"type": "array", "items": _text(), "maxItems": 100},
        "version": _text(30, 0),
        "md5_checksum": _text(64, 0),
        "description": _text(10_000, 0),
    },
    ["id", "name"],
)
_BINARY_OUTPUT = _object(
    {"content_base64": _text(131_072, 0), "media_type": _text(200)},
)
_SHEET_METADATA = _object(
    {
        "spreadsheet_id": _text(),
        "title": _text(1024, 0),
        "sheets": {
            "type": "array",
            "maxItems": 1000,
            "items": _object(
                {
                    "sheet_id": {"type": "integer", "minimum": 0},
                    "title": _text(1024, 0),
                    "row_count": {"type": "integer", "minimum": 0},
                    "column_count": {"type": "integer", "minimum": 0},
                },
                ["sheet_id", "title"],
            ),
        },
    }
)
_VALUES_INPUT = {
    "type": "array",
    "maxItems": 100,
    "items": {"type": "array", "maxItems": 100, "items": {}},
}
_VALUES_OUTPUT = _object(
    {
        "range": _text(1000, 0),
        "rows": {
            "type": "array",
            "maxItems": 1000,
            "items": {"type": "array", "maxItems": 1000, "items": _text(65_536, 0)},
        },
    }
)
_WRITE_OUTPUT = _object(
    {
        "spreadsheet_id": _text(),
        "updated_range": _text(1000, 0),
        "updated_rows": {"type": "integer", "minimum": 0},
        "updated_columns": {"type": "integer", "minimum": 0},
        "updated_cells": {"type": "integer", "minimum": 0},
    },
    ["spreadsheet_id"],
)


def _descriptor(
    operation: str,
    label: str,
    effect: str,
    inputs: dict[str, Any],
    output: dict[str, Any],
    resources: tuple[str, ...],
    *,
    pagination: str = "One bounded result; no automatic traversal.",
) -> dict[str, Any]:
    provider = operation.split(".", 1)[0]
    scopes = (
        [DRIVE_FILE, DRIVE_READ, DRIVE_SCOPE]
        if provider == "google_drive" and effect == "read"
        else [DRIVE_FILE, DRIVE_SCOPE]
        if provider == "google_drive"
        else [DRIVE_FILE, SHEETS_READ, SHEETS_SCOPE, DRIVE_READ, DRIVE_SCOPE]
        if effect == "read"
        else [DRIVE_FILE, SHEETS_SCOPE, DRIVE_SCOPE]
    )
    return {
        "operation_id": operation,
        "provider": provider,
        "label": label,
        "effect": effect,
        "input_schema": inputs,
        "output_schema": output,
        "auth_modes": ["oauth2", "bearer"],
        "token_kinds": ["delegated", "service"],
        "oauth_scopes": scopes,
        "resource_fields": list(resources),
        "docs_url": DRIVE_DOCS if provider == "google_drive" else SHEETS_DOCS,
        "pagination_notes": pagination,
        "replay_notes": (
            "Read may be repeated within explicit request limits."
            if effect == "read"
            else "No automatic mutation retry; a lost post-dispatch response has uncertain outcome."
        ),
        "description": (
            "OAuth scopes listed are alternatives. Exact resource allowlists still apply. "
            "Drive file scope covers only files shared with/opened by/created by this app."
            if provider == "google_drive"
            else "Scope alternatives grant spreadsheet-file access, never a per-tab/range grant. "
            "Ranges must be explicitly allowlisted; writes use RAW; range reads return text cells. "
            "For writes supply native values or values_json encoding a scalar matrix, never both. "
            "Append ranges locate a logical table and do not bound the final destination cells; "
            "append authority allows extending that table within the approved spreadsheet."
        ),
    }


OPERATION_DESCRIPTORS = [
    _descriptor(
        "google_drive.files_list",
        "List files in an approved folder",
        "read",
        _object(
            {
                "folder_id": _text(),
                "name_contains": _text(200),
                "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
                "cursor": _text(MAX_CURSOR_LENGTH),
            },
            ["folder_id"],
        ),
        _object(
            {
                "items": {"type": "array", "maxItems": 100, "items": _FILE_OUTPUT},
                "incomplete_search": {"type": "boolean"},
            }
        ),
        ("folder_id",),
        pagination=(
            "One page of at most100items. Opaque next cursor is explicit; "
            "incomplete search is surfaced."
        ),
    ),
    _descriptor(
        "google_drive.file_get",
        "Read file metadata",
        "read",
        _object({"file_id": _text()}),
        _FILE_OUTPUT,
        ("file_id",),
    ),
    _descriptor(
        "google_drive.file_download",
        "Download a bounded file",
        "read",
        _object({"file_id": _text()}),
        _BINARY_OUTPUT,
        ("file_id",),
    ),
    _descriptor(
        "google_drive.file_export",
        "Export a supported Workspace document",
        "read",
        _object(
            {"file_id": _text(), "media_type": {"type": "string", "enum": list(_EXPORT_TYPES)}}
        ),
        _BINARY_OUTPUT,
        ("file_id",),
    ),
    _descriptor(
        "google_drive.folder_create",
        "Create a folder",
        "write",
        _object({"parent_id": _text(), "name": _text(255)}),
        _FILE_OUTPUT,
        ("parent_id",),
    ),
    _descriptor(
        "google_drive.file_create",
        "Create a bounded file",
        "write",
        _object(
            {
                "parent_id": _text(),
                "name": _text(255),
                "media_type": _text(),
                "content_base64": _text(131_072, 0),
            }
        ),
        _FILE_OUTPUT,
        ("parent_id",),
    ),
    _descriptor(
        "google_drive.file_update",
        "Replace file content or approved metadata",
        "write",
        _object(
            {
                "file_id": _text(),
                "name": _text(255),
                "description": _text(10_000, 0),
                "media_type": _text(),
                "content_base64": _text(131_072, 0),
            },
            ["file_id"],
        ),
        _FILE_OUTPUT,
        ("file_id",),
    ),
    _descriptor(
        "google_sheets.spreadsheet_get",
        "Read spreadsheet metadata",
        "read",
        _object({"spreadsheet_id": _text()}),
        _SHEET_METADATA,
        ("spreadsheet_id",),
    ),
    _descriptor(
        "google_sheets.values_get",
        "Read a bounded range as text cells",
        "read",
        _object(
            {
                "spreadsheet_id": _text(),
                "range": _text(1000),
                "render_option": {
                    "type": "string",
                    "enum": ["FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA"],
                },
            },
            ["spreadsheet_id", "range"],
        ),
        _VALUES_OUTPUT,
        ("spreadsheet_id", "range"),
    ),
    _descriptor(
        "google_sheets.spreadsheet_create",
        "Create a spreadsheet",
        "write",
        _object({"title": _text(255)}),
        _SHEET_METADATA,
        (),
    ),
    _descriptor(
        "google_sheets.values_update",
        "Write exact range values (RAW)",
        "write",
        _object(
            {
                "spreadsheet_id": _text(),
                "range": _text(1000),
                "values": _VALUES_INPUT,
                "values_json": _text(131_072),
            },
            ["spreadsheet_id", "range"],
        ),
        _WRITE_OUTPUT,
        ("spreadsheet_id", "range"),
    ),
    _descriptor(
        "google_sheets.values_append",
        "Append rows (RAW)",
        "write",
        _object(
            {
                "spreadsheet_id": _text(),
                "range": _text(1000),
                "values": _VALUES_INPUT,
                "values_json": _text(131_072),
            },
            ["spreadsheet_id", "range"],
        ),
        _WRITE_OUTPUT,
        ("spreadsheet_id", "range"),
    ),
]
_DESCRIPTORS = {item["operation_id"]: item for item in OPERATION_DESCRIPTORS}


def _invalid() -> ConnectorError:
    return ConnectorError("CONNECTOR_ARGUMENTS_INVALID")


def _validate(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> None:
    descriptor = _DESCRIPTORS.get(operation_id)
    if descriptor is None or policy.provider != operation_id.split(".", 1)[0]:
        raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")
    policy.require_operation(operation_id)
    expected = (
        "https://www.googleapis.com"
        if policy.provider == "google_drive"
        else "https://sheets.googleapis.com"
    )
    if policy.base_url.rstrip("/") != expected or policy.auth_mode not in {"oauth2", "bearer"}:
        raise ConnectorError("CONNECTOR_POLICY_INVALID")
    if policy.token_kind not in {"delegated", "service"}:
        raise ConnectorError("CONNECTOR_AUTH_MODE_UNSUPPORTED")
    if not set(policy.scopes).intersection(descriptor["oauth_scopes"]):
        raise ConnectorError("CONNECTOR_SCOPE_REQUIRED")
    try:
        _bounded(args)
        if len(canonical_json(args)) > MAX_JSON_BYTES or not Draft202012Validator(
            descriptor["input_schema"]
        ).is_valid(args):
            raise ValueError
    except (ValueError, TypeError, RecursionError, WorkflowDocumentError):
        raise _invalid() from None
    for name in descriptor["resource_fields"]:
        value = args[name]
        if name != "range" and (not isinstance(value, str) or _ID.fullmatch(value) is None):
            raise _invalid()
        policy.require_resource(name, value)
    if "range" in args:
        _range_size(args["range"])
    if operation_id in {"google_sheets.values_update", "google_sheets.values_append"}:
        values = _values(args)
        height, width = _range_size(args["range"])
        if operation_id.endswith(".values_update") and (
            len(values) > height or any(len(row) > width for row in values)
        ):
            raise _invalid()
    if "cursor" in args and any(ord(char) < 32 or ord(char) == 127 for char in args["cursor"]):
        raise _invalid()
    if "name" in args and (
        args["name"] in {".", ".."} or "/" in args["name"] or "\\" in args["name"]
    ):
        raise _invalid()


def _range_size(value: str) -> tuple[int, int]:
    match = re.fullmatch(
        r"(?:'(?:[^'\r\n]|'')+'|[^!\r\n]+)!([A-Za-z]+)([1-9][0-9]*):([A-Za-z]+)([1-9][0-9]*)",
        value,
    )
    if match is None:
        raise _invalid()

    def column(text: str) -> int:
        position = 0
        for char in text.upper():
            position = position * 26 + ord(char) - 64
        return position

    width = column(match[3]) - column(match[1]) + 1
    height = int(match[4]) - int(match[2]) + 1
    if not (0 < width <= 1000 and 0 < height <= 1000 and width * height <= 10_000):
        raise _invalid()
    return height, width


def _values(args: dict[str, Any]) -> list[list[Any]]:
    if ("values" in args) == ("values_json" in args):
        raise _invalid()
    try:
        values = args.get("values")
        if "values_json" in args:
            values = json.loads(args["values_json"])
        _bounded(values)
        encode_json(values, MAX_JSON_BYTES, "CONNECTOR_ARGUMENTS_INVALID")
        if (
            not isinstance(values, list)
            or not 0 < len(values) <= 100
            or not any(values)
            or any(not isinstance(row, list) or len(row) > 100 for row in values)
            or any(type(value) not in {str, int, float, bool} for row in values for value in row)
            or any(
                type(value) is int and abs(value) > 9_007_199_254_740_991
                for row in values
                for value in row
            )
        ):
            raise ValueError
    except (ValueError, TypeError, SandboxError, WorkflowDocumentError, RecursionError):
        raise _invalid() from None
    return values


def _content(args: dict[str, Any]) -> bytes:
    try:
        value = base64.b64decode(args["content_base64"], validate=True)
        if len(value) > MAX_BINARY_BYTES or not _MEDIA.fullmatch(args.get("media_type", "")):
            raise ValueError
        return value
    except (ValueError, TypeError, binascii.Error):
        raise _invalid() from None


def _multipart(metadata: dict[str, Any], content: bytes, media_type: str) -> tuple[bytes, str]:
    encoded = canonical_json(metadata)
    boundary = "cfa_" + hashlib.sha256(encoded + b"\0" + content).hexdigest()
    body = (
        b"--"
        + boundary.encode()
        + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        + encoded
        + b"\r\n--"
        + boundary.encode()
        + b"\r\nContent-Type: "
        + media_type.encode("ascii")
        + b"\r\n\r\n"
        + content
        + b"\r\n--"
        + boundary.encode()
        + b"--\r\n"
    )
    return body, "multipart/related; boundary=" + boundary


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    """Construct one request within exact configured resource/scope authority."""
    _validate(operation_id, args, policy)
    operation = operation_id.split(".", 1)[1]
    if policy.provider == "google_drive":
        file_id = quote(args.get("file_id", ""), safe="")
        if operation == "files_list":
            folder = args["folder_id"]
            query = f"'{folder}' in parents and trashed = false"
            if "name_contains" in args:
                escaped = args["name_contains"].replace("\\", "\\\\").replace("'", "\\'")
                query += f" and name contains '{escaped}'"
            params = [
                ("q", query),
                ("pageSize", str(args.get("page_size", 50))),
                ("fields", f"nextPageToken,incompleteSearch,files({_FILE_FIELDS})"),
                ("supportsAllDrives", "true"),
                ("includeItemsFromAllDrives", "true"),
            ]
            if "cursor" in args:
                params.append(("pageToken", args["cursor"]))
            return RequestPlan("GET", "/drive/v3/files", tuple(params))
        if operation == "file_get":
            return RequestPlan(
                "GET",
                f"/drive/v3/files/{file_id}",
                (("fields", _FILE_FIELDS), ("supportsAllDrives", "true")),
            )
        if operation in {"file_download", "file_export"}:
            binary_params = (
                (("alt", "media"), ("supportsAllDrives", "true"))
                if operation == "file_download"
                else (("mimeType", args["media_type"]),)
            )
            return RequestPlan(
                "GET",
                f"/drive/v3/files/{file_id}" + ("/export" if operation == "file_export" else ""),
                binary_params,
                response_kind="binary",
            )
        if operation == "folder_create":
            return RequestPlan(
                "POST",
                "/drive/v3/files",
                (("fields", _FILE_FIELDS), ("supportsAllDrives", "true")),
                json_body={
                    "name": args["name"],
                    "mimeType": "application/vnd.google-apps.folder",
                    "parents": [args["parent_id"]],
                },
            )
        if operation == "file_create":
            content = _content(args)
            body, media = _multipart(
                {"name": args["name"], "parents": [args["parent_id"]]}, content, args["media_type"]
            )
            return RequestPlan(
                "POST",
                "/upload/drive/v3/files",
                (
                    ("uploadType", "multipart"),
                    ("fields", _FILE_FIELDS),
                    ("supportsAllDrives", "true"),
                ),
                headers=(("Content-Type", media),),
                body_bytes=body,
            )
        if operation == "file_update":
            metadata = {name: args[name] for name in ("name", "description") if name in args}
            if any(not policy.permits_field("file_metadata", name) for name in metadata):
                raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
            if "content_base64" in args:
                content = _content(args)
                if metadata:
                    body, media = _multipart(metadata, content, args["media_type"])
                    return RequestPlan(
                        "PATCH",
                        f"/upload/drive/v3/files/{file_id}",
                        (
                            ("uploadType", "multipart"),
                            ("fields", _FILE_FIELDS),
                            ("supportsAllDrives", "true"),
                        ),
                        headers=(("Content-Type", media),),
                        body_bytes=body,
                    )
                return RequestPlan(
                    "PATCH",
                    f"/upload/drive/v3/files/{file_id}",
                    (
                        ("uploadType", "media"),
                        ("fields", _FILE_FIELDS),
                        ("supportsAllDrives", "true"),
                    ),
                    headers=(("Content-Type", args["media_type"]),),
                    body_bytes=content,
                )
            if not metadata or "media_type" in args:
                raise _invalid()
            return RequestPlan(
                "PATCH",
                f"/drive/v3/files/{file_id}",
                (("fields", _FILE_FIELDS), ("supportsAllDrives", "true")),
                json_body=metadata,
            )
    spreadsheet = quote(args.get("spreadsheet_id", ""), safe="")
    path = f"/v4/spreadsheets/{spreadsheet}"
    if operation == "spreadsheet_get":
        return RequestPlan(
            "GET",
            path,
            (
                (
                    "fields",
                    "spreadsheetId,properties(title),sheets(properties(sheetId,title,gridProperties))",
                ),
                ("includeGridData", "false"),
            ),
        )
    if operation == "spreadsheet_create":
        return RequestPlan(
            "POST", "/v4/spreadsheets", json_body={"properties": {"title": args["title"]}}
        )
    range_path = path + "/values/" + quote(args["range"], safe="")
    if operation == "values_get":
        return RequestPlan(
            "GET",
            range_path,
            (
                ("majorDimension", "ROWS"),
                ("valueRenderOption", args.get("render_option", "FORMATTED_VALUE")),
            ),
        )
    value_body = {"range": args["range"], "majorDimension": "ROWS", "values": _values(args)}
    if operation == "values_update":
        return RequestPlan(
            "PUT",
            range_path,
            (("valueInputOption", "RAW"), ("includeValuesInResponse", "false")),
            json_body=value_body,
        )
    if operation == "values_append":
        return RequestPlan(
            "POST",
            range_path + ":append",
            (
                ("valueInputOption", "RAW"),
                ("insertDataOption", "INSERT_ROWS"),
                ("includeValuesInResponse", "false"),
            ),
            json_body=value_body,
        )
    raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")


def _string(
    record: dict[str, Any], key: str, *, required: bool = False, maximum: int = 10_000
) -> str | None:
    value = record.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > maximum or (required and not value):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    return value


def _file(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    result: dict[str, Any] = {
        "id": _string(value, "id", required=True, maximum=200),
        "name": _string(value, "name", required=True, maximum=1024),
    }
    for name, remote in {
        "mime_type": "mimeType",
        "size_bytes": "size",
        "modified_at": "modifiedTime",
        "version": "version",
        "md5_checksum": "md5Checksum",
        "description": "description",
    }.items():
        text = _string(value, remote)
        if text is not None:
            result[name] = text
    parents = value.get("parents")
    if parents is not None:
        if (
            not isinstance(parents, list)
            or len(parents) > 100
            or any(not isinstance(item, str) or len(item) > 200 for item in parents)
        ):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        result["parent_ids"] = parents
    return result


def _sheet_metadata(value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("properties"), dict)
        or not isinstance(value.get("sheets", []), list)
        or len(value.get("sheets", [])) > 1000
    ):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    result: dict[str, Any] = {
        "spreadsheet_id": _string(value, "spreadsheetId", required=True, maximum=200),
        "title": _string(value["properties"], "title", required=True, maximum=1024),
        "sheets": [],
    }
    sheets: list[dict[str, Any]] = []
    for entry in value.get("sheets", []):
        properties = entry.get("properties", {}) if isinstance(entry, dict) else {}
        if type(properties.get("sheetId")) is not int or properties["sheetId"] < 0:
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        item = {
            "sheet_id": properties["sheetId"],
            "title": _string(properties, "title", required=True, maximum=1024),
        }
        grid = properties.get("gridProperties", {})
        if not isinstance(grid, dict):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        for local, remote in (("row_count", "rowCount"), ("column_count", "columnCount")):
            if remote in grid:
                if type(grid[remote]) is not int or grid[remote] < 0:
                    raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
                item[local] = grid[remote]
        sheets.append(item)
    result["sheets"] = sheets
    return result


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if type(value) is bool:
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        return value
    if type(value) in {int, float}:
        try:
            return json.dumps(value, allow_nan=False)
        except (ValueError, OverflowError):
            pass
    raise ConnectorError("CONNECTOR_RESPONSE_INVALID")


def finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    """Normalize safe fields before any default or user-selected projection."""
    from conceptflowai.connectors.projection import binary_envelope, sanitize_response

    _validate(operation_id, args, policy)
    operation = operation_id.split(".", 1)[1]
    if operation in {"file_download", "file_export"}:
        return AdapterResult(binary_envelope(value, response_headers))
    if policy.provider == "google_drive":
        if operation == "files_list":
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("files"), list)
                or len(value["files"]) > args.get("page_size", 50)
                or type(value.get("incompleteSearch", False)) is not bool
            ):
                raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
            cursor = value.get("nextPageToken")
            if cursor is not None and (
                not isinstance(cursor, str)
                or not 0 < len(cursor) <= MAX_CURSOR_LENGTH
                or any(ord(char) < 32 for char in cursor)
            ):
                raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
            return AdapterResult(
                sanitize_response(
                    {
                        "items": [_file(item) for item in value["files"]],
                        "incomplete_search": value.get("incompleteSearch", False),
                    }
                ),
                next_cursor=cursor,
                has_more=cursor is not None,
            )
        return AdapterResult(sanitize_response(_file(value)))
    if operation in {"spreadsheet_get", "spreadsheet_create"}:
        return AdapterResult(sanitize_response(_sheet_metadata(value)))
    if not isinstance(value, dict):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    if operation == "values_get":
        rows = value.get("values", [])
        height, width = _range_size(args["range"])
        if (
            not isinstance(rows, list)
            or len(rows) > height
            or any(not isinstance(row, list) or len(row) > width for row in rows)
        ):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        result = {
            "range": _string(value, "range", required=True, maximum=1000),
            "rows": [[_cell(cell) for cell in row] for row in rows],
        }
        return AdapterResult(sanitize_response(result))
    updates = value.get("updates", value) if operation == "values_append" else value
    if not isinstance(updates, dict):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    result = {"spreadsheet_id": _string(value, "spreadsheetId", required=True, maximum=200)}
    for name, remote in (
        ("updated_range", "updatedRange"),
        ("updated_rows", "updatedRows"),
        ("updated_columns", "updatedColumns"),
        ("updated_cells", "updatedCells"),
    ):
        if remote in updates:
            selected = updates[remote]
            if (
                remote == "updatedRange" and (not isinstance(selected, str) or len(selected) > 1000)
            ) or (remote != "updatedRange" and (type(selected) is not int or selected < 0)):
                raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
            result[name] = selected
    return AdapterResult(sanitize_response(result))
