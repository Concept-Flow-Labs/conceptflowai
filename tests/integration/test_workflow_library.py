"""Actor-private library summaries and state-filtered keyset pagination."""

import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, insert

from conceptflowai.db import transaction
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.repository import RunRepository, RuntimeJobs
from conceptflowai.tenancy.models import Membership
from conceptflowai.workflows.repository import WorkflowRepository
from tests.integration.test_identity_api import sign_in
from tests.integration.test_runtime_repository import Actors, accept, complete
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine
from tests.integration.test_scheduling_repository import setup
from tests.integration.test_workflow_api import api, create, headers, workspace
from tests.integration.test_workflow_lifecycle import current, transition
from tests.integration.test_workflow_lifecycle import identity_database as identity_database

pytestmark = pytest.mark.integration


@pytest.fixture
def client(runtime_engine: Engine, runtime_database_url: str) -> Iterator[TestClient]:
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as result:
        sign_in(result)
        yield result


def library(client: TestClient, destination: str, **params: Any) -> list[dict[str, Any]]:
    response = client.get(f"/api/v1/workspaces/{destination}/workflows", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    result: list[dict[str, Any]] = response.json()
    return result


def publish(client: TestClient, identifier: str, token: str) -> None:
    response = client.post(
        f"/api/v1/workflows/{identifier}/publish", headers=headers(client, token, identifier)
    )
    assert response.status_code == 201, response.text


def test_library_summaries_stay_actor_private_even_for_shared_workspace_admins(
    client: TestClient,
    runtime_engine: Engine,
    runtime_database_url: str,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
) -> None:
    identifier, token, created = create(client)
    publish(client, identifier, token)
    destination = workspace(client)
    first = UUID(created["workflow"]["owner_user_id"])
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as other:
        second = sign_in(other)
        second_id = UUID(str(second["user_id"]))
        with transaction(admin_engine) as session:
            session.execute(
                insert(Membership).values(
                    workspace_id=UUID(destination), user_id=second_id, role="admin"
                )
            )
        actors = Actors(
            first, UUID(destination), second_id, UUID(workspace(other)), UUID(identifier)
        )
        runs, jobs = RunRepository(runtime_engine), RuntimeJobs(runtime_worker_engine)
        own_run = accept(runs, actors)
        for index in range(4):
            claim = jobs.claim("private-library-summary")
            assert claim is not None and claim.run.id == own_run.id
            assert complete(jobs, claim, final=index == 3)
        other_run = accept(runs, actors, actor=second_id)
        _, own_schedule, _ = setup(runtime_engine, admin_engine, actors, attach=False)
        other_actors = replace(actors, owner=second_id)
        _, other_schedule, _ = setup(runtime_engine, admin_engine, other_actors, attach=False)
        _, third_schedule, _ = setup(runtime_engine, admin_engine, other_actors, attach=False)
        own_entry = library(client, destination)[0]
        other_entry = library(other, destination)[0]
        assert own_entry["owner_user_id"] == str(first)
        assert own_entry["your_last_run"]["id"] == str(own_run.id)
        assert own_entry["your_last_run"]["state"] == "SUCCEEDED"
        assert own_entry["your_last_run"]["revision"] == 1
        assert own_entry["your_last_run"]["created_at"]
        assert own_entry["your_last_run"]["finished_at"] is not None
        assert own_entry["your_active_schedule_count"] == 1
        assert other_entry["your_last_run"]["id"] == str(other_run.id)
        assert other_entry["your_last_run"]["state"] == "QUEUED"
        assert other_entry["your_active_schedule_count"] == 2
        first_json, second_json = json.dumps(own_entry), json.dumps(other_entry)
        assert str(other_run.id) not in first_json
        assert str(own_run.id) not in second_json
        for private in (other_schedule.id, third_schedule.id, own_schedule.id):
            assert str(private) not in first_json and str(private) not in second_json
        assert (
            not {"inputs", "outputs", "definition", "recurrence", "email", "raw_prompt"}
            & own_entry.keys()
        )
        assert set(own_entry["your_last_run"]) == {
            "id",
            "state",
            "revision",
            "created_at",
            "finished_at",
        }


def test_library_empty_summaries_do_not_claim_global_absence(
    client: TestClient, runtime_engine: Engine, runtime_database_url: str, admin_engine: Engine
) -> None:
    identifier, token, created = create(client)
    publish(client, identifier, token)
    destination = workspace(client)
    first = UUID(created["workflow"]["owner_user_id"])
    with api(runtime_engine, runtime_database_url, runtime_kernel=installed_kernel()) as other:
        second = sign_in(other)
        second_id = UUID(str(second["user_id"]))
        with admin_engine.begin() as connection:
            connection.execute(
                insert(Membership).values(
                    workspace_id=UUID(destination), user_id=second_id, role="admin"
                )
            )
        actors = Actors(
            first, UUID(destination), second_id, UUID(workspace(other)), UUID(identifier)
        )
        other_actors = replace(actors, owner=second_id)
        accept(RunRepository(runtime_engine), actors, actor=second_id)
        setup(runtime_engine, admin_engine, other_actors, attach=False)
        entry = library(client, destination)[0]
        assert entry["your_last_run"] is None and entry["your_active_schedule_count"] == 0
        assert library(other, destination)[0]["your_last_run"] is not None
        assert library(other, destination)[0]["your_active_schedule_count"] == 1


def test_library_filters_before_limit_and_cursor_with_archived_published_overlap(
    client: TestClient,
) -> None:
    documents = [create(client) for _ in range(8)]
    ordered = sorted(documents, key=lambda item: UUID(item[0]), reverse=True)
    archived_indexes, published_indexes = {0, 3, 6}, {2, 3, 5}
    for index in published_indexes:
        identifier, token, _ = ordered[index]
        publish(client, identifier, token)
    for index in archived_indexes:
        identifier = ordered[index][0]
        response = transition(client, identifier, current(client, identifier)["lifecycle_etag"])
        assert response.status_code == 200, response.text
    expected = {
        "all": [item[0] for item in ordered],
        "active": [item[0] for index, item in enumerate(ordered) if index not in archived_indexes],
        "draft": [
            item[0]
            for index, item in enumerate(ordered)
            if index not in archived_indexes | published_indexes
        ],
        "published": [
            item[0]
            for index, item in enumerate(ordered)
            if index in published_indexes - archived_indexes
        ],
        "archived": [item[0] for index, item in enumerate(ordered) if index in archived_indexes],
    }
    destination = workspace(client)
    assert [item["id"] for item in library(client, destination)] == expected["active"]
    for state, identifiers in expected.items():
        found: list[str] = []
        before: str | None = None
        for _ in range(6):
            params: dict[str, Any] = {"state": state, "limit": 2}
            if before:
                params["before"] = before
            page = library(client, destination, **params)
            found.extend(item["id"] for item in page)
            assert len(found) == len(set(found))
            if not page:
                break
            if before:
                assert all(UUID(item["id"]) < UUID(before) for item in page)
            before = page[-1]["id"]
        assert found == identifiers
    archived = library(client, destination, state="archived")
    assert any(item["published_revision"] == 1 for item in archived)
    assert all(item["lifecycle_state"] == "ARCHIVED" for item in archived)
    invalid = client.get(f"/api/v1/workspaces/{destination}/workflows", params={"state": "deleted"})
    assert invalid.status_code == 422


def test_library_queries_are_bounded_independently_of_workflow_count(
    client: TestClient, runtime_engine: Engine
) -> None:
    first, _, created = create(client)
    user, destination = UUID(created["workflow"]["owner_user_id"]), UUID(workspace(client))
    repository = WorkflowRepository(runtime_engine)
    repository.list_library(user, destination, 50, None, "all")

    def counted() -> tuple[int, int]:
        queries: list[str] = []

        def before_execute(
            connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
        ) -> None:
            queries.append(statement)

        event.listen(runtime_engine, "before_cursor_execute", before_execute)
        try:
            records = repository.list_library(user, destination, 50, None, "all")
            return len(records), len(queries)
        finally:
            event.remove(runtime_engine, "before_cursor_execute", before_execute)

    single_count, single_queries = counted()
    assert single_count == 1 and repository.get(user, UUID(first))[0].id == UUID(first)
    for _ in range(7):
        create(client)
    many_count, many_queries = counted()
    assert many_count == 8 and many_queries <= single_queries + 1
