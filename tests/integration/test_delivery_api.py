"""Real private PDF -> exact approval -> mocked mail wire, including lost response."""

import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from conceptflowai.api.app import create_app
from conceptflowai.config import DeliveryWorkerSettings
from conceptflowai.db import create_database_engine
from conceptflowai.delivery.repository import DeliveryJobs
from conceptflowai.delivery.transports import HttpMailTransport
from conceptflowai.delivery.worker import DeliveryWorker
from conceptflowai.workflows.documents import canonical_hash
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_identity_api import Limiter, Provider
from tests.integration.test_object_storage import objects as objects
from tests.integration.test_report_journey import ORIGIN, Journey
from tests.integration.test_report_journey import journey as journey
from tests.integration.test_workflow_api import headers
from tests.unit.test_delivery_domain import policy

pytestmark = pytest.mark.integration


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


def configured_client(report: Journey, engine: Engine) -> TestClient:
    settings = report.settings.model_copy(
        update={"delivery_enabled": True, "delivery_providers": (policy(),)}
    )
    client = TestClient(
        create_app(
            settings,
            database_engine=engine,
            object_storage=report.objects.api,
            identity_provider=Provider(),
            login_limiter=Limiter(),
        ),
        base_url=ORIGIN,
    )
    client.cookies.update(report.client.cookies)
    return client


def mail_worker(database: IdentityDatabase, wire: Any) -> tuple[DeliveryWorker, Engine]:
    url = database.admin_engine.url.set(
        username="conceptflowai_delivery_worker", password="conceptflowai-delivery-worker-local"
    )
    engine = create_database_engine(url.render_as_string(hide_password=False))
    settings = DeliveryWorkerSettings(
        _env_file=None,
        delivery_database_url=SecretStr(url.render_as_string(hide_password=False)),
        delivery_enabled=True,
        delivery_providers=(policy(),),
        app_public_origin=ORIGIN,
    )
    adapter = HttpMailTransport(
        policy().profile,
        endpoint=policy().endpoint or "",
        sender=policy().sender,
        allowed_origins=policy().allowed_origins,
        api_key="synthetic-secret",
        transport=httpx.MockTransport(wire),
    )
    return DeliveryWorker(
        settings, DeliveryJobs(engine), transport_factory=lambda _: adapter
    ), engine


def successful_report(report: Journey) -> tuple[str, str]:
    run_id, workflow_id = report.accept(report.upload())
    report.complete()
    assert report.client.get(f"/api/v1/runs/{run_id}").json()["state"] == "SUCCEEDED"
    return run_id, workflow_id


def prepare(client: TestClient, run_id: str) -> Any:
    return client.post(
        f"/api/v1/runs/{run_id}/deliveries",
        json={"provider_id": "resend"},
        headers=headers(client, key=uuid4().hex),
    )


def approve(client: TestClient, effect_id: str) -> Any:
    preview = client.get(f"/api/v1/deliveries/{effect_id}")
    return client.post(
        f"/api/v1/deliveries/{effect_id}/decision",
        json={"decision": "approve", "payload_hash": preview.json()["payload_hash"]},
        headers=headers(client, preview.headers["etag"], uuid4().hex),
    )


def test_exact_preview_real_private_pdf_and_single_approved_provider_submission(
    journey: Journey,
    runtime_engine: Engine,
    identity_database: IdentityDatabase,
) -> None:
    run_id, _ = successful_report(journey)
    requests: list[dict[str, Any]] = []

    def wire(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "synthetic-provider-message"})

    worker, worker_engine = mail_worker(identity_database, wire)
    try:
        with configured_client(journey, runtime_engine) as client:
            setup = client.get(f"/api/v1/workspaces/{journey.workspace_id}/delivery/policies")
            assert setup.status_code == 200 and setup.json()["enabled"]
            assert "synthetic-secret" not in setup.text
            assert "{run_id}" in setup.json()["template"]["text_body"]
            preview = prepare(client, run_id)
            assert preview.status_code == 201, preview.text
            effect = preview.json()
            assert canonical_hash(effect["payload"]) == effect["payload_hash"]
            assert effect["state"] == "AWAITING_APPROVAL" and effect["payload"]["attachments"] == []
            assert effect["payload"]["recipient"] == "same@example.com"
            history = client.get(f"/api/v1/runs/{run_id}/deliveries")
            assert history.status_code == 200 and [item["id"] for item in history.json()] == [
                effect["id"]
            ]
            assert effect["payload"]["app_link"] == f"{ORIGIN}/app/runs/{run_id}"
            assert not worker.once() and requests == []
            assert approve(client, effect["id"]).status_code == 200
            assert worker.once() and not worker.once()
            completed = client.get(f"/api/v1/deliveries/{effect['id']}")
            assert completed.json()["state"] == "ACCEPTED", completed.text
            assert len(requests) == 1 and requests[0]["text"] == effect["payload"]["text_body"]
            assert "region,product,revenue" not in json.dumps(requests)
            assert "attachments" not in requests[0]
            assert client.get(f"/api/v1/runs/{run_id}").json()["state"] == "SUCCEEDED"
            replay = prepare(client, run_id)
            assert replay.status_code == 201 and replay.json()["id"] == effect["id"]
            assert not worker.once() and len(requests) == 1
    finally:
        worker_engine.dispose()


def test_lost_submission_response_stays_unknown_and_reconciliation_never_sends_again(
    journey: Journey,
    runtime_engine: Engine,
    identity_database: IdentityDatabase,
) -> None:
    run_id, _ = successful_report(journey)
    requests: list[str] = []

    def wire(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        raise httpx.ReadError("synthetic-private-response", request=request)

    worker, worker_engine = mail_worker(identity_database, wire)
    try:
        with configured_client(journey, runtime_engine) as client:
            preview = prepare(client, run_id)
            assert preview.status_code == 201, preview.text
            effect_id = preview.json()["id"]
            assert approve(client, effect_id).status_code == 200
            assert worker.once() and not worker.once()
            unknown = client.get(f"/api/v1/deliveries/{effect_id}")
            assert unknown.json()["state"] == "INDETERMINATE", unknown.text
            assert "synthetic-private-response" not in unknown.text
            retry = client.post(
                f"/api/v1/deliveries/{effect_id}/retry",
                headers=headers(client, unknown.headers["etag"], uuid4().hex),
            )
            assert retry.status_code == 409
            replay = prepare(client, run_id)
            assert replay.json()["id"] == effect_id and replay.json()["state"] == "INDETERMINATE"
            reconcile = client.post(
                f"/api/v1/deliveries/{effect_id}/reconcile",
                headers=headers(client, unknown.headers["etag"]),
            )
            assert reconcile.status_code == 200
            assert worker.once() and not worker.once()
            final = client.get(f"/api/v1/deliveries/{effect_id}")
            assert final.json()["state"] == "INDETERMINATE" and len(requests) == 1
            assert final.json()["error_code"] == "EFFECT_OUTCOME_UNKNOWN"
            assert not final.json()["reconcile_requested"]
            assert final.json()["reconciliation_attempts"] == 1
            attempts = client.get(f"/api/v1/deliveries/{effect_id}/attempts").json()
            assert attempts[-1]["kind"] == "RECONCILE"
            assert attempts[-1]["receipt"]["code"] == "RECONCILIATION_UNAVAILABLE"
    finally:
        worker_engine.dispose()


def test_pinned_standing_scope_can_be_revoked_before_dispatch(
    journey: Journey,
    runtime_engine: Engine,
    identity_database: IdentityDatabase,
) -> None:
    run_id, workflow_id = successful_report(journey)
    requests: list[str] = []

    def wire(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(200, json={"id": "synthetic-should-not-send"})

    worker, worker_engine = mail_worker(identity_database, wire)
    try:
        with configured_client(journey, runtime_engine) as client:
            run = client.get(f"/api/v1/runs/{run_id}").json()
            path = f"/api/v1/workflows/{workflow_id}/delivery/standing-authorizations"
            body = {
                "provider_id": "resend",
                "revision": 1,
                "execution_hash": run["execution_hash"],
                "expires_in_days": 7,
                "max_uses": 5,
                "daily_limit": 3,
                "allow_report_link_processing": True,
            }
            invalid = client.post(
                path,
                json={**body, "allow_report_link_processing": 1},
                headers=headers(client, key=uuid4().hex),
            )
            assert invalid.status_code == 422
            standing = client.post(path, json=body, headers=headers(client, key=uuid4().hex))
            assert standing.status_code == 201, standing.text
            authorization_id = standing.json()["id"]
            listed = client.get(path)
            assert listed.status_code == 200 and listed.json()[0]["recipient"] == "same@example.com"
            prepared = client.post(
                f"/api/v1/runs/{run_id}/deliveries",
                json={"provider_id": "resend", "standing_authorization_id": authorization_id},
                headers=headers(client, key=uuid4().hex),
            )
            assert prepared.status_code == 201 and prepared.json()["state"] == "READY", (
                prepared.text
            )
            active = client.get(path).json()[0]
            assert active["used_count"] == 1 and active["max_uses"] == 5
            revoked = client.post(
                f"/api/v1/delivery/standing-authorizations/{authorization_id}/revoke",
                headers=headers(client, f'"{active["state_version"]}"'),
            )
            assert revoked.status_code == 200 and revoked.json()["revoked_at"] is not None
            assert not worker.once() and requests == []
            effect = client.get(f"/api/v1/deliveries/{prepared.json()['id']}").json()
            assert effect["state"] == "CANCELLED" and effect["attempts"] == 0
    finally:
        worker_engine.dispose()
