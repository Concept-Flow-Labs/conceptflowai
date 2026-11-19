"""Real RLS-backed projection of the existing authoritative quota ledgers."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from conceptflowai.delivery.models import DeliveryQuotaWindow, DeliveryWorkspaceQuotaWindow
from conceptflowai.planning.models import PlanningBudgetWindow
from conceptflowai.runtime.models import RuntimeWorkspaceCapacity
from conceptflowai.tenancy.models import Membership
from tests.integration.conftest import IdentityDatabase, disposable_identity_database
from tests.integration.test_tenancy import provision_personal
from tests.integration.test_workflow_api import api, workspace

pytestmark = pytest.mark.integration


@pytest.fixture
def identity_database() -> Iterator[IdentityDatabase]:
    with disposable_identity_database() as database:
        yield database


@pytest.fixture
def client(identity_database: IdentityDatabase) -> Iterator[TestClient]:
    from tests.integration.test_identity_api import sign_in

    with api(identity_database.runtime_engine, identity_database.database_url) as result:
        sign_in(result)
        yield result


def test_empty_usage_reports_real_limits_and_unconfigured_storage_allowance(
    client: TestClient,
) -> None:
    identifier = workspace(client)
    result = client.get(f"/api/v1/workspaces/{identifier}/usage")
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    body = result.json()
    metrics = {metric["id"]: metric for metric in body["metrics"]}
    assert metrics["active_runs"]["limit"] == 10
    assert metrics["active_runs"]["remaining"] == 10
    assert metrics["planning_tokens"]["remaining"] == 500_000
    assert metrics["private_storage"]["limit"] is None
    assert metrics["private_storage"]["remaining"] is None
    assert metrics["private_storage"]["enforced"] is False
    assert all(metric["enabled"] is False for metric in metrics.values())
    assert body["limits"]["table_max_rows"] == 10_000
    start, end = (
        datetime.fromisoformat(body["period_start"]),
        datetime.fromisoformat(body["period_end"]),
    )
    assert end - start == timedelta(days=1) and start.hour == 0


def test_usage_preserves_reservations_unknown_cost_and_historical_anomalies(
    client: TestClient, identity_database: IdentityDatabase
) -> None:
    identifier = UUID(workspace(client))
    actor = UUID(client.get("/api/v1/auth/session").json()["user_id"])
    day = datetime.now(UTC).date()
    with identity_database.admin_engine.begin() as connection:
        connection.execute(
            insert(RuntimeWorkspaceCapacity).values(workspace_id=identifier, active_runs=3)
        )
        for current, blocked in ((day, False), (day - timedelta(days=1), True)):
            connection.execute(
                insert(PlanningBudgetWindow).values(
                    workspace_id=identifier,
                    day=current,
                    policy_version="fixture-policy",
                    token_limit=800,
                    cost_limit_microusd=1000,
                    reserved_tokens=120,
                    charged_tokens=300,
                    reserved_cost_microusd=30,
                    charged_cost_microusd=80,
                    unknown_cost_attempts=1,
                    blocked=blocked,
                )
            )
        connection.execute(
            insert(DeliveryWorkspaceQuotaWindow).values(
                workspace_id=identifier,
                day=day,
                policy_version="fixture-policy",
                daily_limit=20,
                reserved=2,
                accepted=3,
                indeterminate=1,
            )
        )
        connection.execute(
            insert(DeliveryQuotaWindow).values(
                workspace_id=identifier,
                actor_user_id=actor,
                day=day,
                policy_version="fixture-policy",
                daily_limit=10,
                reserved=1,
                accepted=2,
                indeterminate=1,
            )
        )
    result = client.get(f"/api/v1/workspaces/{identifier}/usage")
    assert result.status_code == 200, result.text
    body = result.json()
    metrics = {metric["id"]: metric for metric in body["metrics"]}
    assert body["blocked"] is True
    assert metrics["active_runs"]["reserved"] == 3
    assert metrics["active_runs"]["remaining"] == 7
    assert metrics["planning_tokens"]["settled"] == 300
    assert metrics["planning_tokens"]["remaining"] == 380
    assert metrics["planning_cost"]["known"] is False
    assert metrics["planning_cost"]["settled"] == 80
    assert metrics["delivery_workspace"]["settled"] == 4
    assert metrics["delivery_workspace"]["remaining"] == 14
    assert metrics["delivery_actor"]["settled"] == 3
    assert metrics["delivery_actor"]["remaining"] == 6


def test_usage_requires_session_membership_and_builder_role(
    client: TestClient, identity_database: IdentityDatabase
) -> None:
    identifier = workspace(client)
    assert client.get(f"/api/v1/workspaces/{uuid4()}/usage").status_code == 404
    actor = UUID(client.get("/api/v1/auth/session").json()["user_id"])
    other_user, other_workspace = uuid4(), uuid4()
    provision_personal(
        identity_database.runtime_engine, other_user, other_workspace, str(other_user)
    )
    with identity_database.admin_engine.begin() as connection:
        connection.execute(
            insert(Membership).values(workspace_id=other_workspace, user_id=actor, role="viewer")
        )
    assert client.get(f"/api/v1/workspaces/{other_workspace}/usage").status_code == 403
    client.cookies.clear()
    assert client.get(f"/api/v1/workspaces/{identifier}/usage").status_code == 401
