"""Untrusted portable JSON review/import, authorization and fresh report execution."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, text

from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.operations.repository import OperationsRepository
from conceptflowai.tenancy.models import Membership
from conceptflowai.workflows.documents import canonical_hash
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_identity_api import sign_in
from tests.integration.test_workflow_api import FIXTURE, api, create, headers, patch, workspace
from tests.integration.test_workflow_api import client as client

pytestmark = pytest.mark.integration
MAX_PACKAGE_BYTES = 1_048_576
MAX_IMPORT_BODY_BYTES = 6 * MAX_PACKAGE_BYTES + 4096
RESOURCE_TABLES = (
    "workflows",
    "workflow_drafts",
    "workflow_revisions",
    "runs",
    "run_steps",
    "step_attempts",
    "runtime_outbox",
    "artifacts",
    "artifact_references",
    "schedule_bindings",
    "schedule_occurrences",
    "input_collections",
    "input_items",
    "source_connections",
    "source_import_jobs",
    "delivery_approvals",
    "delivery_standing_authorizations",
    "delivery_effects",
    "delivery_attempts",
    "planning_jobs",
)


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


def endpoint(workspace_id: str, *, preview: bool = False) -> str:
    operation = "workflow-import-preview" if preview else "workflow-imports"
    return f"/api/v1/workspaces/{workspace_id}/{operation}"


def capture(client: TestClient, workflow_id: str) -> str:
    exported = client.get(f"/api/v1/workflows/{workflow_id}/export")
    assert exported.status_code == 200, exported.text
    assert exported.headers["cache-control"] == "no-store"
    package = exported.text
    assert isinstance(package, str)
    return package


def import_body(package: str, *, name: str = "Reviewed imported workflow") -> dict[str, str]:
    return {
        "package_json": package,
        "reviewed_hash": json.loads(package)["document_hash"],
        "name": name,
    }


def resource_counts(engine: Engine, workspace_id: str) -> dict[str, int]:
    # Static table names only, with one snapshot for the complete side-effect census.
    query = "SELECT " + ", ".join(
        f'(SELECT count(*) FROM {table} WHERE workspace_id=:workspace) AS "{table}"'
        for table in RESOURCE_TABLES
    )
    with engine.connect() as connection:
        row = connection.execute(text(query), {"workspace": UUID(workspace_id)}).mappings().one()
    return {name: int(value) for name, value in row.items()}


def assert_only_new_draft(before: dict[str, int], after: dict[str, int]) -> None:
    assert {name: after[name] - before[name] for name in RESOURCE_TABLES} == {
        name: 1 if name in {"workflows", "workflow_drafts"} else 0 for name in RESOURCE_TABLES
    }


def preview(client: TestClient, workspace_id: str, package: str) -> dict[str, Any]:
    response = client.post(
        endpoint(workspace_id, preview=True),
        json={"package_json": package},
        headers=headers(client),
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result: dict[str, Any] = response.json()
    return result


def test_preview_is_read_only_and_import_creates_a_fresh_unpublished_draft(
    client: TestClient, admin_engine: Engine
) -> None:
    workspace_id = workspace(client)
    private_artifact, private_connection = str(uuid4()), "private-account-" + uuid4().hex
    document = json.loads(FIXTURE.read_text())
    document["nodes"][0]["inputs"]["artifact_id"] = {
        "source": "literal",
        "value": private_artifact,
    }
    document["connection_bindings"] = {"mail": private_connection}
    source = client.post(
        f"/api/v1/workspaces/{workspace_id}/workflows",
        json={"name": "Private source", "definition": document},
        headers=headers(client, key=uuid4().hex),
    )
    assert source.status_code == 201, source.text
    source_id = source.json()["workflow"]["id"]
    package = capture(client, source_id)
    assert private_artifact not in package and private_connection not in package
    before = resource_counts(admin_engine, workspace_id)
    reviewed = preview(client, workspace_id, package)
    assert reviewed["document_hash"] == json.loads(package)["document_hash"]
    assert reviewed["node_count"] == 4
    assert reviewed["required_inputs"] and reviewed["warnings"]
    assert type(reviewed["ready_for_report_editor"]) is bool
    assert resource_counts(admin_engine, workspace_id) == before
    imported = client.post(
        endpoint(workspace_id),
        json=import_body(package),
        headers=headers(client, key=uuid4().hex),
    )
    assert imported.status_code == 201, imported.text
    result = imported.json()
    workflow, draft = result["workflow"], result["draft"]
    assert workflow["id"] != source_id and workflow["workspace_id"] == workspace_id
    assert workflow["owner_user_id"] == client.get("/api/v1/auth/session").json()["user_id"]
    assert workflow["published_revision"] is None
    assert draft["definition"]["workflow_id"] == "wf_" + UUID(workflow["id"]).hex
    assert draft["definition"]["revision"] == 0 and draft["execution_hash"] is None
    assert draft["definition"]["connection_bindings"] == {}
    assert private_artifact not in json.dumps(draft["definition"])
    assert private_connection not in json.dumps(draft["definition"])
    assert imported.headers["etag"] == '"' + draft["draft_edit_token"] + '"'
    assert imported.headers["etag"] != source.headers["etag"]
    assert imported.headers["location"] == f"/api/v1/workflows/{workflow['id']}"
    assert client.get(f"/api/v1/workflows/{workflow['id']}/revisions").json() == []
    assert_only_new_draft(before, resource_counts(admin_engine, workspace_id))


@pytest.mark.parametrize(
    "role,status", [("viewer", 403), ("operator", 403), ("builder", 201), ("admin", 201)]
)
def test_preview_and_import_enforce_destination_edit_role(
    client: TestClient,
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
    role: str,
    status: int,
) -> None:
    source_id, _, _ = create(client)
    package = capture(client, source_id)
    workspace_id = workspace(client)
    with api(runtime_engine, runtime_database_url) as actor:
        identity = sign_in(actor)
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=UUID(workspace_id),
                    user_id=UUID(str(identity["user_id"])),
                    role=role,
                )
            )
        before = resource_counts(admin_engine, workspace_id)
        reviewed = actor.post(
            endpoint(workspace_id, preview=True),
            json={"package_json": package},
            headers=headers(actor),
        )
        assert reviewed.status_code == (200 if status == 201 else status), reviewed.text
        response = actor.post(
            endpoint(workspace_id),
            json=import_body(package),
            headers=headers(actor, key=uuid4().hex),
        )
        assert response.status_code == status, response.text
        if status == 201:
            assert response.json()["workflow"]["owner_user_id"] == str(identity["user_id"])
            assert_only_new_draft(before, resource_counts(admin_engine, workspace_id))
        else:
            assert response.json()["error"]["code"] == "WORKFLOW_PERMISSION_REQUIRED"
            assert resource_counts(admin_engine, workspace_id) == before


def test_anonymous_and_foreign_destination_requests_cannot_import(
    client: TestClient,
    runtime_engine: Engine,
    runtime_database_url: str,
    admin_engine: Engine,
) -> None:
    source_id, _, _ = create(client)
    package = capture(client, source_id)
    workspace_id = workspace(client)
    before = resource_counts(admin_engine, workspace_id)
    with api(runtime_engine, runtime_database_url) as outsider:
        for is_preview in (True, False):
            body = {"package_json": package} if is_preview else import_body(package)
            response = outsider.post(endpoint(workspace_id, preview=is_preview), json=body)
            assert response.status_code == 401
        sign_in(outsider)
        for is_preview in (True, False):
            body = {"package_json": package} if is_preview else import_body(package)
            response = outsider.post(
                endpoint(workspace_id, preview=is_preview),
                json=body,
                headers=headers(outsider, key=uuid4().hex),
            )
            assert response.status_code == 404, response.text
            assert response.json()["error"]["code"] == "WORKFLOW_NOT_FOUND"
    assert resource_counts(admin_engine, workspace_id) == before


def test_preview_and_import_require_origin_csrf_and_import_idempotency(client: TestClient) -> None:
    source_id, _, _ = create(client)
    package = capture(client, source_id)
    workspace_id = workspace(client)
    for is_preview in (True, False):
        body = {"package_json": package} if is_preview else import_body(package)
        valid = headers(client, key=uuid4().hex)
        for invalid in (
            {},
            {**valid, "Origin": "https://foreign.example"},
            {"Origin": valid["Origin"]},
        ):
            response = client.post(
                endpoint(workspace_id, preview=is_preview), json=body, headers=invalid
            )
            assert response.status_code == 403, response.text
    missing_key = client.post(
        endpoint(workspace_id), json=import_body(package), headers=headers(client)
    )
    assert missing_key.status_code == 422
    assert missing_key.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


def test_fenced_workspace_rejects_preview_import_and_previous_idempotency_key(
    client: TestClient, runtime_engine: Engine, admin_engine: Engine
) -> None:
    source_id, _, _ = create(client)
    package = capture(client, source_id)
    workspace_id = workspace(client)
    body, auth = import_body(package), headers(client, key=uuid4().hex)
    initial = client.post(endpoint(workspace_id), json=body, headers=auth)
    assert initial.status_code == 201, initial.text
    user_id = UUID(client.get("/api/v1/auth/session").json()["user_id"])
    operations = OperationsRepository(runtime_engine)
    plan = operations.plan(user_id, UUID(workspace_id))
    operations.request(
        user_id, UUID(workspace_id), plan.lifecycle_version, plan.plan_hash, uuid4().hex, "a" * 64
    )
    before = resource_counts(admin_engine, workspace_id)
    for is_preview in (True, False):
        response = client.post(
            endpoint(workspace_id, preview=is_preview),
            json={"package_json": package} if is_preview else body,
            headers=auth,
        )
        assert response.status_code == 404, response.text
    assert resource_counts(admin_engine, workspace_id) == before


@pytest.mark.parametrize("failure", ["duplicate", "nested_duplicate", "nan", "overflow", "hash"])
def test_raw_package_rejects_duplicate_keys_nonfinite_values_and_hash_mismatch(
    client: TestClient, admin_engine: Engine, failure: str
) -> None:
    source_id, _, _ = create(client)
    package = capture(client, source_id)
    document = json.loads(package)
    raw = json.dumps(document, separators=(",", ":"))
    if failure == "duplicate":
        raw = raw[:-1] + ',"document_hash":' + json.dumps(document["document_hash"]) + "}"
    elif failure == "nested_duplicate":
        assert '"revision":0' in raw
        raw = raw.replace('"revision":0', '"revision":0,"revision":0', 1)
    elif failure == "nan":
        document["definition"]["policy"]["max_ai_tokens"] = float("nan")
        raw = json.dumps(document)
    elif failure == "overflow":
        assert '"max_ai_tokens":0' in raw
        raw = raw.replace('"max_ai_tokens":0', '"max_ai_tokens":1e999', 1)
    else:
        document["document_hash"] = "f" * 64
        raw = json.dumps(document)
    workspace_id = workspace(client)
    before = resource_counts(admin_engine, workspace_id)
    for is_preview in (True, False):
        body = (
            {"package_json": raw}
            if is_preview
            else {
                "package_json": raw,
                "reviewed_hash": json.loads(package)["document_hash"],
                "name": "Invalid import",
            }
        )
        response = client.post(
            endpoint(workspace_id, preview=is_preview),
            json=body,
            headers=headers(client, key=uuid4().hex),
        )
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == (
            "IMPORT_HASH_INVALID" if failure == "hash" else "IMPORT_PACKAGE_INVALID"
        )
    assert resource_counts(admin_engine, workspace_id) == before


@pytest.mark.parametrize("multibyte", [False, True])
def test_package_size_limit_measures_utf8_before_parsing(
    client: TestClient, admin_engine: Engine, multibyte: bool
) -> None:
    package = (
        json.dumps({"padding": "💼" * (MAX_PACKAGE_BYTES // 4 + 1)}, ensure_ascii=False)
        if multibyte
        else " " * (MAX_PACKAGE_BYTES + 1)
    )
    assert len(package.encode()) > MAX_PACKAGE_BYTES
    if multibyte:
        assert len(package) < MAX_PACKAGE_BYTES
    workspace_id = workspace(client)
    before = resource_counts(admin_engine, workspace_id)
    for is_preview in (True, False):
        body = (
            {"package_json": package}
            if is_preview
            else {
                "package_json": package,
                "reviewed_hash": "0" * 64,
                "name": "Oversized import",
            }
        )
        response = client.post(
            endpoint(workspace_id, preview=is_preview),
            json=body,
            headers=headers(client, key=uuid4().hex),
        )
        assert response.status_code == 413, response.text
        assert response.json()["error"]["code"] == "IMPORT_PACKAGE_TOO_LARGE"
    assert resource_counts(admin_engine, workspace_id) == before


def test_wrapper_json_and_stream_limits_remain_strict(client: TestClient) -> None:
    workspace_id = workspace(client)
    for is_preview in (True, False):
        url = endpoint(workspace_id, preview=is_preview)
        auth = {**headers(client, key=uuid4().hex), "Content-Type": "application/json"}
        duplicate = client.post(
            url, content='{"package_json":"{}","package_json":"{}"}', headers=auth
        )
        assert duplicate.status_code == 422
        assert duplicate.json()["error"]["code"] == "WORKFLOW_COMMAND_INVALID"
        too_large = client.post(url, content=b" " * (MAX_IMPORT_BODY_BYTES + 1), headers=auth)
        assert too_large.status_code == 413
        assert too_large.json()["error"]["code"] == "REQUEST_TOO_LARGE"


def test_review_hash_and_changed_idempotency_body_cannot_redirect_captured_import(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    source_id, source_token, _ = create(client)
    captured = capture(client, source_id)
    workspace_id = workspace(client)
    reviewed = preview(client, workspace_id, captured)
    wrong = import_body(captured)
    wrong["reviewed_hash"] = "0" * 64
    before = resource_counts(admin_engine, workspace_id)
    rejected = client.post(
        endpoint(workspace_id), json=wrong, headers=headers(client, key=uuid4().hex)
    )
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "IMPORT_REVIEW_CHANGED"
    assert resource_counts(admin_engine, workspace_id) == before
    body = import_body(captured, name="Captured duplicate")
    body["reviewed_hash"] = reviewed["document_hash"]
    auth = headers(client, key=uuid4().hex)
    first = client.post(endpoint(workspace_id), json=body, headers=auth)
    assert first.status_code == 201, first.text
    edited = patch(
        client, source_id, source_token, [{"op": "set_metadata", "name": "Later source"}]
    )
    assert edited.status_code == 200, edited.text
    assert capture(client, source_id) != captured
    with api(runtime_engine, runtime_database_url) as reopened:
        reopened.cookies.update(client.cookies)
        replay = reopened.post(endpoint(workspace_id), json=body, headers=auth)
        assert replay.status_code == 201 and replay.json() == first.json(), replay.text
        assert replay.headers["etag"] == first.headers["etag"]
        changed = reopened.post(
            endpoint(workspace_id), json={**body, "name": "Changed duplicate"}, headers=auth
        )
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert_only_new_draft(before, resource_counts(admin_engine, workspace_id))


@pytest.mark.parametrize(
    "bounds,ready",
    [
        ({"minLength": 1000, "maxLength": 2000}, False),
        ({"maxLength": 35}, False),
        ({"maxLength": 36}, True),
    ],
)
def test_persisted_input_bounds_control_preview_editor_readiness_without_weakening_import(
    client: TestClient,
    runtime_engine: Engine,
    runtime_database_url: str,
    bounds: dict[str, int],
    ready: bool,
) -> None:
    document = json.loads(FIXTURE.read_text())
    document["input_schema"]["properties"]["sales_file"].update(bounds)
    workspace_id = workspace(client)
    source = client.post(
        f"/api/v1/workspaces/{workspace_id}/workflows",
        json={"name": "Input constraints", "definition": document},
        headers=headers(client, key=uuid4().hex),
    )
    assert source.status_code == 201, source.text
    captured = capture(client, source.json()["workflow"]["id"])
    envelope = json.loads(captured)
    assert envelope["document_hash"] == canonical_hash(
        {name: value for name, value in envelope.items() if name != "document_hash"}
    )
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as installed:
        installed.cookies.update(client.cookies)
        reviewed = preview(installed, workspace_id, captured)
        assert reviewed["ready_for_report_editor"] is ready
        imported = installed.post(
            endpoint(workspace_id),
            json=import_body(captured),
            headers=headers(installed, key=uuid4().hex),
        )
        assert imported.status_code == 201, imported.text
        imported_id = imported.json()["workflow"]["id"]
        saved = installed.get(f"/api/v1/workflows/{imported_id}/draft")
        assert saved.status_code == 200, saved.text
        actual = saved.json()["definition"]["input_schema"]["properties"]["sales_file"]
        assert actual == document["input_schema"]["properties"]["sales_file"]
