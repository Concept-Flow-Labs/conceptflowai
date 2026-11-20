"""Graph request/response contracts without credentials, provider accounts or IO."""

import base64
from typing import Any
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from conceptflowai.connectors.adapters import microsoft
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.projection import project_result
from conceptflowai.workflows.schema_compatibility import is_schema_assignable
from conceptflowai.workflows.validation import _input_schema_issues

DESCRIPTORS = {item["operation_id"]: item for item in microsoft.OPERATION_DESCRIPTORS}
RESOURCES = {
    "drive_id": ("drive42",),
    "item_id": ("item42",),
    "parent_id": ("parent42",),
    "site_id": ("tenant.sharepoint.com,site,web",),
    "list_id": ("list42",),
    "team_id": ("team42",),
    "channel_id": ("19:channel@thread.tacv2",),
    "message_id": ("message42",),
}
SCOPES = (
    "Files.ReadWrite",
    "Files.ReadWrite.All",
    "Sites.ReadWrite.All",
    "Channel.ReadBasic.All",
    "ChannelMessage.Read.All",
    "ChannelMessage.Send",
    "ChannelMessage.ReadWrite",
)
DATA = base64.b64encode(b"col,value\na,1\n").decode()
SITE = "tenant.sharepoint.com,site,web"
CHANNEL = "19:channel@thread.tacv2"
CHANNEL_PATH = "19%3Achannel%40thread.tacv2"


def policy(operation: str, **changes: Any) -> ConnectorPolicy:
    provider = operation.split(".", 1)[0]
    return ConnectorPolicy(
        id="synthetic_microsoft",
        label="Synthetic Microsoft account",
        provider=provider,
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        base_url=microsoft.GRAPH,
        allowed_operations=tuple(name for name in DESCRIPTORS if name.startswith(provider + ".")),
        allowed_resource_ids=RESOURCES,
        allowed_fields={"file_metadata": ("name",), "fields": ("Title", "Count")},
        scopes=SCOPES,
        **changes,
    )


FILE_CASES: list[tuple[str, dict[str, Any], str, str]] = [
    (
        "items_list",
        {"drive_id": "drive42", "parent_id": "parent42"},
        "GET",
        "/v1.0/drives/drive42/items/parent42/children",
    ),
    (
        "item_get",
        {"drive_id": "drive42", "item_id": "item42"},
        "GET",
        "/v1.0/drives/drive42/items/item42",
    ),
    (
        "items_search",
        {"drive_id": "drive42", "query": "budget"},
        "GET",
        "/v1.0/drives/drive42/root/search(q='budget')",
    ),
    (
        "file_download",
        {"drive_id": "drive42", "item_id": "item42"},
        "GET",
        "/v1.0/drives/drive42/items/item42/content",
    ),
    (
        "folder_create",
        {"drive_id": "drive42", "parent_id": "parent42", "name": "Results"},
        "POST",
        "/v1.0/drives/drive42/items/parent42/children",
    ),
    (
        "file_create",
        {
            "drive_id": "drive42",
            "parent_id": "parent42",
            "name": "data.csv",
            "media_type": "text/csv",
            "content_base64": DATA,
        },
        "PUT",
        "/v1.0/drives/drive42/items/parent42:/data.csv:/content",
    ),
    (
        "file_update",
        {
            "drive_id": "drive42",
            "item_id": "item42",
            "media_type": "text/csv",
            "content_base64": DATA,
        },
        "PUT",
        "/v1.0/drives/drive42/items/item42/content",
    ),
    (
        "item_update",
        {"drive_id": "drive42", "item_id": "item42", "name": "Renamed.csv", "etag": '"v1"'},
        "PATCH",
        "/v1.0/drives/drive42/items/item42",
    ),
]
CASES: list[tuple[str, dict[str, Any], str, str]] = [
    (provider + "." + operation, args, method, path)
    for provider in ("onedrive", "sharepoint")
    for operation, args, method, path in FILE_CASES
] + [
    (
        "sharepoint.site_get",
        {"site_id": SITE},
        "GET",
        "/v1.0/sites/tenant.sharepoint.com%2Csite%2Cweb",
    ),
    ("sharepoint.sites_search", {"query": "projects"}, "GET", "/v1.0/sites"),
    (
        "sharepoint.lists_list",
        {"site_id": SITE},
        "GET",
        "/v1.0/sites/tenant.sharepoint.com%2Csite%2Cweb/lists",
    ),
    (
        "sharepoint.list_items",
        {"site_id": SITE, "list_id": "list42"},
        "GET",
        "/v1.0/sites/tenant.sharepoint.com%2Csite%2Cweb/lists/list42/items",
    ),
    (
        "sharepoint.list_item_get",
        {"site_id": SITE, "list_id": "list42", "item_id": "item42"},
        "GET",
        "/v1.0/sites/tenant.sharepoint.com%2Csite%2Cweb/lists/list42/items/item42",
    ),
    (
        "sharepoint.list_item_create",
        {"site_id": SITE, "list_id": "list42", "fields": {"Title": "Reviewed"}},
        "POST",
        "/v1.0/sites/tenant.sharepoint.com%2Csite%2Cweb/lists/list42/items",
    ),
    (
        "sharepoint.list_item_update",
        {
            "site_id": SITE,
            "list_id": "list42",
            "item_id": "item42",
            "etag": '"v1"',
            "fields_json": '{"Count":0}',
        },
        "PATCH",
        "/v1.0/sites/tenant.sharepoint.com%2Csite%2Cweb/lists/list42/items/item42/fields",
    ),
    ("teams.channels_list", {"team_id": "team42"}, "GET", "/v1.0/teams/team42/channels"),
    (
        "teams.messages_list",
        {"team_id": "team42", "channel_id": CHANNEL},
        "GET",
        "/v1.0/teams/team42/channels/" + CHANNEL_PATH + "/messages",
    ),
    (
        "teams.message_get",
        {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42"},
        "GET",
        "/v1.0/teams/team42/channels/" + CHANNEL_PATH + "/messages/message42",
    ),
    (
        "teams.replies_list",
        {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42"},
        "GET",
        "/v1.0/teams/team42/channels/" + CHANNEL_PATH + "/messages/message42/replies",
    ),
    (
        "teams.message_send",
        {"team_id": "team42", "channel_id": CHANNEL, "text": "Reviewed"},
        "POST",
        "/v1.0/teams/team42/channels/" + CHANNEL_PATH + "/messages",
    ),
    (
        "teams.message_reply",
        {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42", "text": "Reviewed"},
        "POST",
        "/v1.0/teams/team42/channels/" + CHANNEL_PATH + "/messages/message42/replies",
    ),
    (
        "teams.message_update",
        {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42", "text": "Reviewed"},
        "PATCH",
        "/v1.0/teams/team42/channels/" + CHANNEL_PATH + "/messages/message42",
    ),
]


@pytest.mark.parametrize("operation,args,method,path", CASES)
def test_all_graph_operations_build_exact_v1_method_path_and_no_credentials(
    operation: str, args: dict[str, Any], method: str, path: str
) -> None:
    request = microsoft.plan(operation, args, policy(operation))
    assert request.method == method and request.path == path
    assert all(name.lower() != "authorization" for name, _ in request.headers)
    assert request.allow_download_redirect == operation.endswith(".file_download")


@pytest.mark.parametrize(
    "descriptor", microsoft.OPERATION_DESCRIPTORS, ids=lambda x: x["operation_id"]
)
def test_microsoft_catalog_inputs_and_closed_outputs_are_supported(
    descriptor: dict[str, Any],
) -> None:
    Draft202012Validator.check_schema(descriptor["input_schema"])
    assert not _input_schema_issues(descriptor["output_schema"])
    assert is_schema_assignable(descriptor["input_schema"], descriptor["input_schema"])
    assert descriptor["docs_url"].startswith("https://learn.microsoft.com/")


@pytest.mark.parametrize(
    "operation", ["teams.message_send", "teams.message_reply", "teams.message_update"]
)
def test_teams_normal_writes_reject_application_and_migration_tokens(operation: str) -> None:
    args = next(item[1] for item in CASES if item[0] == operation)
    configuration = policy(operation).model_copy(
        update={
            "token_kind": "application",
            "scopes": ("Teamwork.Migrate.All", "ChannelMessage.Send", "ChannelMessage.ReadWrite"),
        }
    )
    with pytest.raises(ConnectorError) as error:
        microsoft.plan(operation, args, configuration)
    assert error.value.code == "CONNECTOR_AUTH_MODE_UNSUPPORTED"


@pytest.mark.parametrize(
    "operation,args",
    [
        ("onedrive.items_search", {"drive_id": "drive42", "query": "budget"}),
        ("sharepoint.sites_search", {"query": "projects"}),
    ],
)
def test_selected_site_grants_do_not_claim_tenant_or_drive_search(
    operation: str, args: dict[str, Any]
) -> None:
    configuration = policy(operation).model_copy(
        update={"token_kind": "application", "scopes": ("Sites.Selected",)}
    )
    with pytest.raises(ConnectorError) as error:
        microsoft.plan(operation, args, configuration)
    assert error.value.code == "CONNECTOR_SCOPE_REQUIRED"


def test_narrow_selected_resource_can_read_configured_file_without_search() -> None:
    operation = "sharepoint.item_get"
    configuration = policy(operation).model_copy(
        update={"token_kind": "application", "scopes": ("Files.SelectedOperations.Selected",)}
    )
    assert (
        microsoft.plan(
            operation, {"drive_id": "drive42", "item_id": "item42"}, configuration
        ).method
        == "GET"
    )


def test_ids_and_search_literals_are_encoded_not_interpolated_as_url_authority() -> None:
    operation = "onedrive.items_search"
    request = microsoft.plan(
        operation, {"drive_id": "drive42", "query": "O'Reilly/Docs?x=1"}, policy(operation)
    )
    assert request.path == "/v1.0/drives/drive42/root/search(q='O%27%27Reilly%2FDocs%3Fx%3D1')"
    configuration = policy("teams.message_get")
    message = microsoft.plan(
        "teams.message_get",
        {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42"},
        configuration,
    )
    assert CHANNEL_PATH in message.path


def test_approved_file_read_cannot_escape_to_another_resource() -> None:
    operation = "onedrive.item_get"
    for item in ("other", "../private", "https://private.invalid/file", "item42/child"):
        with pytest.raises(ConnectorError):
            microsoft.plan(operation, {"drive_id": "drive42", "item_id": item}, policy(operation))


def test_folder_and_file_creation_fail_on_conflict_and_do_not_silently_rename() -> None:
    folder_args = next(item[1] for item in CASES if item[0] == "onedrive.folder_create")
    folder = microsoft.plan("onedrive.folder_create", folder_args, policy("onedrive.folder_create"))
    assert folder.json_body["@microsoft.graph.conflictBehavior"] == "fail"
    file_args = next(item[1] for item in CASES if item[0] == "onedrive.file_create")
    file = microsoft.plan("onedrive.file_create", file_args, policy("onedrive.file_create"))
    assert dict(file.query)["@microsoft.graph.conflictBehavior"] == "fail"
    assert file.body_bytes == b"col,value\na,1\n"


@pytest.mark.parametrize("name", ["../file", "a/b", "trailing.", "bad:name", "line\nfeed"])
def test_graph_file_names_cannot_inject_paths_or_invalid_control_characters(name: str) -> None:
    with pytest.raises(ConnectorError):
        microsoft.plan(
            "onedrive.folder_create",
            {"drive_id": "drive42", "parent_id": "parent42", "name": name},
            policy("onedrive.folder_create"),
        )


def test_item_metadata_change_requires_both_exact_etag_and_allowed_field() -> None:
    operation = "onedrive.item_update"
    args = {"drive_id": "drive42", "item_id": "item42", "name": "new.csv", "etag": '"version,1"'}
    assert dict(microsoft.plan(operation, args, policy(operation)).headers) == {
        "If-Match": '"version,1"'
    }
    with pytest.raises(ConnectorError) as error:
        microsoft.plan(operation, args, policy(operation).model_copy(update={"allowed_fields": {}}))
    assert error.value.code == "CONNECTOR_FIELD_FORBIDDEN"
    for etag in ("*", "unquoted", 'W/"v1"', '"x\r\nAuthorization: private"'):
        with pytest.raises(ConnectorError):
            microsoft.plan(operation, args | {"etag": etag}, policy(operation))


def test_graph_next_cursor_preserves_fixed_origin_path_and_query_scope() -> None:
    operation = "onedrive.items_list"
    args = {"drive_id": "drive42", "parent_id": "parent42"}
    cursor = "https://graph.microsoft.com/v1.0/drives/drive42/items/parent42/children?$skiptoken=opaque%2Bvalue"
    request = microsoft.plan(operation, args | {"cursor": cursor}, policy(operation))
    assert dict(request.query)["$skiptoken"] == "opaque+value"
    assert dict(request.query)["$top"] == "50" and "$select" in dict(request.query)
    result = microsoft.finish(
        operation, args, policy(operation), {"value": [], "@odata.nextLink": cursor}, {}
    )
    assert result.value == {"items": []} and result.has_more and result.next_cursor == cursor


@pytest.mark.parametrize(
    "cursor",
    [
        "https://private.invalid/v1.0/drives/drive42/items/parent42/children?$skiptoken=x",
        "https://graph.microsoft.com.evil.invalid/v1.0/drives/drive42/items/parent42/children?$skiptoken=x",
        "https://graph.microsoft.com/v1.0/drives/other/items/parent42/children?$skiptoken=x",
        "https://graph.microsoft.com/beta/drives/drive42/items/parent42/children?$skiptoken=x",
        "/v1.0/drives/drive42/items/parent42/children?$skiptoken=x&$expand=permissions",
        "/v1.0/drives/drive42/items/parent42/children?$skiptoken=x&$top=1000",
        "/v1.0/drives/drive42/items/parent42/children?$skiptoken=x&$skiptoken=y",
        "/v1.0/drives/drive42/items/parent42/children?$skiptoken=x#private",
        "//graph.microsoft.com/v1.0/drives/drive42/items/parent42/children?$skiptoken=x",
        "/v1.0/drives/drive42/items/parent42/children?token=private-marker",
    ],
)
def test_cursor_cannot_change_origin_resource_version_parameters_or_repeat_keys(
    cursor: str,
) -> None:
    operation = "onedrive.items_list"
    with pytest.raises(ConnectorError) as error:
        microsoft.plan(
            operation,
            {"drive_id": "drive42", "parent_id": "parent42", "cursor": cursor},
            policy(operation),
        )
    assert error.value.code == "CONNECTOR_CURSOR_INVALID" and "private-marker" not in str(
        error.value
    )


def test_bad_provider_pagination_is_rejected_before_projection() -> None:
    operation = "teams.messages_list"
    with pytest.raises(ConnectorError):
        microsoft.finish(
            operation,
            {"team_id": "team42", "channel_id": CHANNEL},
            policy(operation),
            {"value": [], "@odata.nextLink": "https://private.invalid?token=private-marker"},
            {},
        )


def test_signed_download_urls_and_credentials_never_survive_custom_projection() -> None:
    operation = "onedrive.item_get"
    result = microsoft.finish(
        operation,
        {"drive_id": "drive42", "item_id": "item42"},
        policy(operation),
        {
            "id": "item42",
            "name": "file.csv",
            "size": 12,
            "@microsoft.graph.downloadUrl": "https://tenant.sharepoint.com/signed/private-marker",
            "access_token": "private-marker",
            "file": {"mimeType": "text/csv"},
        },
        {},
    )
    assert "private-marker" not in str(result.value) and "downloadUrl" not in str(result.value)
    assert project_result(result.value, DESCRIPTORS[operation]["output_schema"]) == result.value
    with pytest.raises(ConnectorError):
        project_result(
            result.value, {"type": "string"}, result_pointer="/@microsoft.graph.downloadUrl"
        )


def test_binary_download_exposes_only_bounded_content_and_media_type() -> None:
    operation = "onedrive.file_download"
    args = {"drive_id": "drive42", "item_id": "item42"}
    request = microsoft.plan(operation, args, policy(operation))
    assert request.response_kind == "binary" and request.allow_download_redirect
    assert microsoft.finish(
        operation, args, policy(operation), b"abc", {"content-type": "text/csv"}
    ).value == {"content_base64": "YWJj", "media_type": "text/csv"}
    with pytest.raises(ConnectorError):
        microsoft.finish(operation, args, policy(operation), b"x" * 98_305, {})


def test_sharepoint_fields_are_explicit_native_or_encoded_values_and_use_if_match() -> None:
    operation = "sharepoint.list_item_update"
    args = {"site_id": SITE, "list_id": "list42", "item_id": "item42", "etag": '"v2"'}
    native = microsoft.plan(
        operation, args | {"fields": {"Title": "Reviewed", "Count": 0}}, policy(operation)
    )
    encoded = microsoft.plan(
        operation, args | {"fields_json": '{"Title":"Reviewed","Count":0}'}, policy(operation)
    )
    assert native == encoded
    assert native.json_body == {"Title": "Reviewed", "Count": 0}
    assert dict(native.headers) == {"If-Match": '"v2"'}
    for payload in (
        args,
        args | {"fields": {}, "fields_json": "{}"},
        args | {"fields_json": '{"Title":"A","Title":"B"}'},
        args | {"fields_json": '{"Count":NaN}'},
    ):
        with pytest.raises(ConnectorError):
            microsoft.plan(operation, payload, policy(operation))
    with pytest.raises(ConnectorError) as error:
        microsoft.plan(
            operation, args | {"fields": {"Unapproved": "private-marker"}}, policy(operation)
        )
    assert error.value.code == "CONNECTOR_FIELD_FORBIDDEN"


def test_sharepoint_read_selects_and_retains_only_approved_fields() -> None:
    operation = "sharepoint.list_item_get"
    args = {"site_id": SITE, "list_id": "list42", "item_id": "item42"}
    request = microsoft.plan(operation, args, policy(operation))
    assert dict(request.query)["$expand"] == "fields($select=Title,Count)"
    result = microsoft.finish(
        operation,
        args,
        policy(operation),
        {
            "id": "item42",
            "eTag": '"v1"',
            "fields": {"Title": "Reviewed", "Count": 0, "Private": "private-marker"},
        },
        {},
    )
    assert result.value["fields"] == {"Title": "Reviewed", "Count": 0}
    default = project_result(result.value, DESCRIPTORS[operation]["output_schema"])
    assert default == {"id": "item42", "etag": '"v1"'}
    custom = {
        "type": "object",
        "properties": {
            "fields": {
                "type": "object",
                "properties": {"Title": {"type": "string"}},
                "required": ["Title"],
                "additionalProperties": False,
            }
        },
        "required": ["fields"],
        "additionalProperties": False,
    }
    assert project_result(result.value, custom) == {"fields": {"Title": "Reviewed"}}


def test_teams_write_is_plain_text_and_update_acknowledges_empty_204_body() -> None:
    args = {"team_id": "team42", "channel_id": CHANNEL, "text": "<b>literal</b>"}
    send = microsoft.plan("teams.message_send", args, policy("teams.message_send"))
    assert send.json_body == {"body": {"contentType": "text", "content": "<b>literal</b>"}}
    update_args = args | {"message_id": "message42"}
    result = microsoft.finish(
        "teams.message_update", update_args, policy("teams.message_update"), None, {}
    )
    assert result.value == {"id": "message42", "updated": True}


def test_teams_read_preserves_empty_text_but_drops_unimplemented_attachments() -> None:
    operation = "teams.message_get"
    args = {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42"}
    result = microsoft.finish(
        operation,
        args,
        policy(operation),
        {
            "id": "message42",
            "body": {"content": "", "contentType": "text"},
            "attachments": [{"contentUrl": "https://private.invalid?token=private-marker"}],
        },
        {},
    )
    assert result.value == {"id": "message42", "content": "", "content_type": "text"}


def test_responses_with_invalid_shapes_have_fixed_safe_errors() -> None:
    operation = "teams.message_get"
    with pytest.raises(ConnectorError) as error:
        microsoft.finish(
            operation,
            {"team_id": "team42", "channel_id": CHANNEL, "message_id": "message42"},
            policy(operation),
            {"id": "private-marker", "body": "invalid"},
            {},
        )
    assert "private-marker" not in str(error.value)
