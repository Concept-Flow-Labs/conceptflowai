"""Real PostgreSQL acceptance for private drafts, guarded publication and exports."""

import copy
import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, insert, select, update

from conceptflowai.api.app import create_app
from conceptflowai.artifacts.models import Artifact
from conceptflowai.artifacts.repository import ArtifactRepository
from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.tenancy.models import Membership
from conceptflowai.workflows.documents import InstalledImplementation
from conceptflowai.workflows.models import WorkflowRevision
from conceptflowai.workflows.validation import node_manifests, validate_workflow
from tests.integration.test_identity_api import Limiter, Provider, sign_in

pytestmark = pytest.mark.integration
ORIGIN = "https://localhost:8000"
FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/workflow-schema/fixtures/sales-report.valid.json"
)


def registry() -> dict[tuple[str, str], InstalledImplementation]:
    # These digests identify synthetic test implementations, not installed report
    # nodes. No HTTP/environment parameter can install this registry.
    return {
        key: InstalledImplementation(
            hashlib.sha256(("test-only:" + key[0]).encode()).hexdigest(),
            {"template:sales_digest_v1": hashlib.sha256(b"test-only-template").hexdigest()}
            if key[0] == "report.render_pdf"
            else {},
        )
        for key in node_manifests()
    }


def api(
    engine: Engine,
    url: str,
    *,
    installed: bool = False,
    runtime_kernel: ExecutionKernel | None = None,
) -> TestClient:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(url),
        redis_url=SecretStr("redis://localhost:56379/0"),
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
    )
    return TestClient(
        create_app(
            settings,
            database_engine=engine,
            identity_provider=Provider(),
            login_limiter=Limiter(),
            workflow_implementations=registry() if installed else None,
            runtime_kernel=runtime_kernel,
        ),
        base_url=ORIGIN,
    )


@pytest.fixture
def client(runtime_engine: Engine, runtime_database_url: str) -> Iterator[TestClient]:
    with api(runtime_engine, runtime_database_url) as result:
        sign_in(result)
        yield result


def workspace(client: TestClient) -> str:
    return str(client.get("/api/v1/workspaces").json()[0]["id"])


def headers(client: TestClient, token: str | None = None, key: str | None = None) -> dict[str, str]:
    result = {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.get("/api/v1/auth/session").json()["csrf_token"],
    }
    if token is not None:
        result["If-Match"] = token
    if key is not None:
        result["Idempotency-Key"] = key
    return result


def create(client: TestClient, *, golden: bool = True) -> tuple[str, str, dict[str, Any]]:
    payload: dict[str, Any] = {"name": "Report", "description": "Synthetic workflow"}
    if golden:
        payload["definition"] = json.loads(FIXTURE.read_text())
    response = client.post(
        f"/api/v1/workspaces/{workspace(client)}/workflows",
        json=payload,
        headers=headers(client, key=uuid4().hex),
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    return result["workflow"]["id"], response.headers["etag"], result


def patch(client: TestClient, workflow: str, token: str, operations: list[dict[str, Any]]) -> Any:
    return client.patch(
        f"/api/v1/workflows/{workflow}/draft",
        json={"operations": operations},
        headers=headers(client, token),
    )


def test_empty_create_idempotency_and_application_recreation(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str
) -> None:
    endpoint = f"/api/v1/workspaces/{workspace(client)}/workflows"
    auth = headers(client, key=uuid4().hex)
    response = client.post(endpoint, json={"name": "Empty"}, headers=auth)
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["draft"]["valid"] is False
    assert payload["draft"]["definition"]["nodes"] == []
    assert (
        payload["draft"]["definition"]["workflow_id"] == "wf_" + UUID(payload["workflow"]["id"]).hex
    )
    assert response.headers["etag"] == '"' + payload["draft"]["draft_edit_token"] + '"'
    replay = client.post(endpoint, json={"name": "Empty"}, headers=auth)
    assert (
        replay.status_code == 201 and replay.json()["workflow"]["id"] == payload["workflow"]["id"]
    )
    assert client.post(endpoint, json={"name": "Changed"}, headers=auth).status_code == 409
    with api(runtime_engine, runtime_database_url) as recreated:
        recreated.cookies.update(client.cookies)
        stored = recreated.get(response.headers["location"] + "/draft")
        assert stored.status_code == 200 and stored.json() == payload["draft"]


def test_atomic_domain_edits_stale_tokens_and_incomplete_drafts(client: TestClient) -> None:
    workflow, token, _ = create(client)
    response = patch(
        client,
        workflow,
        token,
        [{"op": "update_node_config", "node_id": "parse", "changes": {"max_rows": 0}}],
    )
    assert response.status_code == 200 and response.json()["valid"] is False
    assert response.headers["etag"] != token
    assert response.json()["impact_summary"]
    assert (
        patch(client, workflow, token, [{"op": "set_metadata", "name": "Stale"}]).status_code == 409
    )
    current = response.headers["etag"]
    failed = patch(
        client,
        workflow,
        current,
        [
            {"op": "set_metadata", "name": "Must roll back"},
            {"op": "update_node_config", "node_id": "missing", "changes": {}},
        ],
    )
    assert failed.status_code == 409
    after = client.get(f"/api/v1/workflows/{workflow}/draft")
    assert after.headers["etag"] == current
    assert after.json()["definition"]["name"] == "Report"
    assert client.get(f"/api/v1/workflows/{workflow}").json()["name"] == "Report"


def test_registered_node_version_upgrade_preserves_draft_and_exact_edit_token(
    client: TestClient,
) -> None:
    workflow, token, original = create(client)
    before = original["draft"]["definition"]
    changes = {
        "group_by": [],
        "metrics": [{"column": "revenue", "operation": "count_nonempty", "output": "count"}],
    }
    response = patch(
        client,
        workflow,
        token,
        [
            {"op": "set_node_version", "node_id": "aggregate", "type_version": "1.1.0"},
            {"op": "update_node_config", "node_id": "aggregate", "changes": changes},
        ],
    )
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True
    expected = copy.deepcopy(before)
    expected["nodes"][1]["type_version"] = "1.1.0"
    expected["nodes"][1]["config"].update(changes)
    assert response.json()["definition"] == expected
    current = response.headers["etag"]
    assert current != token
    assert client.get(f"/api/v1/workflows/{workflow}/draft").json()["definition"] == expected
    stale = patch(
        client,
        workflow,
        token,
        [{"op": "set_node_version", "node_id": "aggregate", "type_version": "1.0.0"}],
    )
    assert stale.status_code == 409
    assert client.get(f"/api/v1/workflows/{workflow}/draft").headers["etag"] == current
    restored = patch(
        client,
        workflow,
        current,
        [
            {"op": "set_node_version", "node_id": "aggregate", "type_version": "1.0.0"},
            {
                "op": "update_node_config",
                "node_id": "aggregate",
                "changes": before["nodes"][1]["config"],
            },
        ],
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["valid"] is True
    assert restored.json()["definition"] == before


@pytest.mark.parametrize(
    "node_id,type_version,status,code",
    [
        ("aggregate", "9.9.9", 422, "UNSUPPORTED_NODE_VERSION"),
        ("parse", "1.1.0", 422, "UNSUPPORTED_NODE_VERSION"),
        ("missing", "1.1.0", 409, "UNKNOWN_NODE"),
    ],
)
def test_unregistered_node_version_rejects_atomic_http_batch_without_consuming_token(
    client: TestClient, node_id: str, type_version: str, status: int, code: str
) -> None:
    workflow, token, original = create(client)
    response = patch(
        client,
        workflow,
        token,
        [
            {"op": "set_metadata", "name": "Must roll back"},
            {"op": "set_node_version", "node_id": node_id, "type_version": type_version},
        ],
    )
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    saved = client.get(f"/api/v1/workflows/{workflow}/draft")
    assert saved.headers["etag"] == token
    assert saved.json()["definition"] == original["draft"]["definition"]
    assert client.get(f"/api/v1/workflows/{workflow}").json()["name"] == "Report"


@pytest.mark.parametrize("value", [None, "*", 'W/"token"', '"a", "b"', "unquoted"])
def test_requires_exact_strong_if_match(client: TestClient, value: str | None) -> None:
    workflow, _, _ = create(client)
    response = patch(client, workflow, value or "", [{"op": "set_metadata", "name": "Changed"}])
    assert response.status_code == 422
    missing = client.patch(
        f"/api/v1/workflows/{workflow}/draft",
        json={"operations": [{"op": "set_metadata", "name": "Changed"}]},
        headers=headers(client),
    )
    assert missing.status_code == 428


def test_contract_only_nodes_validate_but_cannot_publish(
    client: TestClient, admin_engine: Engine
) -> None:
    workflow, token, _ = create(client)
    response = client.post(f"/api/v1/workflows/{workflow}/validate", headers=headers(client))
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True and response.json()["publishable"] is False
    assert {issue["code"] for issue in response.json()["issues"]} == {
        "NODE_IMPLEMENTATION_UNAVAILABLE"
    }
    rejected = client.post(
        f"/api/v1/workflows/{workflow}/publish", headers=headers(client, token, uuid4().hex)
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"]["code"] == "WORKFLOW_NOT_PUBLISHABLE"
    assert client.get(f"/api/v1/workflows/{workflow}/draft").headers["etag"] == token
    assert client.get(f"/api/v1/workflows/{workflow}/revisions").json() == []
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(WorkflowRevision.id).where(WorkflowRevision.workflow_id == UUID(workflow))
            )
            is None
        )


def test_publication_snapshot_idempotency_history_and_metadata_hashes(
    runtime_engine: Engine, runtime_database_url: str
) -> None:
    with api(runtime_engine, runtime_database_url, installed=True) as client:
        sign_in(client)
        workflow, token, _ = create(client)
        endpoint = f"/api/v1/workflows/{workflow}/publish"
        auth = headers(client, token, uuid4().hex)
        response = client.post(endpoint, headers=auth)
        assert response.status_code == 201, response.text
        first = response.json()
        assert first["revision"] == 1 and first["definition"]["revision"] == 1
        assert len(first["execution_hash"]) == 64 and len(first["pinned_dependencies"]) == 4
        assert first["execution_available"] is False
        assert client.post(endpoint, headers=auth).json() == first
        current = client.get(f"/api/v1/workflows/{workflow}/draft")
        assert current.headers["etag"] != token and current.json()["definition"]["revision"] == 0
        edited = patch(
            client, workflow, current.headers["etag"], [{"op": "set_metadata", "name": "Renamed"}]
        )
        assert edited.status_code == 200
        second = client.post(endpoint, headers=headers(client, edited.headers["etag"], uuid4().hex))
        assert second.status_code == 201, second.text
        assert second.json()["revision"] == 2
        assert second.json()["execution_hash"] == first["execution_hash"]
        assert client.get(response.headers["location"]).json() == first
        assert (
            client.get(f"/api/v1/workflows/{workflow}/revisions?limit=1").json()[0]["revision"] == 2
        )
        assert client.get(f"/api/v1/workflows/{workflow}/revisions?before=2").json() == [first]
        assert client.get(f"/api/v1/workflows/{workflow}").json()["published_revision"] == 2
        changed_key = dict(auth, **{"If-Match": edited.headers["etag"]})
        assert client.post(endpoint, headers=changed_key).status_code == 409


def test_persisted_revision_availability_tracks_current_missing_and_stale_implementations(
    runtime_engine: Engine,
    runtime_database_url: str,
) -> None:
    from conceptflowai.nodes.registry import installed_kernel
    from tests.integration.runtime_fixture import kernel

    with api(runtime_engine, runtime_database_url, runtime_kernel=kernel()) as client:
        sign_in(client)
        workflow, token, _ = create(client)
        response = client.post(
            f"/api/v1/workflows/{workflow}/publish", headers=headers(client, token, uuid4().hex)
        )
        assert response.status_code == 201, response.text
        published = response.json()
        assert published["execution_available"] is True
        assert client.get(response.headers["location"]).json()["execution_available"] is True
        assert (
            client.get(f"/api/v1/workflows/{workflow}/revisions").json()[0]["execution_available"]
            is True
        )
        cookies = client.cookies
    for unavailable in (ExecutionKernel(), installed_kernel()):
        # The real installed registry differs from the synthetic publication's
        # valid old implementation pins; neither missing nor changed code is usable.
        with api(runtime_engine, runtime_database_url, runtime_kernel=unavailable) as reopened:
            reopened.cookies.update(cookies)
            detail = reopened.get(f"/api/v1/workflows/{workflow}/revisions/1")
            history = reopened.get(f"/api/v1/workflows/{workflow}/revisions")
            assert detail.status_code == history.status_code == 200
            assert detail.json()["execution_available"] is False
            assert history.json()[0]["execution_available"] is False
            assert detail.json()["execution_hash"] == published["execution_hash"]


@pytest.mark.parametrize("suffix", ["", "/draft", "/revisions", "/revisions/1", "/export"])
def test_foreign_workflow_ids_are_hidden(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, suffix: str
) -> None:
    workflow, _, _ = create(client)
    with api(runtime_engine, runtime_database_url) as outsider:
        sign_in(outsider)
        assert outsider.get(f"/api/v1/workflows/{workflow}" + suffix).status_code == 404
        assert (
            outsider.post(
                f"/api/v1/workflows/{workflow}/validate", headers=headers(outsider)
            ).status_code
            == 404
        )
        assert outsider.get(f"/api/v1/workspaces/{workspace(client)}/workflows").status_code == 404


def test_viewer_reads_but_cannot_edit_publish_or_create(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    workflow, token, _ = create(client)
    with api(runtime_engine, runtime_database_url) as viewer:
        identity = sign_in(viewer)
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=UUID(workspace(client)),
                    user_id=UUID(str(identity["user_id"])),
                    role="viewer",
                )
            )
        assert viewer.get(f"/api/v1/workflows/{workflow}/draft").status_code == 200
        assert (
            patch(
                viewer, workflow, token, [{"op": "set_metadata", "name": "Forbidden"}]
            ).status_code
            == 403
        )
        assert (
            viewer.post(
                f"/api/v1/workflows/{workflow}/publish", headers=headers(viewer, token, uuid4().hex)
            ).status_code
            == 403
        )
        assert (
            viewer.post(
                f"/api/v1/workspaces/{workspace(client)}/workflows",
                json={"name": "Forbidden"},
                headers=headers(viewer, key=uuid4().hex),
            ).status_code
            == 403
        )


def test_literal_artifact_reference_requires_owner_workspace_ready_and_expiry(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    with api(runtime_engine, runtime_database_url, installed=True) as trusted:
        trusted.cookies.update(client.cookies)
        user_id = UUID(trusted.get("/api/v1/auth/session").json()["user_id"])
        workspace_id = UUID(workspace(trusted))
        artifact = ArtifactRepository(runtime_engine).reserve(
            user_id,
            workspace_id,
            "fixture.csv",
            "text/csv",
            4,
            "1" * 64,
            uuid4().hex,
            "2" * 64,
            900,
            86400,
        )
        workflow, token, _ = create(trusted)
        edited = patch(
            trusted,
            workflow,
            token,
            [
                {
                    "op": "set_binding",
                    "node_id": "parse",
                    "input_name": "artifact_id",
                    "binding": {"source": "literal", "value": str(artifact.id)},
                }
            ],
        )
        assert edited.status_code == 200
        token = edited.headers["etag"]
        check = trusted.post(f"/api/v1/workflows/{workflow}/validate", headers=headers(trusted))
        assert {issue["code"] for issue in check.json()["issues"]} == {
            "ARTIFACT_REFERENCE_NOT_READY"
        }
        with admin_engine.begin() as connection:
            connection.execute(
                update(Artifact)
                .where(Artifact.id == artifact.id)
                .values(
                    state="READY",
                    object_version_id=str(uuid4()),
                    verified_sha256="1" * 64,
                    verified_size_bytes=4,
                    preview={},
                    scan_policy="csv-structural-v1",
                )
            )
        assert (
            trusted.post(f"/api/v1/workflows/{workflow}/validate", headers=headers(trusted)).json()[
                "publishable"
            ]
            is True
        )
        with admin_engine.begin() as connection:
            connection.execute(
                update(Artifact)
                .where(Artifact.id == artifact.id)
                .values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1),
                    upload_expires_at=datetime.now(UTC) - timedelta(seconds=2),
                )
            )
        denied = trusted.post(
            f"/api/v1/workflows/{workflow}/publish", headers=headers(trusted, token, uuid4().hex)
        )
        assert denied.status_code == 422
        assert denied.json()["error"]["issues"][0]["code"] == "ARTIFACT_REFERENCE_NOT_READY"
        edited = patch(
            trusted,
            workflow,
            token,
            [
                {
                    "op": "set_binding",
                    "node_id": "parse",
                    "input_name": "artifact_id",
                    "binding": {"source": "literal", "value": str(uuid4())},
                }
            ],
        )
        missing = trusted.post(f"/api/v1/workflows/{workflow}/validate", headers=headers(trusted))
        assert missing.json()["issues"][0]["code"] == "ARTIFACT_REFERENCE_UNAVAILABLE"


def test_exports_remove_private_literals_provenance_and_schema_samples(client: TestClient) -> None:
    workflow, token, created = create(client)
    source = copy.deepcopy(created["draft"]["definition"]["input_schema"])
    source["properties"]["sales_file"]["const"] = "private-sample-data"
    edited = patch(
        client,
        workflow,
        token,
        [
            {"op": "set_input_schema", "schema": source},
            {
                "op": "set_binding",
                "node_id": "parse",
                "input_name": "artifact_id",
                "binding": {"source": "literal", "value": str(uuid4())},
            },
            {"op": "set_layout", "ui": {"private_notes": "private-layout-data"}},
        ],
    )
    assert edited.status_code == 200
    response = client.get(f"/api/v1/workflows/{workflow}/export")
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"].startswith("attachment;")
    package = response.json()
    assert package["compatibility"]["activation_allowed"] is False
    assert package["compatibility"]["unresolved_literal_bindings"]
    for private in [
        workflow,
        workspace(client),
        "private-sample-data",
        "private-layout-data",
        edited.json()["draft_edit_token"],
    ]:
        assert private not in response.text
    assert validate_workflow(package["definition"]).valid


@pytest.mark.parametrize(
    "payload",
    [
        {"operations": [{"op": "replace", "path": "/workspace_id", "value": "malicious"}]},
        {
            "operations": [
                {
                    "op": "update_node_config",
                    "node_id": "parse",
                    "changes": {"apiKey": "private-secret-value"},
                }
            ]
        },
        {
            "operations": [
                {
                    "op": "set_metadata",
                    "description": "https://localhost/file?X-Amz-Signature=private-secret-value",
                }
            ]
        },
    ],
)
def test_unsafe_edits_are_safe_errors_and_leave_token_unchanged(
    client: TestClient, payload: dict[str, Any]
) -> None:
    workflow, token, _ = create(client)
    response = client.patch(
        f"/api/v1/workflows/{workflow}/draft", json=payload, headers=headers(client, token)
    )
    assert response.status_code == 422
    assert "private-secret-value" not in response.text
    assert client.get(f"/api/v1/workflows/{workflow}/draft").headers["etag"] == token


def test_csrf_body_bounds_duplicate_json_and_default_admission(client: TestClient) -> None:
    endpoint = f"/api/v1/workspaces/{workspace(client)}/workflows"
    auth = headers(client, key=uuid4().hex)
    assert (
        client.post(
            endpoint, json={"name": "No CSRF"}, headers={"Idempotency-Key": uuid4().hex}
        ).status_code
        == 403
    )
    assert (
        client.post(
            endpoint,
            content=b"x" * 1_114_113,
            headers=dict(auth, **{"Content-Type": "application/json"}),
        ).status_code
        == 413
    )
    for body in [b'{"name":"one","name":"two"}', b'{"name":"x","definition":NaN}']:
        assert (
            client.post(
                endpoint, content=body, headers=dict(auth, **{"Content-Type": "application/json"})
            ).status_code
            == 422
        )
    response = client.post(endpoint, json={"name": "Bearer private-secret-value"}, headers=auth)
    assert response.status_code == 422 and "private-secret-value" not in response.text


def test_workflow_openapi_body_references_and_capabilities(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    route = schema["paths"]["/api/v1/workflows/{workflow_id}/draft"]["patch"]
    assert "SessionCookie" in route["security"][0]
    assert {"If-Match", "Origin", "X-CSRF-Token"} <= {item["name"] for item in route["parameters"]}
    body = route["requestBody"]["content"]["application/json"]["schema"]
    assert "$ref" not in json.dumps(body)
    assert "operations" in body["properties"]
    capabilities = client.get("/api/v1/capabilities").json()
    assert capabilities["features"]["workflow_persistence"] is True
    assert capabilities["features"]["execution"] is True
    assert capabilities["executable_node_types"] == [
        "data.map_fields",
        "logic.if",
        "logic.join",
        "logic.match",
        "logic.merge",
    ]


def test_private_artifact_ids_never_authorize_cross_owner_or_cross_workspace(
    runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    with (
        api(runtime_engine, runtime_database_url, installed=True) as alice,
        api(runtime_engine, runtime_database_url, installed=True) as bob,
    ):
        first, second = sign_in(alice), sign_in(bob)
        alice_id, bob_id = UUID(str(first["user_id"])), UUID(str(second["user_id"]))
        alice_space, bob_space = UUID(workspace(alice)), UUID(workspace(bob))
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership),
                [
                    {"workspace_id": alice_space, "user_id": bob_id, "role": "builder"},
                    {"workspace_id": bob_space, "user_id": alice_id, "role": "builder"},
                ],
            )
        repository = ArtifactRepository(runtime_engine)
        foreign_owner = repository.reserve(
            bob_id,
            alice_space,
            "private.csv",
            "text/csv",
            4,
            "1" * 64,
            uuid4().hex,
            "2" * 64,
            900,
            86400,
        )
        foreign_space = repository.reserve(
            alice_id,
            bob_space,
            "other.csv",
            "text/csv",
            4,
            "1" * 64,
            uuid4().hex,
            "2" * 64,
            900,
            86400,
        )
        workflow, token, _ = create(alice)
        for artifact in (foreign_owner, foreign_space):
            edited = patch(
                alice,
                workflow,
                token,
                [
                    {
                        "op": "set_binding",
                        "node_id": "parse",
                        "input_name": "artifact_id",
                        "binding": {"source": "literal", "value": str(artifact.id)},
                    }
                ],
            )
            assert edited.status_code == 200
            token = edited.headers["etag"]
            response = alice.post(
                f"/api/v1/workflows/{workflow}/publish", headers=headers(alice, token, uuid4().hex)
            )
            assert response.status_code == 422
            assert response.json()["error"]["issues"][0]["code"] == "ARTIFACT_REFERENCE_UNAVAILABLE"
            assert str(artifact.id) not in response.text
            assert alice.get(f"/api/v1/workflows/{workflow}/revisions").json() == []


@pytest.mark.parametrize(
    "body",
    [
        b'{"name":"x","definition":{"value":1e999}}',
        b'{"name":"\\ud800"}',
        b'{"name":"x\\u0000"}',
        b'{"name":"x","definition":{"\\u0000":"bad"}}',
    ],
)
def test_nonfinite_and_database_incompatible_json_return_safe_errors(
    client: TestClient, body: bytes
) -> None:
    response = client.post(
        f"/api/v1/workspaces/{workspace(client)}/workflows",
        content=body,
        headers=dict(headers(client, key=uuid4().hex), **{"Content-Type": "application/json"}),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "WORKFLOW_COMMAND_INVALID"


def test_duplicate_if_match_headers_are_rejected(client: TestClient) -> None:
    workflow, token, _ = create(client)
    auth = list(headers(client).items()) + [("If-Match", token), ("If-Match", token)]
    response = client.patch(
        f"/api/v1/workflows/{workflow}/draft",
        json={"operations": [{"op": "set_metadata", "name": "Changed"}]},
        headers=auth,
    )
    assert response.status_code == 422
    assert client.get(f"/api/v1/workflows/{workflow}/draft").headers["etag"] == token
