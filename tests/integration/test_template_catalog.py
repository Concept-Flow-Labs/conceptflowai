"""Authenticated immutable template browsing and fresh-draft instantiation."""

import json
import re
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, update

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.operations.repository import OperationsRepository
from conceptflowai.tenancy.models import Membership
from tests.integration.test_identity_api import sign_in
from tests.integration.test_workflow_api import api, headers, workspace
from tests.integration.test_workflow_portability import (
    assert_only_new_draft,
    capture,
    import_body,
    resource_counts,
)
from tests.integration.test_workflow_portability import (
    endpoint as import_endpoint,
)
from tests.integration.test_workflow_portability import identity_database as identity_database

pytestmark = pytest.mark.integration
VERSIONS = (
    ("csv-regional-revenue", "1.0.0", "e89ebdf8-e061-5e8b-821e-12e24553c988", "1.0.0"),
    ("csv-regional-revenue", "1.1.0", "d15938c1-06c3-527b-8bb4-733ba0ab9950", "1.1.0"),
    ("xlsx-regional-revenue", "1.0.0", "5f58d61d-7a6e-5af3-93d1-8a84941b98b9", "1.1.0"),
    ("csv-sales-totals", "1.0.0", "4e9e88f0-62d2-5d39-9260-fc675b31d31c", "1.1.0"),
)


@pytest.fixture
def client(
    listed_catalog: None, runtime_engine: Engine, runtime_database_url: str
) -> Iterator[TestClient]:
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as result:
        sign_in(result)
        yield result


def catalog(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/v1/templates")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result: list[dict[str, Any]] = response.json()
    return result


def version(
    client: TestClient, template_id: str = "csv-regional-revenue", number: str = "1.1.0"
) -> dict[str, Any]:
    return next(
        item
        for item in catalog(client)
        if (item["template_id"], item["version"]) == (template_id, number)
    )


def endpoint(version_id: str) -> str:
    return f"/api/v1/templates/{version_id}/instantiate"


def body(
    workspace_id: str, selected: dict[str, Any], name: str = "Catalog editable copy"
) -> dict[str, str]:
    return {"workspace_id": workspace_id, "reviewed_hash": selected["document_hash"], "name": name}


def test_catalog_is_read_only_stable_safe_and_currently_compatible(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    destination = workspace(client)
    before = resource_counts(admin_engine, destination)
    entries = catalog(client)
    assert {
        (item["template_id"], item["version"], item["template_version_id"]) for item in entries
    } == {(template, number, identifier) for template, number, identifier, _ in VERSIONS}
    assert len({item["template_version_id"] for item in entries}) == len(entries)
    for item in entries:
        assert item["publisher"] and item["visibility"] == "installation"
        assert re.fullmatch(r"[0-9a-f]{64}", item["document_hash"])
        assert item["compatibility"] == "ready" and item["ready_for_report_editor"] is True
        assert item["required_services"] == [] and item["required_inputs"] == ["sales_file"]
        assert item["warnings"] and item["issues"] == []
        requirement = item["data_requirements"][0]
        assert requirement["input_name"] == "sales_file"
        assert requirement["required_columns"] == ["region", "product", "revenue"]
        assert requirement["max_rows"] == 10000
        assert requirement["format"] in {"csv", "xlsx"}
        assert len(item["node_dependencies"]) == 4
        assert all(
            re.fullmatch(r"[0-9a-f]{64}", node["contract_digest"])
            for node in item["node_dependencies"]
        )
        assert (
            not {"package_json", "definition", "connection_bindings", "execution_hash"}
            & item.keys()
        )
    assert {(item["template_id"], item["version"]) for item in entries if item["is_latest"]} == {
        ("csv-regional-revenue", "1.1.0"),
        ("xlsx-regional-revenue", "1.0.0"),
        ("csv-sales-totals", "1.0.0"),
    }
    workbook = version(client, "xlsx-regional-revenue", "1.0.0")["data_requirements"][0]
    assert (workbook["sheet_name"], workbook["header_row"]) == ("Sales data", 1)
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as reopened:
        reopened.cookies.update(client.cookies)
        assert catalog(reopened) == entries
    assert resource_counts(admin_engine, destination) == before


@pytest.mark.parametrize("template,number,identifier,aggregate_version", VERSIONS)
def test_each_version_instantiates_its_exact_recipe_as_a_fresh_unpublished_draft(
    client: TestClient,
    admin_engine: Engine,
    template: str,
    number: str,
    identifier: str,
    aggregate_version: str,
) -> None:
    selected, destination = version(client, template, number), workspace(client)
    before = resource_counts(admin_engine, destination)
    response = client.post(
        endpoint(identifier),
        json=body(destination, selected),
        headers=headers(client, key=uuid4().hex),
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    created = response.json()
    workflow, draft = created["workflow"], created["draft"]
    assert workflow["workspace_id"] == destination
    assert workflow["owner_user_id"] == client.get("/api/v1/auth/session").json()["user_id"]
    assert workflow["published_revision"] is None and workflow["name"] == "Catalog editable copy"
    definition = draft["definition"]
    assert definition["workflow_id"] == "wf_" + UUID(workflow["id"]).hex
    assert definition["revision"] == 0 and draft["execution_hash"] is None
    assert definition["connection_bindings"] == {}
    aggregate = next(node for node in definition["nodes"] if node["type"] == "table.aggregate")
    assert aggregate["type_version"] == aggregate_version
    assert aggregate["config"]["group_by"] == ([] if template == "csv-sales-totals" else ["region"])
    if template == "csv-sales-totals":
        assert {metric["operation"] for metric in aggregate["config"]["metrics"]} == {
            "sum",
            "count_nonempty",
        }
    parser = definition["nodes"][0]
    assert parser["inputs"]["artifact_id"] == {"source": "input", "pointer": "/sales_file"}
    assert parser["type"] == ("file.read_xlsx" if template.startswith("xlsx") else "file.read_csv")
    assert response.headers["etag"] == '"' + draft["draft_edit_token"] + '"'
    assert response.headers["location"] == f"/api/v1/workflows/{workflow['id']}"
    assert client.get(f"/api/v1/workflows/{workflow['id']}/revisions").json() == []
    assert client.get(f"/api/v1/workflows/{workflow['id']}/runs").json() == []
    assert_only_new_draft(before, resource_counts(admin_engine, destination))


@pytest.mark.parametrize(
    "role,status", [("viewer", 403), ("operator", 403), ("builder", 201), ("admin", 201)]
)
def test_browsing_does_not_grant_destination_edit_permissions(
    client: TestClient,
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    role: str,
    status: int,
) -> None:
    selected, destination = version(client), workspace(client)
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as actor:
        identity = sign_in(actor)
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=UUID(destination),
                    user_id=UUID(str(identity["user_id"])),
                    role=role,
                )
            )
        assert catalog(actor) == catalog(client)
        before = resource_counts(admin_engine, destination)
        response = actor.post(
            endpoint(selected["template_version_id"]),
            json=body(destination, selected),
            headers=headers(actor, key=uuid4().hex),
        )
        assert response.status_code == status, response.text
        if status == 201:
            assert response.json()["workflow"]["owner_user_id"] == str(identity["user_id"])
            assert_only_new_draft(before, resource_counts(admin_engine, destination))
        else:
            assert response.json()["error"]["code"] == "WORKFLOW_PERMISSION_REQUIRED"
            assert resource_counts(admin_engine, destination) == before


def test_anonymous_browsing_and_foreign_destination_creation_are_rejected(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    before = resource_counts(admin_engine, destination)
    with api(runtime_engine, runtime_database_url) as outsider:
        assert outsider.get("/api/v1/templates").status_code == 401
        assert (
            outsider.post(
                endpoint(selected["template_version_id"]), json=body(destination, selected)
            ).status_code
            == 401
        )
        sign_in(outsider)
        response = outsider.post(
            endpoint(selected["template_version_id"]),
            json=body(destination, selected),
            headers=headers(outsider, key=uuid4().hex),
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "WORKFLOW_NOT_FOUND"
    assert resource_counts(admin_engine, destination) == before


def test_instantiation_requires_origin_csrf_and_idempotency(
    client: TestClient, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    payload, url = body(destination, selected), endpoint(selected["template_version_id"])
    valid = headers(client, key=uuid4().hex)
    before = resource_counts(admin_engine, destination)
    for invalid in (
        {},
        {**valid, "Origin": "https://foreign.example"},
        {"Origin": valid["Origin"]},
    ):
        assert client.post(url, json=payload, headers=invalid).status_code == 403
    missing = client.post(url, json=payload, headers=headers(client))
    assert (
        missing.status_code == 422 and missing.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    )
    assert resource_counts(admin_engine, destination) == before


def test_fenced_workspace_rejects_even_a_previously_successful_command(
    client: TestClient, runtime_engine: Engine, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    payload, auth = body(destination, selected), headers(client, key=uuid4().hex)
    url = endpoint(selected["template_version_id"])
    assert client.post(url, json=payload, headers=auth).status_code == 201
    user_id = UUID(client.get("/api/v1/auth/session").json()["user_id"])
    operations = OperationsRepository(runtime_engine)
    plan = operations.plan(user_id, UUID(destination))
    operations.request(
        user_id, UUID(destination), plan.lifecycle_version, plan.plan_hash, uuid4().hex, "a" * 64
    )
    before = resource_counts(admin_engine, destination)
    rejected = client.post(url, json=payload, headers=auth)
    assert rejected.status_code == 404
    assert resource_counts(admin_engine, destination) == before


def test_stale_review_cannot_create_or_reserve_an_instantiation_key(
    client: TestClient, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    auth, url = headers(client, key=uuid4().hex), endpoint(selected["template_version_id"])
    before = resource_counts(admin_engine, destination)
    rejected = client.post(
        url, json={**body(destination, selected), "reviewed_hash": "0" * 64}, headers=auth
    )
    assert (
        rejected.status_code == 409
        and rejected.json()["error"]["code"] == "TEMPLATE_REVIEW_CHANGED"
    )
    assert resource_counts(admin_engine, destination) == before
    accepted = client.post(url, json=body(destination, selected), headers=auth)
    assert accepted.status_code == 201, accepted.text
    assert_only_new_draft(before, resource_counts(admin_engine, destination))


def test_unknown_template_is_not_a_package_or_code_installation_endpoint(
    client: TestClient, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    before = resource_counts(admin_engine, destination)
    response = client.post(
        endpoint(str(uuid4())),
        json=body(destination, selected),
        headers=headers(client, key=uuid4().hex),
    )
    assert response.status_code == 404 and response.json()["error"]["code"] == "TEMPLATE_NOT_FOUND"
    assert resource_counts(admin_engine, destination) == before


@pytest.mark.parametrize(
    "field,value",
    [("definition", {}), ("package_json", "{}"), ("publisher", "untrusted"), ("activate", True)],
)
def test_instantiation_forbids_client_supplied_recipe_or_authority(
    client: TestClient, admin_engine: Engine, field: str, value: Any
) -> None:
    selected, destination = version(client), workspace(client)
    before = resource_counts(admin_engine, destination)
    response = client.post(
        endpoint(selected["template_version_id"]),
        json={**body(destination, selected), field: value},
        headers=headers(client, key=uuid4().hex),
    )
    assert response.status_code == 422
    assert resource_counts(admin_engine, destination) == before


@pytest.mark.parametrize("name", ["", "a" * 201, "invalid\x00name"])
def test_invalid_names_never_create_drafts(
    client: TestClient, admin_engine: Engine, name: str
) -> None:
    selected, destination = version(client), workspace(client)
    before = resource_counts(admin_engine, destination)
    response = client.post(
        endpoint(selected["template_version_id"]),
        json=body(destination, selected, name),
        headers=headers(client, key=uuid4().hex),
    )
    assert response.status_code == 422
    assert resource_counts(admin_engine, destination) == before


def test_duplicate_keys_and_command_media_type_remain_strict(
    client: TestClient, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    url = endpoint(selected["template_version_id"])
    raw = json.dumps(body(destination, selected))
    before = resource_counts(admin_engine, destination)
    response = client.post(
        url,
        content=raw[:-1] + ',"name":"second"}',
        headers={**headers(client, key=uuid4().hex), "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    response = client.post(
        url, content=raw, headers={**headers(client, key=uuid4().hex), "Content-Type": "text/plain"}
    )
    assert response.status_code == 415
    assert resource_counts(admin_engine, destination) == before


def test_identical_retries_survive_recreation_but_cannot_change_version_name_or_operation(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    payload, auth = body(destination, selected), headers(client, key=uuid4().hex)
    url = endpoint(selected["template_version_id"])
    before = resource_counts(admin_engine, destination)
    first = client.post(url, json=payload, headers=auth)
    assert first.status_code == 201, first.text
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as reopened:
        reopened.cookies.update(client.cookies)
        replay = reopened.post(url, json=payload, headers=auth)
        assert replay.status_code == 201 and replay.json() == first.json(), replay.text
        assert replay.headers["etag"] == first.headers["etag"]
        changed = reopened.post(url, json={**payload, "name": "Changed"}, headers=auth)
        assert (
            changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        )
        legacy = version(reopened, number="1.0.0")
        changed = reopened.post(
            endpoint(legacy["template_version_id"]), json=body(destination, legacy), headers=auth
        )
        assert (
            changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        )
        raw = capture(reopened, first.json()["workflow"]["id"])
        imported = reopened.post(import_endpoint(destination), json=import_body(raw), headers=auth)
        assert (
            imported.status_code == 409
            and imported.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        )
    assert_only_new_draft(before, resource_counts(admin_engine, destination))


def test_current_compatibility_is_recomputed_and_missing_code_never_acquires_execution_authority(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    assert selected["compatibility"] == "ready"
    before = resource_counts(admin_engine, destination)
    with api(runtime_engine, runtime_database_url) as unavailable:
        unavailable.cookies.update(client.cookies)
        current = version(unavailable)
        assert current["document_hash"] == selected["document_hash"]
        assert current["compatibility"] == "incompatible"
        assert current["ready_for_report_editor"] is False
        assert "NODE_IMPLEMENTATION_UNAVAILABLE" in {issue["code"] for issue in current["issues"]}
        created = unavailable.post(
            endpoint(selected["template_version_id"]),
            json=body(destination, selected),
            headers=headers(unavailable, key=uuid4().hex),
        )
        assert created.status_code == 201, created.text
        assert created.json()["workflow"]["published_revision"] is None
        definition = created.json()["draft"]["definition"]
        aggregate = next(node for node in definition["nodes"] if node["type"] == "table.aggregate")
        assert aggregate["type_version"] == "1.1.0"
        workflow_id = created.json()["workflow"]["id"]
        validation = unavailable.post(
            f"/api/v1/workflows/{workflow_id}/validate", headers=headers(unavailable)
        )
        assert validation.json()["publishable"] is False
        refused = unavailable.post(
            f"/api/v1/workflows/{workflow_id}/publish",
            headers=headers(unavailable, created.headers["etag"], uuid4().hex),
        )
        assert (
            refused.status_code == 422
            and refused.json()["error"]["code"] == "WORKFLOW_NOT_PUBLISHABLE"
        )
    assert_only_new_draft(before, resource_counts(admin_engine, destination))


def test_role_downgrade_does_not_replay_an_existing_creation(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    selected, destination = version(client), workspace(client)
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as actor:
        identity = sign_in(actor)
        user_id = UUID(str(identity["user_id"]))
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=UUID(destination), user_id=user_id, role="builder"
                )
            )
        auth, payload = headers(actor, key=uuid4().hex), body(destination, selected)
        url = endpoint(selected["template_version_id"])
        assert actor.post(url, json=payload, headers=auth).status_code == 201
        with admin_engine.begin() as connection:
            connection.execute(
                update(Membership)
                .where(Membership.workspace_id == UUID(destination), Membership.user_id == user_id)
                .values(role="viewer")
            )
        before = resource_counts(admin_engine, destination)
        denied = actor.post(url, json=payload, headers=auth)
        assert (
            denied.status_code == 403
            and denied.json()["error"]["code"] == "WORKFLOW_PERMISSION_REQUIRED"
        )
        assert resource_counts(admin_engine, destination) == before
