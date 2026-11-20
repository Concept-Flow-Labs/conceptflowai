"""Google request/response contracts; no accounts, tokens or network requests."""

import base64
from typing import Any
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from conceptflowai.connectors.adapters import google
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.projection import project_result
from conceptflowai.workflows.schema_compatibility import is_schema_assignable
from conceptflowai.workflows.validation import _input_schema_issues

RESOURCES = {
    "folder_id": ("folder42",),
    "file_id": ("file42",),
    "parent_id": ("parent42",),
    "spreadsheet_id": ("spread42",),
    "range": ("Data!A1:C10",),
}
DESCRIPTORS = {item["operation_id"]: item for item in google.OPERATION_DESCRIPTORS}
DATA = base64.b64encode(b"col,value\na,1\n").decode()


def policy(operation: str, **changes: Any) -> ConnectorPolicy:
    provider = operation.split(".", 1)[0]
    return ConnectorPolicy(
        id="synthetic_google",
        label="Synthetic Google account",
        provider=provider,
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        base_url="https://www.googleapis.com"
        if provider == "google_drive"
        else "https://sheets.googleapis.com",
        allowed_operations=tuple(name for name in DESCRIPTORS if name.startswith(provider + ".")),
        allowed_resource_ids=RESOURCES,
        allowed_fields={"file_metadata": ("name", "description")},
        scopes=(google.DRIVE_FILE,),
        **changes,
    )


CASES = [
    ("google_drive.files_list", {"folder_id": "folder42"}, "GET", "/drive/v3/files"),
    ("google_drive.file_get", {"file_id": "file42"}, "GET", "/drive/v3/files/file42"),
    ("google_drive.file_download", {"file_id": "file42"}, "GET", "/drive/v3/files/file42"),
    (
        "google_drive.file_export",
        {"file_id": "file42", "media_type": "application/pdf"},
        "GET",
        "/drive/v3/files/file42/export",
    ),
    (
        "google_drive.folder_create",
        {"parent_id": "parent42", "name": "Results"},
        "POST",
        "/drive/v3/files",
    ),
    (
        "google_drive.file_create",
        {
            "parent_id": "parent42",
            "name": "data.csv",
            "content_base64": DATA,
            "media_type": "text/csv",
        },
        "POST",
        "/upload/drive/v3/files",
    ),
    (
        "google_drive.file_update",
        {"file_id": "file42", "name": "Renamed.csv"},
        "PATCH",
        "/drive/v3/files/file42",
    ),
    (
        "google_sheets.spreadsheet_get",
        {"spreadsheet_id": "spread42"},
        "GET",
        "/v4/spreadsheets/spread42",
    ),
    ("google_sheets.spreadsheet_create", {"title": "Reviewed results"}, "POST", "/v4/spreadsheets"),
    (
        "google_sheets.values_get",
        {"spreadsheet_id": "spread42", "range": "Data!A1:C10"},
        "GET",
        "/v4/spreadsheets/spread42/values/Data%21A1%3AC10",
    ),
    (
        "google_sheets.values_update",
        {"spreadsheet_id": "spread42", "range": "Data!A1:C10", "values": [[1, True, "=A1"]]},
        "PUT",
        "/v4/spreadsheets/spread42/values/Data%21A1%3AC10",
    ),
    (
        "google_sheets.values_append",
        {"spreadsheet_id": "spread42", "range": "Data!A1:C10", "values_json": '[[1,true,"=A1"]]'},
        "POST",
        "/v4/spreadsheets/spread42/values/Data%21A1%3AC10:append",
    ),
]


@pytest.mark.parametrize("operation,args,method,path", CASES)
def test_every_google_operation_builds_one_exact_credential_free_request(
    operation: str, args: dict[str, Any], method: str, path: str
) -> None:
    request = google.plan(operation, args, policy(operation))
    assert request.method == method and request.path == path
    assert not request.path.startswith("http")
    assert all(name.lower() != "authorization" for name, _ in request.headers)
    assert not request.allow_download_redirect


@pytest.mark.parametrize(
    "descriptor", google.OPERATION_DESCRIPTORS, ids=lambda x: x["operation_id"]
)
def test_google_catalog_schemas_are_valid_and_compatible(descriptor: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(descriptor["input_schema"])
    assert not _input_schema_issues(descriptor["output_schema"])
    assert is_schema_assignable(descriptor["input_schema"], descriptor["input_schema"])
    assert descriptor["effect"] in {"read", "write"}
    assert descriptor["docs_url"].startswith("https://developers.google.com/")


def test_drive_folder_query_escapes_user_text_and_pins_exact_parent() -> None:
    request = google.plan(
        "google_drive.files_list",
        {
            "folder_id": "folder42",
            "name_contains": "Bob's \\ files",
            "page_size": 3,
            "cursor": "opaque-token",
        },
        policy("google_drive.files_list"),
    )
    query = dict(request.query)
    assert (
        query["q"]
        == "'folder42' in parents and trashed = false and name contains 'Bob\\'s \\\\ files'"
    )
    assert query["pageToken"] == "opaque-token" and query["pageSize"] == "3"
    assert "nextPageToken" in query["fields"] and "webContentLink" not in query["fields"]


def test_empty_drive_page_with_continuation_is_not_treated_as_end() -> None:
    operation = "google_drive.files_list"
    result = google.finish(
        operation,
        {"folder_id": "folder42"},
        policy(operation),
        {"files": [], "nextPageToken": "next", "incompleteSearch": True},
        {},
    )
    assert result.value == {"items": [], "incomplete_search": True}
    assert result.next_cursor == "next" and result.has_more and result.request_count == 1


@pytest.mark.parametrize(
    "change,code",
    [
        ({"allowed_operations": ()}, "CONNECTOR_OPERATION_FORBIDDEN"),
        ({"scopes": ()}, "CONNECTOR_SCOPE_REQUIRED"),
        ({"allowed_resource_ids": {}}, "CONNECTOR_RESOURCE_FORBIDDEN"),
        ({"token_kind": "application"}, "CONNECTOR_AUTH_MODE_UNSUPPORTED"),
        ({"base_url": "https://private.invalid"}, "CONNECTOR_POLICY_INVALID"),
    ],
)
def test_google_scope_mode_resource_and_operation_are_independent_limits(
    change: dict[str, Any], code: str
) -> None:
    configuration = policy("google_drive.file_get").model_copy(update=change)
    with pytest.raises(ConnectorError) as error:
        google.plan("google_drive.file_get", {"file_id": "file42"}, configuration)
    assert error.value.code == code


@pytest.mark.parametrize(
    "args",
    [
        {"file_id": "not-approved"},
        {"file_id": "file42/../../private"},
        {"file_id": "file42", "url": "https://private.invalid"},
        {"file_id": 3},
    ],
)
def test_invalid_or_unapproved_file_identifiers_never_become_requests(args: dict[str, Any]) -> None:
    with pytest.raises(ConnectorError):
        google.plan("google_drive.file_get", args, policy("google_drive.file_get"))


def test_download_and_workspace_export_are_distinct_operations() -> None:
    download = google.plan(
        "google_drive.file_download", {"file_id": "file42"}, policy("google_drive.file_download")
    )
    export = google.plan(
        "google_drive.file_export",
        {"file_id": "file42", "media_type": "application/pdf"},
        policy("google_drive.file_export"),
    )
    assert download.response_kind == export.response_kind == "binary"
    assert dict(download.query)["alt"] == "media"
    assert export.path.endswith("/export") and dict(export.query) == {"mimeType": "application/pdf"}
    result = google.finish(
        "google_drive.file_download",
        {"file_id": "file42"},
        policy("google_drive.file_download"),
        b"a,b\n",
        {"content-type": "text/csv; charset=UTF-8"},
    )
    assert result.value == {"content_base64": "YSxiCg==", "media_type": "text/csv"}


def test_drive_multipart_uses_validated_media_header_and_exact_content() -> None:
    request = google.plan(
        "google_drive.file_create",
        {
            "parent_id": "parent42",
            "name": "Résumé.csv",
            "media_type": "text/csv",
            "content_base64": DATA,
        },
        policy("google_drive.file_create"),
    )
    assert request.body_bytes is not None
    content_type = dict(request.headers)["Content-Type"]
    assert content_type.startswith("multipart/related; boundary=cfa_")
    assert (
        b"col,value\na,1\n" in request.body_bytes
        and b'"parents":["parent42"]' in request.body_bytes
    )
    assert dict(request.query)["uploadType"] == "multipart"


@pytest.mark.parametrize("payload", ["%%%", base64.b64encode(b"x" * 98_305).decode()])
def test_upload_rejects_invalid_or_oversized_base64(payload: str) -> None:
    with pytest.raises(ConnectorError):
        google.plan(
            "google_drive.file_create",
            {
                "parent_id": "parent42",
                "name": "a.csv",
                "media_type": "text/csv",
                "content_base64": payload,
            },
            policy("google_drive.file_create"),
        )


def test_metadata_update_requires_exact_field_allowlist_and_a_real_change() -> None:
    configuration = policy("google_drive.file_update").model_copy(update={"allowed_fields": {}})
    with pytest.raises(ConnectorError) as error:
        google.plan(
            "google_drive.file_update",
            {"file_id": "file42", "description": "private-marker"},
            configuration,
        )
    assert error.value.code == "CONNECTOR_FIELD_FORBIDDEN" and "private-marker" not in str(
        error.value
    )
    with pytest.raises(ConnectorError):
        google.plan(
            "google_drive.file_update", {"file_id": "file42"}, policy("google_drive.file_update")
        )


def test_private_urls_and_tokens_are_not_available_to_custom_projection() -> None:
    operation = "google_drive.file_get"
    result = google.finish(
        operation,
        {"file_id": "file42"},
        policy(operation),
        {
            "id": "file42",
            "name": "File",
            "access_token": "private-marker",
            "exportLinks": {"text/csv": "https://private.invalid?token=private-marker"},
        },
        {},
    )
    assert result.value == {"id": "file42", "name": "File"}
    assert project_result(result.value, DESCRIPTORS[operation]["output_schema"]) == result.value


@pytest.mark.parametrize(
    "values",
    [
        {},
        [],
        [[]],
        [[None]],
        [[{}]],
        [[float("nan")]],
        [[9_007_199_254_740_992]],
    ],
)
def test_sheets_rejects_non_scalar_empty_ambiguous_or_unsafe_matrices(values: Any) -> None:
    with pytest.raises(ConnectorError):
        google.plan(
            "google_sheets.values_update",
            {"spreadsheet_id": "spread42", "range": "Data!A1:C10", "values": values},
            policy("google_sheets.values_update"),
        )


@pytest.mark.parametrize(
    "payload", ["[[NaN]]", "[[9007199254740992]]", '[["\\u0000"]]', '{"x":1}', '[[{"x":1}]]']
)
def test_values_json_is_parsed_as_bounded_scalar_json(payload: str) -> None:
    with pytest.raises(ConnectorError):
        google.plan(
            "google_sheets.values_update",
            {"spreadsheet_id": "spread42", "range": "Data!A1:C10", "values_json": payload},
            policy("google_sheets.values_update"),
        )


def test_sheets_native_and_encoded_values_have_identical_raw_wire_semantics() -> None:
    operation = "google_sheets.values_update"
    configuration = policy(operation)
    base = {"spreadsheet_id": "spread42", "range": "Data!A1:C10"}
    native = google.plan(operation, base | {"values": [[1, False, "=SUM(A1:A2)"]]}, configuration)
    encoded = google.plan(
        operation, base | {"values_json": '[[1,false,"=SUM(A1:A2)"]]'}, configuration
    )
    assert native == encoded
    assert dict(native.query)["valueInputOption"] == "RAW"
    with pytest.raises(ConnectorError):
        google.plan(operation, base | {"values": [[1]], "values_json": "[[1]]"}, configuration)
    with pytest.raises(ConnectorError):
        google.plan(operation, base, configuration)


def test_sheet_read_returns_explicit_text_cells_with_missing_false_and_zero_preserved() -> None:
    operation = "google_sheets.values_get"
    result = google.finish(
        operation,
        {"spreadsheet_id": "spread42", "range": "Data!A1:C10"},
        policy(operation),
        {"range": "Data!A1:C2", "values": [[0, False, ""], [1.25, None, "text"]]},
        {},
    )
    assert result.value == {
        "range": "Data!A1:C2",
        "rows": [["0", "FALSE", ""], ["1.25", "", "text"]],
    }
    assert project_result(result.value, DESCRIPTORS[operation]["output_schema"]) == result.value


@pytest.mark.parametrize("requested", ["A1:C10", "Data!A:A", "Data!C10:A1", "Data!A1:ZZ1000"])
def test_range_must_be_an_explicit_bounded_rectangular_range(requested: str) -> None:
    configuration = policy("google_sheets.values_get").model_copy(
        update={"allowed_resource_ids": RESOURCES | {"range": (requested,)}}
    )
    with pytest.raises(ConnectorError):
        google.plan(
            "google_sheets.values_get",
            {"spreadsheet_id": "spread42", "range": requested},
            configuration,
        )


def test_google_responses_reject_invalid_shapes_without_private_diagnostics() -> None:
    with pytest.raises(ConnectorError) as error:
        google.finish(
            "google_drive.file_get",
            {"file_id": "file42"},
            policy("google_drive.file_get"),
            {"id": 1, "name": "private-marker"},
            {},
        )
    assert "private-marker" not in str(error.value)
    with pytest.raises(ConnectorError):
        google.finish(
            "google_sheets.values_get",
            {"spreadsheet_id": "spread42", "range": "Data!A1:C10"},
            policy("google_sheets.values_get"),
            {"range": "Data!A1:C1", "values": [[1, 2, 3, 4]]},
            {},
        )


def test_sheets_append_summary_normalizes_provider_update_counters() -> None:
    operation = "google_sheets.values_append"
    args = {"spreadsheet_id": "spread42", "range": "Data!A1:C10", "values": [[1]]}
    result = google.finish(
        operation,
        args,
        policy(operation),
        {
            "spreadsheetId": "spread42",
            "updates": {"updatedRange": "Data!A11:A11", "updatedRows": 1, "updatedCells": 1},
        },
        {},
    )
    assert result.value == {
        "spreadsheet_id": "spread42",
        "updated_range": "Data!A11:A11",
        "updated_rows": 1,
        "updated_cells": 1,
    }


def test_values_update_cannot_write_a_larger_matrix_than_approved_rectangle() -> None:
    operation = "google_sheets.values_update"
    with pytest.raises(ConnectorError):
        google.plan(
            operation,
            {"spreadsheet_id": "spread42", "range": "Data!A1:C10", "values": [[1, 2, 3, 4]]},
            policy(operation),
        )


def test_google_cursor_rejects_control_characters_before_query_serialization() -> None:
    with pytest.raises(ConnectorError):
        google.plan(
            "google_drive.files_list",
            {"folder_id": "folder42", "cursor": "private-marker\n"},
            policy("google_drive.files_list"),
        )


def test_quoted_sheet_names_with_apostrophes_are_encoded_and_bounded() -> None:
    operation = "google_sheets.values_get"
    selected_range = "'O''Brien'!A1:C10"
    configuration = policy(operation).model_copy(
        update={"allowed_resource_ids": RESOURCES | {"range": (selected_range,)}}
    )
    request = google.plan(
        operation, {"spreadsheet_id": "spread42", "range": selected_range}, configuration
    )
    assert request.path.endswith("%27O%27%27Brien%27%21A1%3AC10")
