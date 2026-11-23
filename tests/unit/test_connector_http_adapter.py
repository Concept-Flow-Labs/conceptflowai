"""Generic HTTP has exact paths/fields, not arbitrary credentialed network access."""

from typing import Any
from uuid import uuid4

import pytest

from conceptflowai.connectors.adapters.http import OPERATION_DESCRIPTORS, finish, plan
from conceptflowai.connectors.catalog import OperationDefinition
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import ConnectorError


def policy(**changes: Any) -> ConnectorPolicy:
    return ConnectorPolicy(
        id="fixture",
        label="Fixture",
        provider="http",
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        base_url="https://api.example.com",
        allowed_operations=tuple(item["operation_id"] for item in OPERATION_DESCRIPTORS),
        allowed_resource_ids={"path": ("/records",)},
        allowed_fields={"query": ("limit",), "headers": ("If-Match",), "body": ("name",)},
        **changes,
    )


@pytest.mark.parametrize("descriptor", OPERATION_DESCRIPTORS)
def test_four_registered_http_contracts_have_safe_wire_plans(descriptor: dict[str, Any]) -> None:
    operation = OperationDefinition.model_validate(descriptor)
    args: dict[str, Any] = {"path": "/records", "query": {"limit": "5"}}
    if operation.effect == "write":
        args["body_json"] = '{"name":"fixture"}'
    request = plan(operation.id, args, policy())
    assert request.path == "/records" and request.method == operation.label.split()[0]
    assert request.query == (("limit", "5"),)
    assert not any(key.lower() == "authorization" for key, _ in request.headers)


@pytest.mark.parametrize(
    "args",
    [
        {"path": "https://evil.invalid"},
        {"path": "/unapproved"},
        {"path": "/records", "query": {"token": "private-marker"}},
        {"path": "/records", "headers": {"Authorization": "private-marker"}},
        {"path": "/records", "body_json": '{"secret":"private-marker"}'},
        {"path": "/records", "body_json": '{"name":NaN}'},
        {"path": "/records", "body_json": '{"name":"a","name":"b"}'},
        {"path": "/records", "body_json": "{}", "body": {}},
    ],
)
def test_scope_and_payload_escape_is_rejected_before_network(args: dict[str, Any]) -> None:
    with pytest.raises(ConnectorError) as error:
        plan("http.post_json", args, policy())
    assert "private-marker" not in str(error.value)


def test_read_request_cannot_carry_a_body_and_write_result_preserves_actual_status() -> None:
    with pytest.raises(ConnectorError):
        plan("http.get_json", {"path": "/records", "body": {}}, policy())
    result = finish(
        "http.post_json",
        {},
        policy(),
        {"id": "1", "access_token": "private-marker"},
        {},
        status_code=201,
    )
    assert result.value == {"status_code": 201, "body": {"id": "1"}}


@pytest.mark.parametrize(
    "changes",
    [
        {"path": "/elsewhere"},
        {"body_json": '{"private":1}'},
        {"query": {"token": "value"}},
        {"headers": {"Authorization": "value"}},
    ],
)
def test_webhook_accepts_only_its_reviewed_destination_and_payload(
    changes: dict[str, Any],
) -> None:
    configured = policy().model_copy(
        update={
            "provider": "webhook",
            "allowed_operations": ("webhook.send_json",),
        }
    )
    with pytest.raises(ConnectorError):
        plan(
            "webhook.send_json",
            {"path": "/records", "body_json": '{"name":"R"}'} | changes,
            configured,
        )
