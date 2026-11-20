"""Microsoft Graph v1.0 file, SharePoint-list and Teams operation plans.

Official contracts checked 20 November 2026. Ordinary Teams sends require a
work/school delegated user; migration application permissions are not a substitute.
Selected site permissions do not grant tenant-wide search. Signed download URLs
are consumed only by the separately constrained transport and never returned.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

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
from conceptflowai.connectors.projection import binary_envelope, sanitize_response
from conceptflowai.sandbox import SandboxError
from conceptflowai.sandbox.contract import encode_json
from conceptflowai.workflows.documents import WorkflowDocumentError, _bounded, canonical_json

GRAPH = "https://graph.microsoft.com"
DOCS = "https://learn.microsoft.com/en-us/graph/api/"
_RESOURCE_ID = re.compile(r"[A-Za-z0-9!._~:@,+%-]{1,512}\Z")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}\Z")
_MEDIA = re.compile(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+\Z")
_ITEM_SELECT = (
    "id,name,size,eTag,webUrl,lastModifiedDateTime,file,folder,parentReference,description"
)
_SELECTED = {
    "Sites.Selected",
    "Files.SelectedOperations.Selected",
    "ListItems.SelectedOperations.Selected",
}
_READ_FILES = {
    "Files.Read",
    "Files.Read.All",
    "Files.ReadWrite",
    "Files.ReadWrite.All",
    "Sites.Read.All",
    "Sites.ReadWrite.All",
}
_WRITE_FILES = {"Files.ReadWrite", "Files.ReadWrite.All", "Sites.ReadWrite.All"}
_READ_SITES = {
    "Sites.Read.All",
    "Sites.ReadWrite.All",
    "Sites.Selected",
    "Lists.SelectedOperations.Selected",
    "ListItems.SelectedOperations.Selected",
}
_WRITE_SITES = {
    "Sites.ReadWrite.All",
    "Sites.Selected",
    "Lists.SelectedOperations.Selected",
    "ListItems.SelectedOperations.Selected",
}


def _text(maximum: int = 512, minimum: int = 1) -> dict[str, Any]:
    return {"type": "string", "minLength": minimum, "maxLength": maximum}


def _object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


_ITEM_OUTPUT = _object(
    {
        "id": _text(),
        "name": _text(1024, 0),
        "etag": _text(),
        "web_url": _text(2048),
        "modified_at": _text(100),
        "size_bytes": _text(30, 0),
        "is_folder": {"type": "boolean"},
        "mime_type": _text(200),
        "description": _text(10_000, 0),
    },
    ["id", "name"],
)
_METADATA_OUTPUT = _object(
    {
        "id": _text(),
        "name": _text(1024, 0),
        "web_url": _text(2048),
        "etag": _text(),
        "modified_at": _text(100),
    },
    ["id"],
)
_BINARY_OUTPUT = _object({"content_base64": _text(131_072, 0), "media_type": _text(200)})
_MESSAGE_OUTPUT = _object(
    {
        "id": _text(),
        "content": _text(65_536, 0),
        "content_type": _text(20),
        "created_at": _text(100),
        "modified_at": _text(100),
        "reply_to_id": _text(),
        "etag": _text(),
        "web_url": _text(2048),
    },
    ["id", "content", "content_type"],
)
_CHANNEL_OUTPUT = _object(
    {
        "id": _text(),
        "name": _text(1024, 0),
        "description": _text(10_000, 0),
        "web_url": _text(2048),
        "membership_type": _text(30),
    },
    ["id", "name"],
)


def _list_output(item: dict[str, Any]) -> dict[str, Any]:
    return _object({"items": {"type": "array", "maxItems": 1000, "items": item}})


def _page_inputs(
    properties: dict[str, Any], *, page_size: bool = True, maximum: int = 100
) -> dict[str, Any]:
    extra: dict[str, Any] = {"cursor": _text(MAX_CURSOR_LENGTH)}
    if page_size:
        extra["page_size"] = {"type": "integer", "minimum": 1, "maximum": maximum}
    return _object(properties | extra, list(properties))


def _descriptor(
    operation: str,
    label: str,
    effect: str,
    inputs: dict[str, Any],
    output: dict[str, Any],
    resources: tuple[str, ...],
    doc: str,
    *,
    scopes: set[str] | None = None,
    delegated_only: bool = False,
    paginated: bool = False,
) -> dict[str, Any]:
    provider = operation.split(".", 1)[0]
    alternatives = (
        scopes
        if scopes is not None
        else (_READ_FILES | _SELECTED if effect == "read" else _WRITE_FILES | _SELECTED)
    )
    return {
        "operation_id": operation,
        "provider": provider,
        "label": label,
        "effect": effect,
        "input_schema": inputs,
        "output_schema": output,
        "docs_url": DOCS + doc + "?view=graph-rest-1.0",
        "auth_modes": ["oauth2", "bearer"],
        "token_kinds": ["delegated"] if delegated_only else ["delegated", "application"],
        "oauth_scopes": sorted(alternatives),
        "resource_fields": list(resources),
        "pagination_notes": (
            "One explicit provider page; validated next cursor, no automatic traversal."
        )
        if paginated
        else "One bounded result.",
        "replay_notes": "Read may be repeated within explicit request limits."
        if effect == "read"
        else "No automatic mutation retry; post-dispatch uncertainty requires reconciliation.",
        "description": (
            "Global Microsoft Graph v1.0 only. Listed scopes are alternatives; exact configured "
            "resource IDs and field allowlists also apply. "
            "Selected scopes need separate resource grants. "
            + (
                "Work/school delegated user only; migration app permission is not "
                "ordinary send access. "
                if delegated_only
                else ""
            )
            + (
                "Binary response is capped at96KiB; signed download destinations stay "
                "inside the broker. "
                if "download" in operation
                else ""
            )
        ),
    }


OPERATION_DESCRIPTORS: list[dict[str, Any]] = []
for _provider in ("onedrive", "sharepoint"):
    OPERATION_DESCRIPTORS.extend(
        [
            _descriptor(
                _provider + ".items_list",
                "List an approved folder",
                "read",
                _page_inputs({"drive_id": _text(), "parent_id": _text()}),
                _list_output(_ITEM_OUTPUT),
                ("drive_id", "parent_id"),
                "driveitem-list-children",
                paginated=True,
            ),
            _descriptor(
                _provider + ".item_get",
                "Read file or folder metadata",
                "read",
                _object({"drive_id": _text(), "item_id": _text()}),
                _ITEM_OUTPUT,
                ("drive_id", "item_id"),
                "driveitem-get",
            ),
            _descriptor(
                _provider + ".items_search",
                "Search an approved drive",
                "read",
                _page_inputs({"drive_id": _text(), "query": _text(200)}),
                _list_output(_ITEM_OUTPUT),
                ("drive_id",),
                "driveitem-search",
                scopes=_READ_FILES,
                paginated=True,
            ),
            _descriptor(
                _provider + ".file_download",
                "Download a bounded file",
                "read",
                _object({"drive_id": _text(), "item_id": _text()}),
                _BINARY_OUTPUT,
                ("drive_id", "item_id"),
                "driveitem-get-content",
            ),
            _descriptor(
                _provider + ".folder_create",
                "Create a folder without replacement",
                "write",
                _object({"drive_id": _text(), "parent_id": _text(), "name": _text(255)}),
                _ITEM_OUTPUT,
                ("drive_id", "parent_id"),
                "driveitem-post-children",
            ),
            _descriptor(
                _provider + ".file_create",
                "Create a bounded file without replacement",
                "write",
                _object(
                    {
                        "drive_id": _text(),
                        "parent_id": _text(),
                        "name": _text(255),
                        "media_type": _text(200),
                        "content_base64": _text(131_072, 0),
                    }
                ),
                _ITEM_OUTPUT,
                ("drive_id", "parent_id"),
                "driveitem-put-content",
            ),
            _descriptor(
                _provider + ".file_update",
                "Replace approved file content",
                "write",
                _object(
                    {
                        "drive_id": _text(),
                        "item_id": _text(),
                        "media_type": _text(200),
                        "content_base64": _text(131_072, 0),
                    }
                ),
                _ITEM_OUTPUT,
                ("drive_id", "item_id"),
                "driveitem-put-content",
            ),
            _descriptor(
                _provider + ".item_update",
                "Rename an item with an exact ETag",
                "write",
                _object(
                    {"drive_id": _text(), "item_id": _text(), "name": _text(255), "etag": _text()}
                ),
                _ITEM_OUTPUT,
                ("drive_id", "item_id"),
                "driveitem-update",
            ),
        ]
    )
OPERATION_DESCRIPTORS.extend(
    [
        _descriptor(
            "sharepoint.site_get",
            "Read an approved site",
            "read",
            _object({"site_id": _text()}),
            _METADATA_OUTPUT,
            ("site_id",),
            "site-get",
            scopes=_READ_SITES,
        ),
        _descriptor(
            "sharepoint.sites_search",
            "Search tenant sites with a broad grant",
            "read",
            _page_inputs({"query": _text(200)}, page_size=False),
            _list_output(_METADATA_OUTPUT),
            (),
            "site-search",
            scopes={"Sites.Read.All", "Sites.ReadWrite.All"},
            paginated=True,
        ),
        _descriptor(
            "sharepoint.lists_list",
            "List libraries/lists in an approved site",
            "read",
            _page_inputs({"site_id": _text()}, page_size=False),
            _list_output(_METADATA_OUTPUT),
            ("site_id",),
            "list-list",
            scopes=_READ_SITES,
            paginated=True,
        ),
        _descriptor(
            "sharepoint.list_items",
            "List approved list items and fields",
            "read",
            _page_inputs({"site_id": _text(), "list_id": _text()}, page_size=False),
            _list_output(_METADATA_OUTPUT),
            ("site_id", "list_id"),
            "listitem-list",
            scopes=_READ_SITES,
            paginated=True,
        ),
        _descriptor(
            "sharepoint.list_item_get",
            "Read an approved list item and fields",
            "read",
            _object({"site_id": _text(), "list_id": _text(), "item_id": _text()}),
            _METADATA_OUTPUT,
            ("site_id", "list_id", "item_id"),
            "listitem-get",
            scopes=_READ_SITES,
        ),
        _descriptor(
            "sharepoint.list_item_create",
            "Create a list item with approved fields",
            "write",
            _object(
                {
                    "site_id": _text(),
                    "list_id": _text(),
                    "fields": {"type": "object", "properties": {}, "additionalProperties": True},
                    "fields_json": _text(65_536),
                },
                ["site_id", "list_id"],
            ),
            _METADATA_OUTPUT,
            ("site_id", "list_id"),
            "listitem-create",
            scopes=_WRITE_SITES,
        ),
        _descriptor(
            "sharepoint.list_item_update",
            "Update approved fields with an exact ETag",
            "write",
            _object(
                {
                    "site_id": _text(),
                    "list_id": _text(),
                    "item_id": _text(),
                    "etag": _text(),
                    "fields": {"type": "object", "properties": {}, "additionalProperties": True},
                    "fields_json": _text(65_536),
                },
                ["site_id", "list_id", "item_id", "etag"],
            ),
            _METADATA_OUTPUT,
            ("site_id", "list_id", "item_id"),
            "listitem-update",
            scopes=_WRITE_SITES,
        ),
        _descriptor(
            "teams.channels_list",
            "List channels in an approved team",
            "read",
            _page_inputs({"team_id": _text()}, page_size=False),
            _list_output(_CHANNEL_OUTPUT),
            ("team_id",),
            "channel-list",
            scopes={
                "Channel.ReadBasic.All",
                "ChannelSettings.Read.All",
                "ChannelSettings.Read.Group",
            },
            paginated=True,
        ),
        _descriptor(
            "teams.messages_list",
            "Read channel messages (not all replies)",
            "read",
            _page_inputs({"team_id": _text(), "channel_id": _text()}, maximum=50),
            _list_output(_MESSAGE_OUTPUT),
            ("team_id", "channel_id"),
            "channel-list-messages",
            scopes={
                "ChannelMessage.Read.All",
                "ChannelMessage.Read.Group",
                "ChannelMessage.ReadWrite",
            },
            paginated=True,
        ),
        _descriptor(
            "teams.message_get",
            "Read an approved channel message",
            "read",
            _object({"team_id": _text(), "channel_id": _text(), "message_id": _text()}),
            _MESSAGE_OUTPUT,
            ("team_id", "channel_id", "message_id"),
            "chatmessage-get",
            scopes={
                "ChannelMessage.Read.All",
                "ChannelMessage.Read.Group",
                "ChannelMessage.ReadWrite",
            },
        ),
        _descriptor(
            "teams.replies_list",
            "Read replies to an approved channel message",
            "read",
            _page_inputs(
                {"team_id": _text(), "channel_id": _text(), "message_id": _text()}, maximum=50
            ),
            _list_output(_MESSAGE_OUTPUT),
            ("team_id", "channel_id", "message_id"),
            "chatmessage-list-replies",
            scopes={
                "ChannelMessage.Read.All",
                "ChannelMessage.Read.Group",
                "ChannelMessage.ReadWrite",
            },
            paginated=True,
        ),
        _descriptor(
            "teams.message_send",
            "Send a plain-text channel message",
            "write",
            _object({"team_id": _text(), "channel_id": _text(), "text": _text(16_000)}),
            _MESSAGE_OUTPUT,
            ("team_id", "channel_id"),
            "channel-post-messages",
            scopes={"ChannelMessage.Send"},
            delegated_only=True,
        ),
        _descriptor(
            "teams.message_reply",
            "Reply with plain text",
            "write",
            _object(
                {
                    "team_id": _text(),
                    "channel_id": _text(),
                    "message_id": _text(),
                    "text": _text(16_000),
                }
            ),
            _MESSAGE_OUTPUT,
            ("team_id", "channel_id", "message_id"),
            "channel-post-messagereply",
            scopes={"ChannelMessage.Send"},
            delegated_only=True,
        ),
        _descriptor(
            "teams.message_update",
            "Update channel message text as a user",
            "write",
            _object(
                {
                    "team_id": _text(),
                    "channel_id": _text(),
                    "message_id": _text(),
                    "text": _text(16_000),
                }
            ),
            _object({"id": _text(), "updated": {"type": "boolean"}}),
            ("team_id", "channel_id", "message_id"),
            "chatmessage-update",
            scopes={"ChannelMessage.ReadWrite"},
            delegated_only=True,
        ),
    ]
)
_DESCRIPTORS = {item["operation_id"]: item for item in OPERATION_DESCRIPTORS}
_PAGINATED = {
    item["operation_id"]
    for item in OPERATION_DESCRIPTORS
    if item["pagination_notes"].startswith("One explicit")
}


def _invalid() -> ConnectorError:
    return ConnectorError("CONNECTOR_ARGUMENTS_INVALID")


def _json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError
        result[name] = value
    return result


def _fields(args: dict[str, Any], policy: ConnectorPolicy) -> dict[str, Any]:
    if ("fields" in args) == ("fields_json" in args):
        raise _invalid()
    try:
        value = (
            json.loads(args["fields_json"], object_pairs_hook=_json_pairs)
            if "fields_json" in args
            else args["fields"]
        )
        _bounded(value)
        encode_json(value, 65_536, "CONNECTOR_ARGUMENTS_INVALID")
        if (
            not isinstance(value, dict)
            or not 0 < len(value) <= 50
            or any(_FIELD.fullmatch(name) is None for name in value)
        ):
            raise ValueError
    except (ValueError, TypeError, SandboxError, WorkflowDocumentError, RecursionError):
        raise _invalid() from None
    if any(not policy.permits_field("fields", name) for name in value):
        raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
    return value


def _validate(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> None:
    descriptor = _DESCRIPTORS.get(operation_id)
    if descriptor is None or policy.provider != descriptor["provider"]:
        raise ConnectorError("CONNECTOR_OPERATION_UNSUPPORTED")
    policy.require_operation(operation_id)
    if policy.base_url.rstrip("/") != GRAPH or policy.auth_mode not in {"oauth2", "bearer"}:
        raise ConnectorError("CONNECTOR_POLICY_INVALID")
    if policy.token_kind not in descriptor["token_kinds"]:
        raise ConnectorError("CONNECTOR_AUTH_MODE_UNSUPPORTED")
    allowed = set(descriptor["oauth_scopes"])
    if policy.token_kind == "application":
        allowed -= {"Files.Read", "Files.ReadWrite", "ChannelMessage.ReadWrite"}
    if not set(policy.scopes).intersection(allowed):
        raise ConnectorError("CONNECTOR_SCOPE_REQUIRED")
    try:
        _bounded(args)
        if len(canonical_json(args)) > MAX_JSON_BYTES or not Draft202012Validator(
            descriptor["input_schema"]
        ).is_valid(args):
            raise ValueError
    except (ValueError, TypeError, WorkflowDocumentError, RecursionError):
        raise _invalid() from None
    for name in descriptor["resource_fields"]:
        value = args[name]
        if (
            not isinstance(value, str)
            or _RESOURCE_ID.fullmatch(value) is None
            or value in {".", ".."}
        ):
            raise _invalid()
        policy.require_resource(name, value)
    if "name" in args and (
        args["name"] in {".", ".."}
        or args["name"].endswith((" ", "."))
        or any(char in args["name"] for char in '\\/:*?"<>|')
        or any(ord(char) < 32 for char in args["name"])
    ):
        raise _invalid()
    if "etag" in args and re.fullmatch(r'"[^"\x00-\x1f\x7f]{1,500}"', args["etag"]) is None:
        raise _invalid()
    if "fields" in args or "fields_json" in args:
        _fields(args, policy)


def _content(args: dict[str, Any]) -> bytes:
    try:
        value = base64.b64decode(args["content_base64"], validate=True)
        if len(value) > MAX_BINARY_BYTES or _MEDIA.fullmatch(args["media_type"]) is None:
            raise ValueError
        return value
    except (ValueError, TypeError, binascii.Error):
        raise _invalid() from None


def _cursor(request: RequestPlan, cursor: str, policy: ConnectorPolicy) -> RequestPlan:
    try:
        if (
            not isinstance(cursor, str)
            or not 0 < len(cursor) <= MAX_CURSOR_LENGTH
            or any(ord(char) < 33 for char in cursor)
        ):
            raise ValueError
        parsed = urlsplit(cursor)
        if parsed.scheme:
            if parsed.scheme != "https" or parsed.netloc != urlsplit(policy.base_url).netloc:
                raise ValueError
        elif parsed.netloc or not cursor.startswith("/"):
            raise ValueError
        if parsed.path != request.path or parsed.fragment:
            raise ValueError
        pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=20)
        if len(pairs) != len({name for name, _ in pairs}):
            raise ValueError
        fixed = dict(request.query)
        if any(name not in fixed and name.lower() != "$skiptoken" for name, _ in pairs):
            raise ValueError
        if any(name in fixed and fixed[name] != value for name, value in pairs):
            raise ValueError
        if not any(name.lower() == "$skiptoken" and value for name, value in pairs):
            raise ValueError
        # The cursor may omit fixed $select/$top fields. Restore the exact
        # original restrictions rather than allow provider/client query changes.
        query = dict(pairs)
        query.update(fixed)
        return replace(request, query=tuple(query.items()))
    except (ValueError, TypeError, UnicodeError):
        raise ConnectorError("CONNECTOR_CURSOR_INVALID") from None


def _read_page(request: RequestPlan, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    return _cursor(request, args["cursor"], policy) if "cursor" in args else request


def _selected_fields(policy: ConnectorPolicy) -> str | None:
    names = policy.allowed_fields.get("fields", ())
    if any(_FIELD.fullmatch(name) is None for name in names):
        raise ConnectorError("CONNECTOR_POLICY_INVALID")
    return "fields($select=" + ",".join(names) + ")" if names else None


def plan(operation_id: str, args: dict[str, Any], policy: ConnectorPolicy) -> RequestPlan:
    _validate(operation_id, args, policy)
    operation = operation_id.split(".", 1)[1]
    drive = quote(args.get("drive_id", ""), safe="")
    item = quote(args.get("item_id", ""), safe="")
    parent = quote(args.get("parent_id", ""), safe="")
    if "drive_id" in args:
        root = f"/v1.0/drives/{drive}"
        if operation == "items_list":
            return _read_page(
                RequestPlan(
                    "GET",
                    f"{root}/items/{parent}/children",
                    (("$select", _ITEM_SELECT), ("$top", str(args.get("page_size", 50)))),
                ),
                args,
                policy,
            )
        if operation == "items_search":
            query = args["query"].replace("'", "''")
            path = root + "/root/search(q='" + quote(query, safe="") + "')"
            return _read_page(
                RequestPlan(
                    "GET",
                    path,
                    (("$select", _ITEM_SELECT), ("$top", str(args.get("page_size", 50)))),
                ),
                args,
                policy,
            )
        if operation == "item_get":
            return RequestPlan("GET", f"{root}/items/{item}", (("$select", _ITEM_SELECT),))
        if operation == "file_download":
            return RequestPlan(
                "GET",
                f"{root}/items/{item}/content",
                response_kind="binary",
                allow_download_redirect=True,
            )
        if operation == "folder_create":
            return RequestPlan(
                "POST",
                f"{root}/items/{parent}/children",
                json_body={
                    "name": args["name"],
                    "folder": {},
                    "@microsoft.graph.conflictBehavior": "fail",
                },
            )
        if operation == "file_create":
            path = f"{root}/items/{parent}:/" + quote(args["name"], safe="") + ":/content"
            return RequestPlan(
                "PUT",
                path,
                (("@microsoft.graph.conflictBehavior", "fail"),),
                body_bytes=_content(args),
                headers=(("Content-Type", args["media_type"]),),
            )
        if operation == "file_update":
            return RequestPlan(
                "PUT",
                f"{root}/items/{item}/content",
                body_bytes=_content(args),
                headers=(("Content-Type", args["media_type"]),),
            )
        if operation == "item_update":
            if not policy.permits_field("file_metadata", "name"):
                raise ConnectorError("CONNECTOR_FIELD_FORBIDDEN")
            return RequestPlan(
                "PATCH",
                f"{root}/items/{item}",
                json_body={"name": args["name"]},
                headers=(("If-Match", args["etag"]),),
            )
    if policy.provider == "sharepoint":
        site = quote(args.get("site_id", ""), safe="")
        list_id = quote(args.get("list_id", ""), safe="")
        root = f"/v1.0/sites/{site}"
        if operation == "site_get":
            return RequestPlan(
                "GET", root, (("$select", "id,displayName,webUrl,lastModifiedDateTime"),)
            )
        if operation == "sites_search":
            return _read_page(
                RequestPlan(
                    "GET",
                    "/v1.0/sites",
                    (
                        ("search", args["query"]),
                        ("$select", "id,displayName,webUrl,lastModifiedDateTime"),
                    ),
                ),
                args,
                policy,
            )
        if operation == "lists_list":
            return _read_page(
                RequestPlan(
                    "GET",
                    root + "/lists",
                    (("$select", "id,displayName,webUrl,lastModifiedDateTime"),),
                ),
                args,
                policy,
            )
        path = f"{root}/lists/{list_id}/items"
        if operation in {"list_items", "list_item_get"}:
            query = [("$select", "id,eTag,webUrl,lastModifiedDateTime")]
            selected = _selected_fields(policy)
            if selected:
                query.append(("$expand", selected))
            if operation == "list_item_get":
                return RequestPlan("GET", path + "/" + item, tuple(query))
            return _read_page(RequestPlan("GET", path, tuple(query)), args, policy)
        if operation == "list_item_create":
            return RequestPlan("POST", path, json_body={"fields": _fields(args, policy)})
        if operation == "list_item_update":
            return RequestPlan(
                "PATCH",
                path + "/" + item + "/fields",
                json_body=_fields(args, policy),
                headers=(("If-Match", args["etag"]),),
            )
    team = quote(args.get("team_id", ""), safe="")
    channel = quote(args.get("channel_id", ""), safe="")
    message = quote(args.get("message_id", ""), safe="")
    if operation == "channels_list":
        return _read_page(
            RequestPlan(
                "GET",
                f"/v1.0/teams/{team}/channels",
                (("$select", "id,displayName,description,webUrl,membershipType"),),
            ),
            args,
            policy,
        )
    path = f"/v1.0/teams/{team}/channels/{channel}/messages"
    if operation == "messages_list":
        return _read_page(
            RequestPlan("GET", path, (("$top", str(args.get("page_size", 20))),)), args, policy
        )
    if operation == "message_get":
        return RequestPlan("GET", path + "/" + message)
    if operation == "replies_list":
        return _read_page(
            RequestPlan(
                "GET",
                path + "/" + message + "/replies",
                (("$top", str(args.get("page_size", 20))),),
            ),
            args,
            policy,
        )
    body = {"body": {"contentType": "text", "content": args["text"]}}
    if operation == "message_send":
        return RequestPlan("POST", path, json_body=body)
    if operation == "message_reply":
        return RequestPlan("POST", path + "/" + message + "/replies", json_body=body)
    if operation == "message_update":
        return RequestPlan("PATCH", path + "/" + message, json_body=body)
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


def _metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    result: dict[str, Any] = {"id": _string(value, "id", required=True, maximum=512)}
    if "displayName" in value or "name" in value:
        result["name"] = _string(
            value, "displayName" if "displayName" in value else "name", maximum=1024
        )
    for local, remote in (
        ("etag", "eTag"),
        ("web_url", "webUrl"),
        ("modified_at", "lastModifiedDateTime"),
    ):
        selected = _string(value, remote, maximum=2048 if local == "web_url" else 512)
        if selected is not None:
            result[local] = selected
    return result


def _item(value: Any) -> dict[str, Any]:
    result = _metadata(value)
    if "name" not in result:
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    for name in ("size",):
        if name in value:
            if type(value[name]) is not int or value[name] < 0:
                raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
            result["size_bytes"] = str(value[name])
    result["is_folder"] = isinstance(value.get("folder"), dict)
    if "file" in value:
        if not isinstance(value["file"], dict):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        media_type = _string(value["file"], "mimeType", maximum=200)
        if media_type is not None:
            result["mime_type"] = media_type
    if "description" in value:
        result["description"] = _string(value, "description")
    return result


def _list_item(value: Any, policy: ConnectorPolicy) -> dict[str, Any]:
    result = _metadata(value)
    fields = value.get("fields")
    if fields is not None:
        if not isinstance(fields, dict):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        result["fields"] = {
            name: selected
            for name, selected in fields.items()
            if policy.permits_field("fields", name)
        }
    return result


def _message(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("body"), dict):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    result: dict[str, Any] = {
        "id": _string(value, "id", required=True, maximum=512),
        "content": _string(value["body"], "content", maximum=65_536),
        "content_type": _string(value["body"], "contentType", required=True, maximum=20),
    }
    if not isinstance(result["content"], str):
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    for local, remote in (
        ("created_at", "createdDateTime"),
        ("modified_at", "lastModifiedDateTime"),
        ("reply_to_id", "replyToId"),
        ("etag", "etag"),
        ("web_url", "webUrl"),
    ):
        selected = _string(value, remote, maximum=2048)
        if selected is not None:
            result[local] = selected
    return result


def _channel(value: Any) -> dict[str, Any]:
    result = _metadata(value)
    if "name" not in result:
        raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
    for local, remote in (("description", "description"), ("membership_type", "membershipType")):
        selected = _string(value, remote)
        if selected is not None:
            result[local] = selected
    return result


def finish(
    operation_id: str,
    args: dict[str, Any],
    policy: ConnectorPolicy,
    value: Any,
    response_headers: Mapping[str, str],
) -> AdapterResult:
    _validate(operation_id, args, policy)
    operation = operation_id.split(".", 1)[1]
    if operation == "file_download":
        return AdapterResult(binary_envelope(value, response_headers))
    if operation == "message_update":
        if value not in (None, {}):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        return AdapterResult({"id": args["message_id"], "updated": True})
    if operation == "list_item_update":
        if not isinstance(value, dict):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        return AdapterResult(
            sanitize_response(
                {
                    "id": args["item_id"],
                    "fields": {
                        name: selected
                        for name, selected in value.items()
                        if policy.permits_field("fields", name)
                    },
                }
            )
        )
    if operation_id in _PAGINATED:
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("value"), list)
            or len(value["value"]) > args.get("page_size", 1000)
        ):
            raise ConnectorError("CONNECTOR_RESPONSE_INVALID")
        cursor = value.get("@odata.nextLink")
        if cursor is not None:
            _cursor(
                plan(
                    operation_id,
                    {key: selected for key, selected in args.items() if key != "cursor"},
                    policy,
                ),
                cursor,
                policy,
            )
        convert = (
            _item
            if operation in {"items_list", "items_search"}
            else _message
            if operation in {"messages_list", "replies_list"}
            else _channel
            if operation == "channels_list"
            else _metadata
        )
        items = [
            _list_item(item, policy) if operation == "list_items" else convert(item)
            for item in value["value"]
        ]
        return AdapterResult(
            sanitize_response({"items": items}), next_cursor=cursor, has_more=cursor is not None
        )
    if operation in {"message_get", "message_send", "message_reply"}:
        result = _message(value)
    elif operation in {"list_item_get", "list_item_create"}:
        result = _list_item(value, policy)
    elif "drive_id" in args:
        result = _item(value)
    else:
        result = _metadata(value)
    return AdapterResult(sanitize_response(result))
