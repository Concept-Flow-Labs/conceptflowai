"""Deterministic SaaS wire contracts, scoped projections and uncertain-write failures."""

from __future__ import annotations

import copy
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest

from conceptflowai.connectors.adapters import hubspot, notion, salesforce, slack
from conceptflowai.connectors.catalog import OperationDefinition
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.projection import project_result

PAGE = "11111111-1111-4111-8111-111111111111"
SOURCE = "22222222-2222-4222-8222-222222222222"
BLOCK = "33333333-3333-4333-8333-333333333333"
RECORD = "001000000000001AAA"
TS = "1700000000.000001"
MODULES = {"slack": slack, "notion": notion, "salesforce": salesforce, "hubspot": hubspot}
ORIGINS = {
    "slack": "https://slack.com",
    "notion": "https://api.notion.com",
    "salesforce": "https://fixture.my.salesforce.com",
    "hubspot": "https://api.hubapi.com",
}
SCOPES = (
    "channels:read",
    "groups:read",
    "channels:history",
    "groups:history",
    "chat:write",
    "search:read",
    "read_content",
    "insert_content",
    "update_content",
    "api",
    "crm.objects.contacts.read",
    "crm.objects.contacts.write",
    "tickets",
)


def policy(provider: str, **changes: Any) -> ConnectorPolicy:
    values: dict[str, Any] = {
        "id": provider + "-fixture",
        "label": "Synthetic reviewed account",
        "provider": provider,
        "workspace_id": UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        "owner_user_id": UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        "base_url": ORIGINS[provider],
        "allowed_origins": (ORIGINS[provider],),
        "allowed_operations": tuple(
            item["operation_id"] for item in MODULES[provider].OPERATION_DESCRIPTORS
        ),
        "allowed_resource_ids": {
            "channels": ("C123",),
            "pages": (PAGE,),
            "data_sources": (SOURCE,),
            "blocks": (BLOCK,),
            "objects": ("Account", "contacts", "tickets"),
        },
        "allowed_fields": {
            PAGE: ("Name", "Status"),
            SOURCE: ("Name", "Status"),
            "Account": ("Id", "Name", "Active__c"),
            "contacts": ("firstname", "email", "website"),
            "tickets": ("subject",),
        },
        "scopes": SCOPES,
        "auth_mode": "bearer",
        "token_kind": "bot" if provider == "slack" else "delegated",
        "credential_ref": "SAAS_SYNTHETIC_TOKEN",
    }
    values.update(changes)
    return ConnectorPolicy.model_validate(values)


CASES: list[tuple[str, dict[str, Any], str, str]] = [
    ("slack.conversations.list", {}, "GET", "/api/conversations.list"),
    ("slack.conversations.info", {"channel_id": "C123"}, "GET", "/api/conversations.info"),
    ("slack.conversations.history", {"channel_id": "C123"}, "GET", "/api/conversations.history"),
    ("slack.messages.search", {"query": "release"}, "GET", "/api/search.messages"),
    (
        "slack.messages.create",
        {"channel_id": "C123", "text": "Reviewed message"},
        "POST",
        "/api/chat.postMessage",
    ),
    (
        "slack.messages.update",
        {"channel_id": "C123", "message_ts": TS, "text": "Reviewed update"},
        "POST",
        "/api/chat.update",
    ),
    ("notion.pages.search", {"query": "release"}, "POST", "/v1/search"),
    ("notion.pages.get", {"page_id": PAGE}, "GET", "/v1/pages/" + PAGE),
    (
        "notion.pages.create",
        {
            "parent_type": "data_source",
            "parent_id": SOURCE,
            "properties": {"Name": {"title": [{"text": {"content": "Reviewed"}}]}},
        },
        "POST",
        "/v1/pages",
    ),
    (
        "notion.pages.update",
        {"page_id": PAGE, "properties": {"Status": {"select": {"name": "Done"}}}},
        "PATCH",
        "/v1/pages/" + PAGE,
    ),
    ("notion.blocks.list", {"block_id": BLOCK}, "GET", f"/v1/blocks/{BLOCK}/children"),
    (
        "notion.blocks.append",
        {"block_id": BLOCK, "paragraphs": ["Reviewed paragraph"]},
        "PATCH",
        f"/v1/blocks/{BLOCK}/children",
    ),
    ("notion.data_sources.get", {"data_source_id": SOURCE}, "GET", "/v1/data_sources/" + SOURCE),
    (
        "notion.data_sources.query",
        {"data_source_id": SOURCE},
        "POST",
        f"/v1/data_sources/{SOURCE}/query",
    ),
    ("salesforce.objects.list", {}, "GET", "/services/data/v68.0/sobjects/"),
    (
        "salesforce.objects.describe",
        {"object": "Account"},
        "GET",
        "/services/data/v68.0/sobjects/Account/describe",
    ),
    ("salesforce.records.query", {"object": "Account"}, "GET", "/services/data/v68.0/query"),
    (
        "salesforce.records.get",
        {"object": "Account", "record_id": RECORD},
        "GET",
        "/services/data/v68.0/sobjects/Account/" + RECORD,
    ),
    (
        "salesforce.records.create",
        {"object": "Account", "fields": {"Name": "Reviewed"}},
        "POST",
        "/services/data/v68.0/sobjects/Account/",
    ),
    (
        "salesforce.records.update",
        {"object": "Account", "record_id": RECORD, "fields": {"Name": "Reviewed"}},
        "PATCH",
        "/services/data/v68.0/sobjects/Account/" + RECORD,
    ),
    ("hubspot.records.list", {"object": "contacts"}, "GET", "/crm/objects/2026-09/contacts"),
    (
        "hubspot.records.search",
        {"object": "contacts", "query": "release"},
        "POST",
        "/crm/objects/2026-09/contacts/search",
    ),
    (
        "hubspot.records.get",
        {"object": "contacts", "record_id": "123"},
        "GET",
        "/crm/objects/2026-09/contacts/123",
    ),
    (
        "hubspot.records.create",
        {"object": "contacts", "properties": {"firstname": "Reviewed"}},
        "POST",
        "/crm/objects/2026-09/contacts",
    ),
    (
        "hubspot.records.update",
        {"object": "contacts", "record_id": "123", "properties": {"firstname": "Reviewed"}},
        "PATCH",
        "/crm/objects/2026-09/contacts/123",
    ),
]


@pytest.mark.parametrize("provider", list(MODULES))
@pytest.mark.parametrize(
    "origin",
    [
        "https://unrelated.example",
        "http://slack.com",
        "https://slack.com.attacker.example",
        "https://user:password@slack.com",
        "https://slack.com/api",
        "https://slack.com?token=value",
        "https://slack.com:8443",
    ],
)
def test_saas_planners_refuse_wrong_provider_origins(provider: str, origin: str) -> None:
    operation, args, _, _ = next(case for case in CASES if case[0].startswith(provider + "."))
    configured = policy(provider).model_copy(update={"base_url": origin})
    with pytest.raises(ConnectorError) as error:
        MODULES[provider].plan(operation, args, configured)
    assert error.value.code == "CONNECTOR_ORIGIN_FORBIDDEN"


@pytest.mark.parametrize(
    "origin",
    [
        "https://fixture.my.salesforce.com",
        "https://fixture--sandbox.sandbox.my.salesforce.com",
    ],
)
def test_salesforce_accepts_exact_configured_my_domain_and_sandbox(origin: str) -> None:
    assert salesforce.plan(
        "salesforce.objects.list", {}, policy("salesforce", base_url=origin)
    ).path.endswith("/sobjects/")


def module_policy(operation: str) -> tuple[ModuleType, ConnectorPolicy]:
    provider = operation.partition(".")[0]
    account = (
        policy(provider, token_kind="user")
        if operation == "slack.messages.search"
        else policy(provider)
    )
    return MODULES[provider], account


def page(identifier: str = PAGE) -> dict[str, Any]:
    return {
        "object": "page",
        "id": identifier,
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": "Reviewed title"}]},
            "Status": {"type": "select", "select": {"name": "Done"}},
            "Unapproved": {"type": "rich_text", "rich_text": [{"plain_text": "private-marker"}]},
        },
    }


def response(operation: str) -> Any:
    if operation == "slack.conversations.list":
        return {
            "ok": True,
            "channels": [
                {"id": "C123", "name": "reviewed", "is_private": False},
                {"id": "C999", "name": "private-marker"},
            ],
            "response_metadata": {"next_cursor": "next-page"},
        }
    if operation == "slack.conversations.info":
        return {"ok": True, "channel": {"id": "C123", "name": "reviewed", "is_private": False}}
    if operation == "slack.conversations.history":
        return {
            "ok": True,
            "messages": [{"ts": TS, "text": "Reviewed", "user": "U123"}],
            "has_more": False,
        }
    if operation == "slack.messages.search":
        return {
            "ok": True,
            "messages": {
                "matches": [
                    {"ts": TS, "text": "Reviewed", "channel": {"id": "C123"}},
                    {"ts": TS, "text": "private-marker", "channel": {"id": "C999"}},
                ]
            },
        }
    if operation.startswith("slack.messages."):
        return {"ok": True, "channel": "C123", "ts": TS, "message": {"text": "Reviewed"}}
    if operation in {"notion.pages.get", "notion.pages.update"}:
        return page()
    if operation == "notion.pages.create":
        return page() | {"parent": {"data_source_id": SOURCE}}
    if operation == "notion.data_sources.get":
        return {
            "object": "data_source",
            "id": SOURCE,
            "title": [{"plain_text": "Reviewed source"}],
            "properties": {"Name": {"type": "title"}, "Unapproved": {"type": "rich_text"}},
        }
    if operation == "notion.pages.search":
        return {
            "object": "list",
            "results": [page(), page("ffffffff-ffff-4fff-8fff-ffffffffffff")],
            "next_cursor": None,
            "has_more": False,
        }
    if operation == "notion.data_sources.query":
        return {"object": "list", "results": [page()], "next_cursor": None, "has_more": False}
    if operation.startswith("notion.blocks."):
        return {
            "object": "list",
            "results": [
                {
                    "id": BLOCK,
                    "type": "paragraph",
                    "paragraph": {"rich_text": [{"plain_text": "Reviewed paragraph"}]},
                }
            ],
            "next_cursor": None,
            "has_more": False,
        }
    if operation == "salesforce.objects.list":
        return {
            "sobjects": [
                {"name": "Account", "label": "Account"},
                {"name": "SecretObject", "label": "private-marker"},
            ]
        }
    if operation == "salesforce.objects.describe":
        return {
            "name": "Account",
            "fields": [{"name": "Name", "type": "string"}, {"name": "Secret__c", "type": "string"}],
            "childRelationships": [{"object": "private-marker"}],
        }
    sf_record = {
        "attributes": {"type": "Account", "url": "/private"},
        "Id": RECORD,
        "Name": "Reviewed",
        "Secret__c": "private-marker",
    }
    if operation == "salesforce.records.query":
        return {"records": [sf_record], "done": True, "totalSize": 1}
    if operation == "salesforce.records.get":
        return sf_record
    if operation == "salesforce.records.create":
        return {"id": RECORD, "success": True, "errors": []}
    if operation == "salesforce.records.update":
        return None
    hub_record = {
        "id": "123",
        "properties": {
            "firstname": "Reviewed",
            "email": "reviewed@example.invalid",
            "unapproved": "private-marker",
        },
        "archived": False,
    }
    return (
        {
            "results": [hub_record],
            "paging": {
                "next": {
                    "after": "456",
                    "link": "https://unapproved.invalid/path?access_token=private-marker",
                }
            },
        }
        if operation.endswith(("list", "search"))
        else hub_record
    )


@pytest.mark.parametrize("operation,args,method,path", CASES, ids=[item[0] for item in CASES])
def test_every_saas_operation_has_exact_pinned_wire_plan(
    operation: str, args: dict[str, Any], method: str, path: str
) -> None:
    module, account = module_policy(operation)
    request = module.plan(operation, copy.deepcopy(args), account)
    assert request.method == method and request.path == path
    assert not request.path.startswith("http") and request.body_bytes is None
    assert all(
        key.lower() not in {"authorization", "cookie", "x-api-key"} for key, _ in request.headers
    )
    assert "SAAS_SYNTHETIC_TOKEN" not in repr(request)
    if operation.startswith("notion."):
        assert dict(request.headers)["Notion-Version"] == "2026-03-11"


@pytest.mark.parametrize("operation,args,_method,_path", CASES, ids=[item[0] for item in CASES])
def test_every_default_output_projects_to_a_closed_contract(
    operation: str, args: dict[str, Any], _method: str, _path: str
) -> None:
    module, account = module_policy(operation)
    descriptor = OperationDefinition.model_validate(
        next(item for item in module.OPERATION_DESCRIPTORS if item["operation_id"] == operation)
    )
    result = module.finish(operation, copy.deepcopy(args), account, response(operation), {})
    projected = project_result(result.value, descriptor.output_schema)
    assert isinstance(projected, dict)
    assert "private-marker" not in repr(result.value)
    assert "SAAS_SYNTHETIC_TOKEN" not in repr(result)


@pytest.mark.parametrize("operation,args,_method,_path", CASES, ids=[item[0] for item in CASES])
def test_unreviewed_extra_arguments_and_auth_material_are_rejected(
    operation: str, args: dict[str, Any], _method: str, _path: str
) -> None:
    module, account = module_policy(operation)
    with pytest.raises(ConnectorError) as error:
        module.plan(operation, args | {"Authorization": "private-marker"}, account)
    assert error.value.code == "CONNECTOR_ARGUMENT_INVALID"
    assert "private-marker" not in str(error.value)


@pytest.mark.parametrize("provider", MODULES)
def test_declared_scope_is_required_before_any_request(provider: str) -> None:
    operation, args, _, _ = next(case for case in CASES if case[0].startswith(provider + "."))
    with pytest.raises(ConnectorError) as error:
        MODULES[provider].plan(operation, args, policy(provider, scopes=()))
    assert error.value.code == "CONNECTOR_SCOPE_REQUIRED"


@pytest.mark.parametrize("provider", MODULES)
def test_uninstalled_operation_and_unauthorized_operation_are_distinct(provider: str) -> None:
    with pytest.raises(ConnectorError) as unknown:
        MODULES[provider].plan(provider + ".missing.operation", {}, policy(provider))
    assert unknown.value.code == "CONNECTOR_OPERATION_UNSUPPORTED"
    operation, args, _, _ = next(case for case in CASES if case[0].startswith(provider + "."))
    denied = policy(provider).model_copy(update={"allowed_operations": ()})
    with pytest.raises(ConnectorError) as disabled:
        MODULES[provider].plan(operation, args, denied)
    assert disabled.value.code == "CONNECTOR_OPERATION_FORBIDDEN"


@pytest.mark.parametrize(
    "operation,args",
    [
        ("slack.conversations.history", {"channel_id": "C999"}),
        ("notion.pages.get", {"page_id": "ffffffff-ffff-4fff-8fff-ffffffffffff"}),
        ("notion.blocks.list", {"block_id": PAGE}),
        ("notion.data_sources.query", {"data_source_id": PAGE}),
        ("salesforce.records.query", {"object": "SecretObject"}),
        ("hubspot.records.list", {"object": "companies"}),
    ],
)
def test_exact_resource_authority_cannot_be_broadened(operation: str, args: dict[str, Any]) -> None:
    module, account = module_policy(operation)
    with pytest.raises(ConnectorError) as error:
        module.plan(operation, args, account)
    assert error.value.code == "CONNECTOR_RESOURCE_FORBIDDEN"


@pytest.mark.parametrize(
    "bad", ["../other", "https://unapproved.invalid", "C123%2Fother", "C123\r\nX: y"]
)
def test_resource_path_segments_cannot_escape_a_fixed_endpoint(bad: str) -> None:
    with pytest.raises(ConnectorError):
        slack.plan("slack.conversations.info", {"channel_id": bad}, policy("slack"))


@pytest.mark.parametrize("limit", [0, 101, True, "10", 1.5])
def test_page_bounds_are_not_coerced(limit: Any) -> None:
    with pytest.raises(ConnectorError):
        hubspot.plan(
            "hubspot.records.list", {"object": "contacts", "limit": limit}, policy("hubspot")
        )


def test_slack_post_has_no_unreviewed_unfurls_or_impersonation_parameters() -> None:
    request = slack.plan(
        "slack.messages.create",
        {"channel_id": "C123", "text": "Reviewed", "thread_ts": TS},
        policy("slack"),
    )
    assert request.json_body == {
        "channel": "C123",
        "text": "Reviewed",
        "thread_ts": TS,
        "unfurl_links": False,
        "unfurl_media": False,
        "link_names": False,
        "mrkdwn": False,
    }


def test_slack_message_search_rejects_bot_tokens_even_with_search_scope() -> None:
    with pytest.raises(ConnectorError) as error:
        slack.plan("slack.messages.search", {"query": "release"}, policy("slack"))
    assert error.value.code == "CONNECTOR_AUTH_MODE_UNSUPPORTED"


@pytest.mark.parametrize(
    "error,code",
    [
        ("invalid_auth", "CONNECTOR_AUTH_REQUIRED"),
        ("missing_scope", "CONNECTOR_SCOPE_REQUIRED"),
        ("cant_update_message", "CONNECTOR_RESOURCE_FORBIDDEN"),
        ("ratelimited", "CONNECTOR_RATE_LIMITED"),
        ("private-marker", "CONNECTOR_PROVIDER_REJECTED"),
    ],
)
def test_slack_http200_errors_are_safe_definitive_rejections(error: str, code: str) -> None:
    args = {"channel_id": "C123", "message_ts": TS, "text": "Reviewed"}
    with pytest.raises(ConnectorError) as failure:
        slack.finish(
            "slack.messages.update", args, policy("slack"), {"ok": False, "error": error}, {}
        )
    assert failure.value.code == code and not failure.value.outcome_unknown
    assert "private-marker" not in str(failure.value)


def test_slack_malformed_post_response_is_an_uncertain_write() -> None:
    with pytest.raises(ConnectorError) as error:
        slack.finish(
            "slack.messages.create",
            {"channel_id": "C123", "text": "Reviewed"},
            policy("slack"),
            {"ok": True, "channel": "C999", "ts": TS},
            {},
        )
    assert error.value.outcome_unknown and error.value.code == "CONNECTOR_RESPONSE_INVALID"


def test_notion_create_and_append_emit_only_safe_explicit_fields() -> None:
    args = {
        "parent_type": "page",
        "parent_id": PAGE,
        "properties": {"Name": {"title": []}},
        "paragraphs": ["Reviewed"],
    }
    request = notion.plan("notion.pages.create", args, policy("notion"))
    assert request.json_body["parent"] == {"page_id": PAGE}
    assert request.json_body["children"] == [
        {
            "object": "block",
            "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": "Reviewed"}}]},
        }
    ]
    assert set(request.json_body) == {"parent", "properties", "children"}


@pytest.mark.parametrize(
    "operation,args",
    [
        ("notion.pages.update", {"page_id": PAGE, "properties": {"Private": {"number": 1}}}),
        (
            "notion.data_sources.query",
            {"data_source_id": SOURCE, "filter": {"property": "Private", "number": {"equals": 1}}},
        ),
        (
            "notion.data_sources.query",
            {
                "data_source_id": SOURCE,
                "sorts": [{"property": "Private", "direction": "ascending"}],
            },
        ),
    ],
)
def test_notion_property_filters_sorts_and_writes_obey_field_scope(
    operation: str, args: dict[str, Any]
) -> None:
    with pytest.raises(ConnectorError) as error:
        notion.plan(operation, args, policy("notion"))
    assert error.value.code == "CONNECTOR_FIELD_FORBIDDEN"


def test_notion_query_keeps_incomplete_cap_explicit() -> None:
    body = response("notion.data_sources.query") | {
        "request_status": {"type": "incomplete", "incomplete_reason": "query_result_limit_reached"}
    }
    result = notion.finish(
        "notion.data_sources.query", {"data_source_id": SOURCE}, policy("notion"), body, {}
    )
    assert result.value["incomplete"] and result.value["has_more"] is False


def test_notion_malformed_append_is_an_uncertain_write() -> None:
    with pytest.raises(ConnectorError) as error:
        notion.finish(
            "notion.blocks.append",
            {"block_id": BLOCK, "paragraphs": ["Reviewed"]},
            policy("notion"),
            {"results": [{"id": BLOCK}], "has_more": False},
            {},
        )
    assert error.value.outcome_unknown


def test_salesforce_builds_typed_soql_and_escapes_literal_quotes() -> None:
    request = salesforce.plan(
        "salesforce.records.query",
        {
            "object": "Account",
            "fields": ["Id", "Name"],
            "filters": [
                {"field": "Name", "operator": "eq", "value": "O'Reilly\\test"},
                {"field": "Active__c", "operator": "eq", "value": False},
            ],
            "limit": 7,
        },
        policy("salesforce"),
    )
    assert request.query == (
        (
            "q",
            "SELECT Id,Name FROM Account WHERE Name = 'O\\'Reilly\\\\test' "
            "AND Active__c = false LIMIT 7",
        ),
    )


@pytest.mark.parametrize("fields", [["Secret__c"], ["Name FROM User"], [{}], ["Name", "Name"]])
def test_salesforce_read_field_names_are_safe_and_approved(fields: Any) -> None:
    with pytest.raises(ConnectorError):
        salesforce.plan(
            "salesforce.records.query",
            {"object": "Account", "fields": fields},
            policy("salesforce"),
        )


def test_salesforce_query_cursor_never_uses_an_arbitrary_url_or_cross_object_response() -> None:
    args = {"object": "Account", "cursor": "01g000000000001-100"}
    assert (
        salesforce.plan("salesforce.records.query", args, policy("salesforce")).path
        == "/services/data/v68.0/query/01g000000000001-100"
    )
    with pytest.raises(ConnectorError):
        salesforce.plan(
            "salesforce.records.query",
            args | {"cursor": "https://unapproved.invalid/query"},
            policy("salesforce"),
        )
    body = response("salesforce.records.query")
    body["records"][0]["attributes"]["type"] = "SecretObject"
    with pytest.raises(ConnectorError) as error:
        salesforce.finish("salesforce.records.query", args, policy("salesforce"), body, {})
    assert error.value.code == "CONNECTOR_RESOURCE_FORBIDDEN"


def test_salesforce_provider_next_url_is_pinned_and_reduced_to_a_locator() -> None:
    body = response("salesforce.records.query") | {
        "done": False,
        "nextRecordsUrl": "/services/data/v68.0/query/01g000000000001-100",
    }
    result = salesforce.finish(
        "salesforce.records.query", {"object": "Account"}, policy("salesforce"), body, {}
    )
    assert result.next_cursor == "01g000000000001-100" and result.has_more
    with pytest.raises(ConnectorError):
        salesforce.finish(
            "salesforce.records.query",
            {"object": "Account"},
            policy("salesforce"),
            body | {"nextRecordsUrl": "https://unapproved.invalid/query"},
            {},
        )


def test_salesforce_update_preserves_reviewed_concurrency_header_and_204() -> None:
    args = {
        "object": "Account",
        "record_id": RECORD,
        "fields": {"Name": "Reviewed"},
        "if_unmodified_since": "Wed, 18 Nov 2026 10:00:00 GMT",
    }
    request = salesforce.plan("salesforce.records.update", args, policy("salesforce"))
    assert request.headers == (("If-Unmodified-Since", "Wed, 18 Nov 2026 10:00:00 GMT"),)
    assert salesforce.finish(
        "salesforce.records.update", args, policy("salesforce"), None, {}
    ).value == {"id": RECORD, "updated": True}


def test_hubspot_search_builds_structured_filters_and_exact_property_set() -> None:
    args = {
        "object": "contacts",
        "fields": ["email"],
        "filter_groups": [
            {"filters": [{"property": "firstname", "operator": "EQ", "value": "Reviewed"}]}
        ],
        "sorts": ["-firstname"],
        "limit": 7,
        "cursor": "14",
    }
    request = hubspot.plan("hubspot.records.search", args, policy("hubspot"))
    assert request.json_body == {
        "properties": ["email"],
        "limit": 7,
        "after": "14",
        "filterGroups": [
            {"filters": [{"propertyName": "firstname", "operator": "EQ", "value": "Reviewed"}]}
        ],
        "sorts": ["-firstname"],
    }


def test_hubspot_does_not_expose_unapproved_properties_or_signed_urls() -> None:
    body = response("hubspot.records.get")
    body["properties"]["website"] = "https://unapproved.invalid/file?X-Amz-Signature=private-marker"
    body["access_token"] = "private-marker"
    result = hubspot.finish(
        "hubspot.records.get",
        {"object": "contacts", "record_id": "123"},
        policy("hubspot"),
        body,
        {},
    )
    assert result.value["properties"] == {
        "firstname": "Reviewed",
        "email": "reviewed@example.invalid",
    }
    assert "private-marker" not in repr(result.value)


def test_custom_crm_output_schema_can_select_only_explicit_allowed_business_fields() -> None:
    result = salesforce.finish(
        "salesforce.records.get",
        {"object": "Account", "record_id": RECORD},
        policy("salesforce"),
        response("salesforce.records.get"),
        {},
    )
    schema = {
        "type": "object",
        "properties": {"Name": {"type": "string", "maxLength": 100}},
        "required": ["Name"],
        "additionalProperties": False,
    }
    assert project_result(result.value, schema) == {"Name": "Reviewed"}


@pytest.mark.parametrize(
    "provider,operation,args,body",
    [
        (
            "salesforce",
            "salesforce.records.create",
            {"object": "Account", "fields": {"Name": "Reviewed"}},
            {"success": True},
        ),
        (
            "hubspot",
            "hubspot.records.create",
            {"object": "contacts", "properties": {"firstname": "Reviewed"}},
            {"properties": {}},
        ),
    ],
)
def test_malformed_create_success_is_never_classified_as_safe_to_replay(
    provider: str, operation: str, args: dict[str, Any], body: dict[str, Any]
) -> None:
    with pytest.raises(ConnectorError) as error:
        MODULES[provider].finish(operation, args, policy(provider), body, {})
    assert error.value.code == "CONNECTOR_RESPONSE_INVALID" and error.value.outcome_unknown
