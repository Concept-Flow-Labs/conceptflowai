"""Credential-free catalog, policy and projection guarantees; no external accounts or IO."""

import copy
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

import conceptflowai.connectors.catalog as catalog
from conceptflowai.connectors import database, mongodb, redis
from conceptflowai.connectors.adapters.http import WEBHOOK_DESCRIPTOR
from conceptflowai.connectors.catalog import CatalogDefinition, OperationDefinition
from conceptflowai.connectors.configuration import (
    PROVIDERS,
    ConnectorConfiguration,
    ConnectorPolicy,
)
from conceptflowai.connectors.contracts import (
    MAX_BINARY_BYTES,
    AdapterResult,
    ConnectorError,
    RequestPlan,
)
from conceptflowai.connectors.projection import binary_envelope, project_result, sanitize_response
from conceptflowai.workflows.schema_compatibility import is_schema_assignable
from conceptflowai.workflows.validation import _input_schema_issues


def object_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


def policy(**updates: Any) -> ConnectorPolicy:
    values: dict[str, Any] = {
        "id": "drive",
        "label": "Reviewed Drive",
        "provider": "google_drive",
        "workspace_id": uuid4(),
        "owner_user_id": uuid4(),
        "base_url": "https://www.googleapis.com",
        "allowed_operations": ("google_drive.file_get",),
        "allowed_resource_ids": {"file_id": ("approved-file",)},
        "allowed_fields": {"file_metadata": ("name",)},
        "scopes": ("https://www.googleapis.com/auth/drive.readonly",),
        "credential_ref": "DRIVE_ACCESS_TOKEN",
    }
    return ConnectorPolicy.model_validate(values | updates)


def operation(**updates: Any) -> OperationDefinition:
    values = {
        "operation_id": "http.get_json",
        "provider": "http",
        "label": "Read JSON",
        "effect": "read",
        "input_schema": object_schema(
            {"payload": {"type": "object", "properties": {}, "additionalProperties": True}}
        ),
        "output_schema": object_schema({"id": {"type": "string"}}),
        "auth_modes": ["none"],
        "docs_url": "https://www.rfc-editor.org/rfc/rfc9110",
        "pagination_notes": "One explicit page.",
        "replay_notes": "One bounded request.",
    }
    return OperationDefinition.model_validate(values | updates)


def test_catalog_has_distinct_versioned_providers_and_operations() -> None:
    assert {item.id for item in catalog.providers()} == PROVIDERS
    ops = catalog.operations()
    assert ops and len({(op.operation_id, op.version) for op in ops}) == len(ops)
    assert {op.provider for op in ops} == PROVIDERS
    for op in ops:
        assert op.provider in PROVIDERS
        assert is_schema_assignable(op.input_schema, op.input_schema)
        assert not _input_schema_issues(op.output_schema)
        assert not _input_schema_issues(op.default_input_schema)
        assert is_schema_assignable(op.default_input_schema, op.input_schema)
        assert op.docs_url.startswith("https://") and op.pagination_notes and op.replay_notes
        assert op.requires_approval == (op.effect == "write")
        assert (
            catalog.get_operation(op.operation_id, op.version).definition_hash()
            == op.definition_hash()
        )


def test_catalog_reads_are_defensive_copies_and_hash_is_stable() -> None:
    before = catalog.catalog_hash()
    op = catalog.operations()[0]
    op.input_schema["private-marker"] = True
    public = catalog.catalog_document()
    public["providers"].clear()
    assert catalog.catalog_hash() == before
    assert "private-marker" not in catalog.get_operation(op.id).input_schema


def test_new_catalog_contracts_match_their_dispatchers() -> None:
    added = {"webhook", "mariadb", "cockroachdb", "oracle", "sqlite", "mongodb", "redis"}
    descriptors = [
        *database.OPERATION_DESCRIPTORS,
        *mongodb.OPERATION_DESCRIPTORS,
        *redis.OPERATION_DESCRIPTORS,
        WEBHOOK_DESCRIPTOR,
    ]
    expected = {
        item["operation_id"]: OperationDefinition.model_validate(
            item | {"implementation_state": "implemented"}
        )
        for item in descriptors
        if item["provider"] in added
    }
    assert {
        operation.id: operation for operation in catalog.operations() if operation.provider in added
    } == expected


def test_contract_only_operation_cannot_be_misrepresented_as_executable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = CatalogDefinition(providers=catalog.providers(), operations=(operation(),))
    monkeypatch.setattr(catalog, "_catalog", lambda: fake)
    assert catalog.get_operation("http.get_json").implementation_state == "contract"
    with pytest.raises(ConnectorError) as failure:
        catalog.get_operation("http.get_json", require_implemented=True)
    assert failure.value.code == "CONNECTOR_NOT_IMPLEMENTED"
    for version in (True, 2):
        with pytest.raises(ConnectorError):
            catalog.get_operation("http.get_json", version)


def test_catalog_narrows_internal_maps_without_broadening_user_contract() -> None:
    op = operation()
    assert op.default_input_schema["properties"]["payload"]["additionalProperties"] is False
    assert is_schema_assignable(op.default_input_schema, op.input_schema)
    assert op.input_schema["properties"]["payload"]["additionalProperties"] is True
    with pytest.raises(ValidationError):
        operation(output_schema={"type": "object", "additionalProperties": True})
    with pytest.raises(ValidationError):
        operation(input_schema=object_schema({"x": {"type": "string", "pattern": "secret"}}))


def test_policy_has_exact_resource_operation_field_grants_and_nonsecret_pins() -> None:
    configured = policy()
    assert configured.permits("file_id", "approved-file")
    assert not configured.permits("file_id", "different-file")
    assert configured.permits_field("file_metadata", "name")
    assert not configured.permits_field("file_metadata", "owners")
    actions: tuple[Callable[[], None], ...] = (
        lambda: configured.require_resource("file_id", "private-marker"),
        lambda: configured.require_operation("google_drive.file_update"),
    )
    for action in actions:
        with pytest.raises(ConnectorError) as failure:
            action()
        assert "private-marker" not in str(failure.value)
    assert (
        configured.binding_hash()
        == configured.model_copy(
            update={"credential_version": 2, "label": "Other label"}
        ).binding_hash()
    )
    assert (
        configured.binding_hash()
        != configured.model_copy(
            update={"allowed_resource_ids": {"file_id": ("other",)}}
        ).binding_hash()
    )
    assert "approved-file" not in repr(configured) and "DRIVE_ACCESS_TOKEN" not in repr(configured)


@pytest.mark.parametrize(
    "updates",
    [
        {"allowed_resource_ids": {"file_id": ("*",)}},
        {"allowed_resource_ids": {"file_id": ("unsafe\x00resource",)}},
        {"allowed_fields": {"unsafe\x00resource": ("name",)}},
        {"allowed_fields": {"file_metadata": ("name", "name")}},
        {"allowed_operations": ("slack.messages.create",)},
        {"credential_ref": "literal-secret-value"},
        {"access_token": "private-marker"},
        {"private_networks": ("0.0.0.0/0",)},
        {"private_networks": ("10.0.0.1/24",)},
        {"base_url": "https://user:private-marker@example.invalid"},
        {"base_url": "https://example.invalid/path"},
        {
            "provider": "postgresql",
            "allowed_operations": ("postgresql.select",),
            "base_url": "postgresql://user:private-marker@database.example.invalid",
        },
    ],
)
def test_policy_rejects_implicit_access_and_credential_values(updates: dict[str, Any]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        policy(**updates)


def test_connector_configuration_defaults_off_and_rejects_duplicate_policies() -> None:
    configured = ConnectorConfiguration(_env_file=None)
    assert configured.connectors_enabled is False and configured.connector_policies == ()
    one = policy()
    with pytest.raises(ValidationError):
        ConnectorConfiguration(_env_file=None, connector_policies=(one, one))


def test_request_and_adapter_result_repr_omit_private_values() -> None:
    request = RequestPlan(
        "POST",
        "/private-marker",
        (("query", "private-marker"),),
        {"body": "private-marker"},
        (("Header", "private-marker"),),
        b"private-marker",
    )
    assert "private-marker" not in repr(request)
    assert "private-marker" not in repr(
        AdapterResult({"body": "private-marker"}, next_cursor="private-marker")
    )
    failure = ConnectorError("unsafe-private-marker", outcome_unknown=True, retry_after_seconds=7)
    assert (
        failure.code == "CONNECTOR_FAILED"
        and failure.outcome_unknown
        and failure.retry_after_seconds == 7
    )
    assert "private-marker" not in str(failure)


def test_projection_recursively_drops_undeclared_fields_without_mutation() -> None:
    value = {"data": {"items": [{"id": "one", "ignored": "private-marker"}], "ignored": True}}
    before = copy.deepcopy(value)
    schema = object_schema(
        {"items": {"type": "array", "items": object_schema({"id": {"type": "string"}})}}
    )
    assert project_result(value, schema, result_pointer="/data") == {"items": [{"id": "one"}]}
    assert value == before


def test_projection_handles_escaped_field_pointers_and_explicit_array_index() -> None:
    assert project_result({"a/b~c": [7]}, {"type": "integer"}, result_pointer="/a~1b~0c/0") == 7
    for pointer in ("no-leading-slash", "/a~2b", "/a~1b~0c/01", "/missing"):
        with pytest.raises(ConnectorError):
            project_result({"a/b~c": [7]}, {"type": "integer"}, result_pointer=pointer)


@pytest.mark.parametrize("value", [{}, {"id": 7}, {"id": "too-long"}, {"id": None}])
def test_projection_rejects_required_type_and_bounds_mismatch(value: Any) -> None:
    with pytest.raises(ConnectorError) as failure:
        project_result(value, object_schema({"id": {"type": "string", "maxLength": 3}}))
    assert failure.value.code == "CONNECTOR_OUTPUT_SCHEMA_MISMATCH"


@pytest.mark.parametrize(
    "value", ["private-marker\x00", "\ud800", float("nan"), float("inf"), 9007199254740992]
)
def test_projection_rejects_nonstorable_and_unsafe_values(value: Any) -> None:
    schema = {"type": "string" if isinstance(value, str) else "number"}
    with pytest.raises(ConnectorError) as failure:
        project_result(value, schema)
    assert "private-marker" not in str(failure.value)


def test_projection_bounds_size_and_depth() -> None:
    with pytest.raises(ConnectorError):
        project_result("large", {"type": "string"}, max_bytes=2)
    with pytest.raises(ConnectorError):
        sanitize_response([0] * 10_001)
    nested: Any = None
    for _ in range(34):
        nested = [nested]
    with pytest.raises(ConnectorError):
        sanitize_response(nested)


def test_sanitization_removes_authentication_and_signed_urls_recursively() -> None:
    body = {
        "id": "one",
        "access_token": "private-marker",
        "@microsoft.graph.downloadUrl": "private-marker",
        "nested": {"Authorization": "private-marker", "normal": "kept"},
        "links": [
            "https://example.invalid/a?X-Amz-Signature=private-marker",
            "https://example.invalid/page?$skiptoken=opaque",
        ],
        "url": "https://name:private-marker@example.invalid",
    }
    clean = sanitize_response(body)
    assert clean == {
        "id": "one",
        "nested": {"normal": "kept"},
        "links": ["https://example.invalid/page?$skiptoken=opaque"],
    }
    assert "private-marker" not in repr(clean)
    with pytest.raises(ConnectorError):
        project_result(body, object_schema({"access_token": {"type": "string"}}))


def test_binary_envelope_is_small_explicit_json_and_never_exposes_other_headers() -> None:
    assert binary_envelope(
        b"abc", {"Content-Type": "text/plain; charset=utf-8", "Authorization": "private-marker"}
    ) == {"content_base64": "YWJj", "media_type": "text/plain"}
    assert len(binary_envelope(b"x" * MAX_BINARY_BYTES, {})["content_base64"]) == 131_072
    with pytest.raises(ConnectorError):
        binary_envelope(b"x" * (MAX_BINARY_BYTES + 1), {})
    with pytest.raises(ConnectorError):
        binary_envelope(b"x", {"Content-Type": "text/plain\r\nprivate-marker"})
