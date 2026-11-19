"""Durable API -> worker -> reviewed draft acceptance, without a real model key."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url

from conceptflowai.api.app import create_app
from conceptflowai.config import PlanningWorkerSettings, Settings
from conceptflowai.db import create_database_engine
from conceptflowai.planning.provider_types import (
    CancelCheck,
    DeltaCallback,
    ModelReply,
    ModelRequest,
    ProviderCapabilities,
    ProviderError,
    Usage,
)
from conceptflowai.planning.repository import PlanningJobs, PlanningRepository
from conceptflowai.planning.worker import PlanningWorker
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_identity_api import Limiter, Provider, sign_in
from tests.integration.test_workflow_api import headers, workspace
from tests.unit.test_planning_domain import definition, response

pytestmark = pytest.mark.integration
ORIGIN = "https://localhost:8000"


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    # Workers claim globally: each acceptance case needs its own queue/database.
    with disposable_identity_database() as database:
        yield database


@pytest.fixture
def client(identity_database: IdentityDatabase) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(identity_database.database_url),
        redis_url=SecretStr("redis://localhost:56379/0"),
        app_public_origin=ORIGIN,
        api_public_origin=ORIGIN,
        artifacts_enabled=True,
        report_nodes_enabled=True,
        object_store_endpoint="http://localhost:9000",
        object_store_bucket="synthetic-planning",
        object_store_access_key=SecretStr("synthetic"),
        object_store_secret_key=SecretStr("synthetic"),
        planning_enabled=True,
        openai_api_key=SecretStr("synthetic-key"),
    )
    with TestClient(
        create_app(
            settings,
            database_engine=identity_database.runtime_engine,
            identity_provider=Provider(),
            login_limiter=Limiter(),
        ),
        base_url=ORIGIN,
    ) as result:
        sign_in(result)
        yield result


class Model:
    capabilities = ProviderCapabilities(native_streaming=True)

    def __init__(self, replies: list[dict[str, Any] | str | ProviderError]) -> None:
        self.replies, self.calls = replies, 0

    def generate(
        self, request: ModelRequest, *, cancelled: CancelCheck | None = None
    ) -> ModelReply:
        self.calls += 1
        value = self.replies.pop(0)
        if isinstance(value, ProviderError):
            raise value
        return ModelReply(
            json.dumps(value) if isinstance(value, dict) else value,
            Usage(100, 50, 150),
            "synthetic-snapshot",
            "synthetic-request-id",
        )

    def stream(
        self,
        request: ModelRequest,
        *,
        on_delta: DeltaCallback,
        cancelled: CancelCheck | None = None,
    ) -> ModelReply:
        raise AssertionError("Planning jobs do not stream unvalidated proposals")


def process(
    database: IdentityDatabase,
    model: Model,
    count: int = 1,
    *,
    denied_workspace: UUID | None = None,
) -> None:
    url = make_url(database.database_url).set(
        username="conceptflowai_planning_worker", password="conceptflowai-planning-worker-local"
    )
    engine = create_database_engine(url.render_as_string(hide_password=False))
    settings = PlanningWorkerSettings(
        _env_file=None,
        planning_database_url=SecretStr(url.render_as_string(hide_password=False)),
        planning_enabled=True,
        openai_api_key=SecretStr("synthetic-key"),
        planning_external_workspace_denylist=(denied_workspace,) if denied_workspace else (),
    )
    try:
        worker = PlanningWorker(settings, PlanningJobs(engine), provider_factory=lambda _: model)
        for index in range(count):
            if index:
                with database.admin_engine.begin() as connection:
                    connection.execute(
                        text(
                            "UPDATE planning_jobs SET available_at=clock_timestamp() "
                            "WHERE state='QUEUED'"
                        )
                    )
            assert worker.once()
    finally:
        engine.dispose()


def submit(client: TestClient, **changes: Any) -> Any:
    return client.post(
        f"/api/v1/workspaces/{workspace(client)}/planning/jobs",
        json={
            "provider": "openai",
            "model": "gpt-6-luna",
            "prompt": "Total revenue by region from region, product, revenue CSV columns.",
            "allow_external_processing": True,
            **changes,
        },
        headers=headers(client, key=uuid4().hex),
    )


def test_real_durable_planning_review_apply_and_no_auto_publication(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    providers = client.get("/api/v1/planning/providers")
    assert providers.status_code == 200 and "api_key" not in providers.text
    assert providers.json()[0]["models"][0]["id"] == "gpt-6-luna"
    accepted = submit(client)
    assert accepted.status_code == 202, accepted.text
    job = accepted.json()
    assert job["reserved_tokens"] == 120_000 and job["state"] == "QUEUED"
    assert client.get(f"/api/v1/workflows/{job['workflow_id']}").status_code == 404
    model = Model([response(definition())])
    process(identity_database, model)
    done = client.get(f"/api/v1/planning/jobs/{job['id']}")
    assert done.headers["cache-control"] == "no-store"
    assert done.json()["state"] == "SUCCEEDED" and done.json()["result"]["kind"] == "proposal"
    assert done.json()["charged_tokens"] == 150 and done.json()["reserved_tokens"] == 0
    assert client.get(f"/api/v1/workflows/{job['workflow_id']}").status_code == 404
    applied = client.post(
        f"/api/v1/planning/jobs/{job['id']}/apply",
        json={"result_hash": done.json()["result_hash"]},
        headers=headers(client, done.headers["etag"]),
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["workflow"]["published_revision"] is None
    assert applied.json()["draft"]["valid"]
    replay = client.post(
        f"/api/v1/planning/jobs/{job['id']}/apply",
        json={"result_hash": done.json()["result_hash"]},
        headers=headers(client, done.headers["etag"]),
    )
    assert replay.status_code == 200 and replay.json()["workflow"]["id"] == job["workflow_id"]
    actor = UUID(client.get("/api/v1/auth/session").json()["user_id"])
    attempts = PlanningRepository(identity_database.runtime_engine).attempts(actor, UUID(job["id"]))
    assert attempts[0].usage and attempts[0].usage["resolved_model"] == "synthetic-snapshot"
    assert model.calls == 1


def test_bounded_repair_persists_usage_and_separate_private_checkpoint(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    accepted = submit(client)
    model = Model(["not JSON", response(definition())])
    process(identity_database, model, 2)
    done = client.get(f"/api/v1/planning/jobs/{accepted.json()['id']}").json()
    assert done["state"] == "SUCCEEDED" and done["attempts"] == 2
    assert done["charged_tokens"] == 300 and done["reserved_tokens"] == 0
    assert "not JSON" not in json.dumps(done)


def test_three_invalid_outputs_leave_no_workflow_and_no_unbounded_retry(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    job = submit(client).json()
    process(identity_database, Model(["invalid"] * 3), 3)
    done = client.get(f"/api/v1/planning/jobs/{job['id']}").json()
    assert done["state"] == "FAILED" and done["attempts"] == 3 and done["charged_tokens"] == 450
    assert client.get(f"/api/v1/workflows/{job['workflow_id']}").status_code == 404


def test_consent_auth_csrf_model_allowlist_and_exact_job_etag(client: TestClient) -> None:
    assert submit(client, allow_external_processing=False).status_code == 403
    assert submit(client, model="unapproved-model").status_code == 409
    assert submit(client, prompt="sk-" + "a" * 40).status_code == 422
    accepted = submit(client)
    assert accepted.status_code == 202
    job_id = accepted.json()["id"]
    path = f"/api/v1/planning/jobs/{job_id}/cancel"
    assert client.post(path).status_code == 403
    assert client.post(path, headers=headers(client)).status_code == 428
    assert client.post(path, headers=headers(client, '"01"')).status_code == 422
    cancelled = client.post(path, headers=headers(client, accepted.headers["etag"]))
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "CANCELLED"
    assert cancelled.json()["charged_tokens"] == cancelled.json()["reserved_tokens"] == 0


def test_clarification_links_new_job_and_reuses_disclosed_context(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    candidate = response(None)
    candidate.update(
        kind="clarification",
        proposed_change=None,
        questions=[
            {
                "id": "revenue",
                "label": "Which revenue column?",
                "choices": ["revenue", "net"],
                "required": True,
            }
        ],
    )
    parent = submit(client).json()
    process(identity_database, Model([candidate]))
    path = f"/api/v1/planning/jobs/{parent['id']}/clarify"
    invalid = client.post(
        path,
        json={"answers": [{"question_id": "revenue", "value": "invented"}]},
        headers=headers(client, key=uuid4().hex),
    )
    assert invalid.status_code == 422
    child = client.post(
        path,
        json={"answers": [{"question_id": "revenue", "value": "revenue"}]},
        headers=headers(client, key=uuid4().hex),
    )
    assert child.status_code == 202, child.text
    assert child.json()["parent_job_id"] == parent["id"]
    process(identity_database, Model([response(definition())]))
    assert client.get(f"/api/v1/planning/jobs/{child.json()['id']}").json()["state"] == "SUCCEEDED"


@pytest.mark.parametrize("partial", [None, Usage(100, 0, 100)])
def test_unknown_dispatched_usage_is_conservatively_charged(
    client: TestClient,
    identity_database: IdentityDatabase,
    partial: Usage | None,
) -> None:
    job = submit(client).json()
    process(identity_database, Model([ProviderError("TIMEOUT", usage_unknown=True, usage=partial)]))
    done = client.get(f"/api/v1/planning/jobs/{job['id']}").json()
    assert done["state"] == "FAILED" and done["charged_tokens"] == 40_000
    assert done["charged_cost_microusd"] == 20_000 and done["reserved_tokens"] == 0
    assert done["result"] is None


def test_cancel_during_provider_call_discards_result_but_settles_late_known_usage(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    job = submit(client).json()

    class CancellingModel(Model):
        def generate(
            self, request: ModelRequest, *, cancelled: CancelCheck | None = None
        ) -> ModelReply:
            current = client.get(f"/api/v1/planning/jobs/{job['id']}")
            cancelled_job = client.post(
                f"/api/v1/planning/jobs/{job['id']}/cancel",
                headers=headers(client, current.headers["etag"]),
            )
            assert cancelled_job.status_code == 200
            return super().generate(request, cancelled=cancelled)

    process(identity_database, CancellingModel([response(definition())]))
    done = client.get(f"/api/v1/planning/jobs/{job['id']}").json()
    assert done["state"] == "CANCELLED" and done["result"] is None
    assert done["charged_tokens"] == 150 and done["reserved_tokens"] == 0
    assert client.get(f"/api/v1/workflows/{job['workflow_id']}").status_code == 404


def test_edit_proposal_cannot_override_a_concurrently_changed_draft(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    created = client.post(
        f"/api/v1/workspaces/{workspace(client)}/workflows",
        json={"name": "Original report", "definition": definition()},
        headers=headers(client, key=uuid4().hex),
    )
    assert created.status_code == 201
    workflow_id = created.json()["workflow"]["id"]
    token = created.json()["draft"]["draft_edit_token"]
    job = submit(client, workflow_id=workflow_id, draft_edit_token=token).json()
    candidate = response(
        [
            {
                "op": "update_node_config",
                "node_id": "aggregate",
                "changes": {"group_by": ["product"]},
            }
        ],
        mode="patch",
        token=token,
    )
    process(identity_database, Model([candidate]))
    done = client.get(f"/api/v1/planning/jobs/{job['id']}")
    changed = client.patch(
        f"/api/v1/workflows/{workflow_id}/draft",
        json={"operations": [{"op": "set_metadata", "name": "Another edit"}]},
        headers=headers(client, created.headers["etag"]),
    )
    assert changed.status_code == 200
    applied = client.post(
        f"/api/v1/planning/jobs/{job['id']}/apply",
        json={"result_hash": done.json()["result_hash"]},
        headers=headers(client, done.headers["etag"]),
    )
    assert applied.status_code == 409
    current = client.get(f"/api/v1/workflows/{workflow_id}/draft").json()
    assert current["definition"]["name"] == "Another edit"
    assert current["definition"]["nodes"][1]["config"]["group_by"] == ["region"]


def test_acceptance_idempotency_survives_changed_draft_and_changed_request_conflicts(
    client: TestClient,
) -> None:
    created = client.post(
        f"/api/v1/workspaces/{workspace(client)}/workflows",
        json={"name": "Original", "definition": definition()},
        headers=headers(client, key=uuid4().hex),
    )
    workflow_id = created.json()["workflow"]["id"]
    path = f"/api/v1/workspaces/{workspace(client)}/planning/jobs"
    auth = headers(client, key=uuid4().hex)
    body = {
        "provider": "openai",
        "model": "gpt-6-luna",
        "prompt": "Group by product.",
        "workflow_id": workflow_id,
        "draft_edit_token": created.json()["draft"]["draft_edit_token"],
        "allow_external_processing": True,
    }
    accepted = client.post(path, json=body, headers=auth)
    assert accepted.status_code == 202
    assert (
        client.patch(
            f"/api/v1/workflows/{workflow_id}/draft",
            json={"operations": [{"op": "set_metadata", "name": "Concurrent"}]},
            headers=headers(client, created.headers["etag"]),
        ).status_code
        == 200
    )
    replay = client.post(path, json=body, headers=auth)
    assert replay.status_code == 202 and replay.json()["id"] == accepted.json()["id"]
    body["prompt"] = "Changed request."
    assert client.post(path, json=body, headers=auth).status_code == 409


def test_workspace_processing_denial_is_rechecked_before_worker_dispatch(
    client: TestClient,
    identity_database: IdentityDatabase,
) -> None:
    job = submit(client).json()
    model = Model([response(definition())])
    process(identity_database, model, denied_workspace=UUID(job["workspace_id"]))
    done = client.get(f"/api/v1/planning/jobs/{job['id']}").json()
    assert (
        done["state"] == "FAILED" and done["error_code"] == "PLANNING_EXTERNAL_PROCESSING_DISABLED"
    )
    assert done["charged_tokens"] == 0 and model.calls == 0
