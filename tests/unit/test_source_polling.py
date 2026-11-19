"""Recurring source polls are bounded reviewed intent, never a retry policy."""

import importlib.util
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from conceptflowai.connections import repository as module
from conceptflowai.connections.models import (
    ConnectionWorkspaceCapacity,
    SourceImportJob,
    SourcePollOccurrence,
)
from conceptflowai.connections.repository import (
    ConnectionInputError,
    ConnectionJobs,
    PolicyPin,
)
from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.service import command_hash
from tests.unit.test_connection_repository import NOW, _connection, _job
from tests.unit.test_connection_service import request, service
from tests.unit.test_connection_worker import worker


def test_minimum_poll_interval_bounds_worst_case_shared_daily_allowance() -> None:
    policy = PolicyPin("fixture", "a" * 64, "b" * 64, 1)
    assert policy.request_allowance == 240
    assert module.minimum_poll_minutes(policy) == 72
    for interval in (72, 120, 1440):
        module._poll_cadence(policy, interval)
        assert (
            (1440 + interval - 1) // interval
        ) * policy.request_allowance <= policy.daily_request_limit
    for interval in (5, 71):
        with pytest.raises(ConnectionInputError) as raised:
            module._poll_cadence(policy, interval)
        assert raised.value.code == "SOURCE_POLL_INTERVAL_UNAFFORDABLE"
        assert raised.value.minimum_poll_minutes == 72
    assert module.minimum_poll_minutes(replace(policy, daily_request_limit=239)) is None
    with pytest.raises(ConnectionInputError) as raised:
        module._poll_cadence(replace(policy, daily_request_limit=239), 1440)
    assert raised.value.minimum_poll_minutes is None


@pytest.mark.parametrize("value", [True, False, 0, 4, 1441, "120", 5.0])
def test_poll_cadence_requires_strict_integer_or_explicit_manual(value: Any) -> None:
    with pytest.raises(ValidationError):
        request(poll_every_minutes=value)


def test_create_preserves_manual_request_hash_and_pins_affordable_poll_scope() -> None:
    app, repository = service()
    policy = app.settings.connection_providers[0]
    payload = request()
    app.create(policy.owner_user_id, policy.workspace_id, payload, "manual")
    old_body = payload.model_dump(mode="json", exclude={"poll_every_minutes"})
    assert repository.create.call_args.args[4] == command_hash(old_body)
    assert repository.create.call_args.args[2].poll_every_minutes is None
    polling = request(poll_every_minutes=120)
    app.create(policy.owner_user_id, policy.workspace_id, polling, "poll")
    assert repository.create.call_args.args[2].poll_every_minutes == 120
    assert repository.create.call_args.args[4] == command_hash(polling.model_dump(mode="json"))
    repository.reset_mock()
    with pytest.raises(ConnectionInputError, match="SOURCE_POLL_INTERVAL_UNAFFORDABLE"):
        app.create(policy.owner_user_id, policy.workspace_id, request(poll_every_minutes=5), "bad")
    repository.create.assert_not_called()


def test_cadence_is_immutable_reviewed_scope_while_manual_hash_stays_compatible() -> None:
    row = _connection()
    manual = module._scope(row)
    assert "poll_every_minutes" not in manual
    row.poll_every_minutes = 120
    assert module._scope(row)["poll_every_minutes"] == 120
    assert canonical_hash(module._scope(row)) != canonical_hash(manual)


def test_poll_slots_coalesce_years_in_constant_work_and_return_utc() -> None:
    first = datetime(2020, 1, 1, tzinfo=timezone(timedelta(hours=5)))
    result = module._poll_slot(first, NOW, 5)
    assert result is not None
    latest, following, skipped = result
    assert latest <= NOW < following and latest.tzinfo is UTC and following.tzinfo is UTC
    assert skipped == (NOW - first) // timedelta(minutes=5)
    assert latest == first.astimezone(UTC) + skipped * timedelta(minutes=5)
    assert module._poll_slot(NOW + timedelta(seconds=1), NOW, 120) is None
    assert module._poll_slot(NOW, NOW, 120) == (NOW, NOW + timedelta(minutes=120), 0)


@pytest.mark.parametrize(
    "first,now,minutes",
    [
        (datetime(2026, 1, 1), NOW, 120),
        (NOW, datetime(2026, 1, 1), 120),
        (NOW, NOW, True),
        (NOW, NOW, 4),
        (NOW, NOW, 1441),
        (datetime.max.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC), 120),
    ],
)
def test_invalid_or_overflow_poll_time_fails_classified(
    first: datetime, now: datetime, minutes: int
) -> None:
    with pytest.raises(ConnectionInputError, match="SOURCE_POLL_TIME_INVALID"):
        module._poll_slot(first, now, minutes)


def poll_context(
    monkeypatch: pytest.MonkeyPatch,
    *,
    overlap: bool = False,
    authorized: bool = True,
    used: int = 0,
    active: int = 0,
) -> tuple[ConnectionJobs, Any, Mock, ConnectionWorkspaceCapacity]:
    row = _connection(poll_every_minutes=120, next_poll_at=NOW - timedelta(hours=10))
    policy = PolicyPin(
        **{key: getattr(row, key) for key in asdict(PolicyPin("x", "a" * 64, "b" * 64, 1))}
    )
    session = Mock()
    session.get.return_value = row
    session.scalar.side_effect = (
        [
            row.id,
            None,
            row,
            uuid4() if overlap else None,
            SimpleNamespace(daily_limit=5000, reserved_requests=0, charged_unknown_requests=used),
        ]
        if authorized
        else [row.id, None, row]
    )
    capacity = ConnectionWorkspaceCapacity(workspace_id=row.workspace_id, active_imports=active)

    @contextmanager
    def transaction(_: Any) -> Iterator[Any]:
        yield session

    monkeypatch.setattr(ConnectionJobs, "_transaction", transaction)
    monkeypatch.setattr(module, "_capacity", lambda *args: capacity)
    monkeypatch.setattr(module, "_now", lambda *args: NOW)
    monkeypatch.setattr(module, "workspace_active", lambda *args, **kwargs: True)
    monkeypatch.setattr(module, "_connection_active", lambda *args: authorized)
    jobs = ConnectionJobs(cast(Engine, object()))
    return jobs, (row, policy), session, capacity


def test_due_poll_creates_one_queued_bundle_and_summarizes_missed_slots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs, (row, policy), session, capacity = poll_context(monkeypatch)
    result = jobs.enqueue_due_poll(policy)
    assert result is not None and result.state == "ACCEPTED" and result.skipped_count == 5
    added = [call.args[0] for call in session.add.call_args_list]
    occurrence = next(value for value in added if isinstance(value, SourcePollOccurrence))
    job = next(value for value in added if isinstance(value, SourceImportJob))
    assert job.id == occurrence.job_id and job.poll_occurrence_id == occurrence.id
    assert job.cursor_before == row.cursor and job.attempts == 0 and job.reservation_state == "NONE"
    assert capacity.active_imports == 1 and row.next_poll_at == NOW + timedelta(hours=2)
    assert row.state_version == 2 and row.revocation_generation == 1


@pytest.mark.parametrize(
    "overlap,used,reason",
    [(True, 0, "SOURCE_POLL_OVERLAP"), (False, 4800, "SOURCE_REQUEST_QUOTA_EXCEEDED")],
)
def test_known_skip_advances_slot_without_creating_or_retrying_job(
    monkeypatch: pytest.MonkeyPatch, overlap: bool, used: int, reason: str
) -> None:
    jobs, (row, policy), session, capacity = poll_context(monkeypatch, overlap=overlap, used=used)
    result = jobs.enqueue_due_poll(policy)
    assert result is not None and result.state == "SKIPPED" and result.error_code == reason
    assert result.job_id is None and capacity.active_imports == 0
    assert all(not isinstance(call.args[0], SourceImportJob) for call in session.add.call_args_list)
    assert row.next_poll_at == NOW + timedelta(hours=2) and row.state == "ACTIVE"


def test_policy_loss_pauses_polling_and_preserves_source_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs, (row, policy), _, _ = poll_context(monkeypatch, authorized=False)
    old_cursor = row.cursor
    result = jobs.enqueue_due_poll(policy)
    assert result is not None and result.error_code == "SOURCE_AUTHORIZATION_REVOKED"
    assert row.state == "PAUSED" and row.next_poll_at is None
    assert row.revocation_generation == 2 and row.state_version == 3 and row.cursor == old_cursor


@pytest.mark.parametrize(
    "state,dispatched,pause",
    [
        ("FAILED", True, True),
        ("NEEDS_ATTENTION", True, True),
        ("FAILED", False, False),
        ("SUCCEEDED", True, False),
        ("CANCELLED", True, True),
        ("CANCELLED", False, False),
    ],
)
def test_unknown_dispatch_requires_fresh_review_but_safe_outcomes_do_not_pause(
    monkeypatch: pytest.MonkeyPatch, state: str, dispatched: bool, pause: bool
) -> None:
    row = _connection(poll_every_minutes=120, next_poll_at=NOW)
    job = _job(
        row, reservation_state="NONE", request_day=None, dispatched_at=NOW if dispatched else None
    )
    capacity = ConnectionWorkspaceCapacity(workspace_id=row.workspace_id, active_imports=1)
    monkeypatch.setattr(module, "_capacity", lambda *args: capacity)
    module._terminal(Mock(), row, job, state, "SOURCE_TEST", NOW)
    assert (row.state == "PAUSED") is pause
    assert (row.next_poll_at is None) is pause
    assert job.capacity_held is False and capacity.active_imports == 0


def test_stale_failure_cannot_pause_a_newly_reviewed_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _connection(poll_every_minutes=120, next_poll_at=NOW)
    job = _job(
        row,
        connection_version=1,
        revocation_generation=1,
        reservation_state="NONE",
        request_day=None,
        dispatched_at=NOW,
    )
    monkeypatch.setattr(
        module,
        "_capacity",
        lambda *args: ConnectionWorkspaceCapacity(workspace_id=row.workspace_id, active_imports=1),
    )
    module._terminal(Mock(), row, job, "FAILED", "SOURCE_UNKNOWN", NOW)
    assert row.state == "ACTIVE" and row.next_poll_at == NOW


def test_worker_admits_polls_before_claim_and_disabled_never_touches_repository() -> None:
    app, jobs, _, broker = worker()
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        app.once()
    names = [call[0] for call in jobs.mock_calls]
    assert (
        names.index("enqueue_due_poll") < names.index("claim_finalization") < names.index("claim")
    )
    jobs.reset_mock()
    app.settings = app.settings.model_copy(update={"connections_enabled": False})
    assert app.once() is False and jobs.mock_calls == []


def test_skipped_poll_is_durable_worker_progress_without_any_source_io() -> None:
    app, jobs, _, broker = worker()
    jobs.claim.return_value = None
    jobs.enqueue_due_poll.return_value = SimpleNamespace(state="SKIPPED")
    with patch("conceptflowai.connections.worker.ImapReadBroker", return_value=broker):
        assert app.once() is True
    broker.list_page.assert_not_called()
    broker.read_item.assert_not_called()
    app.storage.put_source.assert_not_called()  # type: ignore[attr-defined]


def migration(action: str) -> list[str]:
    path = Path(__file__).parents[2] / "migrations/versions/0015_source_polling.py"
    spec = importlib.util.spec_from_file_location("polling_migration", path)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    statements: list[str] = []
    loaded.__dict__["op"] = SimpleNamespace(execute=lambda value: statements.append(str(value)))
    getattr(loaded, action)()
    return statements


def test_polling_sql_assembles_exact_grants_deferred_pair_proofs_and_all_purge_paths() -> None:
    sql = "\n".join(migration("upgrade"))
    assert "CREATE ROLE" not in sql and "PASSWORD" not in sql
    assert "source_import_jobs_manual_only" in sql
    assert "candidate.cursor_before" in sql and "connection.poll_id" in sql
    assert "DEFERRABLE INITIALLY DEFERRED" in sql
    assert "Polling outcome and next slot must commit together" in sql
    assert "DELETE FROM public.source_poll_occurrences" in sql
    assert "operations_workspace_plan_before_polling" in sql
    assert "operations_purge_plan_before_polling" in sql
    assert "operations_purge_complete_before_polling" in sql
    assert "REVOKE ALL ON FUNCTION conceptflowai_schema_revision() FROM PUBLIC" in sql
    assert "GRANT EXECUTE ON FUNCTION conceptflowai_schema_revision() TO conceptflowai_app" in sql
    assert "0015_source_polling" in sql
    assert all(
        value.count("$migration$") % 2 == 0 and value.count("$$") % 2 == 0
        for value in migration("upgrade")
    )


def test_polling_downgrade_refuses_retained_authority_before_removing_guards() -> None:
    statements = migration("downgrade")
    refusal = next(
        i for i, value in enumerate(statements) if "Cannot downgrade retained polling" in value
    )
    deletion = next(i for i, value in enumerate(statements) if "DROP TABLE" in value)
    assert refusal < deletion
    assert not any(value.lstrip().startswith("DELETE FROM") for value in statements)
    assert "DROP ROLE" not in "\n".join(statements)


def test_polling_http_projection_and_history_are_bounded_private_metadata() -> None:
    from conceptflowai.api.security import SESSION_COOKIE
    from conceptflowai.connections.repository import ConnectionRecord, PollOccurrenceRecord, _record
    from tests.unit.test_connection_api import api
    from tests.unit.test_scheduling_api import TOKEN

    app_service, repository = service()
    app_service.policies = Mock(return_value=app_service.settings.connection_providers)  # type: ignore[method-assign]
    row = _connection(poll_every_minutes=120, next_poll_at=NOW)
    repository.get.return_value = _record(ConnectionRecord, row)
    occurrence = PollOccurrenceRecord(
        uuid4(),
        row.workspace_id,
        row.owner_user_id,
        row.id,
        row.state_version,
        row.revocation_generation,
        row.scope_hash,
        NOW,
        NOW,
        "SKIPPED",
        12,
        "SOURCE_POLL_OVERLAP",
        None,
        NOW,
    )
    repository.list_poll_occurrences.return_value = [occurrence]
    with patch("tests.unit.test_connection_api.service", return_value=(app_service, repository)):
        client, _ = api()
    with client:
        assert client.get(f"/api/v1/connections/{row.id}/polls").status_code == 401
        client.cookies.set(SESSION_COOKIE, TOKEN)
        provider = client.get(f"/api/v1/workspaces/{row.workspace_id}/connections/providers")
        assert provider.status_code == 200
        details = provider.json()[0]
        assert details["minimum_poll_minutes"] == 72
        assert details["request_allowance"] == 240
        assert details["minimum_poll_worst_case_requests_per_day"] == 4800
        assert details["poll_quota_shared_with_manual"] is True
        view = client.get(f"/api/v1/connections/{row.id}")
        assert view.status_code == 200 and view.headers["etag"] == '"2"'
        assert view.json()["poll_every_minutes"] == 120
        assert view.json()["next_poll_at"] == NOW.isoformat().replace("+00:00", "Z")
        history = client.get(f"/api/v1/connections/{row.id}/polls?limit=7")
        assert history.status_code == 200 and history.json()[0]["skipped_count"] == 12
        assert repository.list_poll_occurrences.call_args.args[1:] == (row.id, 7)
        assert client.get(f"/api/v1/connections/{row.id}/polls?limit=101").status_code == 422
        assert client.get(f"/api/v1/connections/{row.id}/polls?limit=0").status_code == 422
        assert "cursor" not in view.json() and "private-fixture-secret" not in provider.text


def test_polling_guard_rewrites_match_exact_preceding_migration_bodies() -> None:
    import re

    from tests.unit.test_connection_migration import _statements
    from tests.unit.test_purge_repository import _migration

    prior = _statements("upgrade") + _migration("upgrade")
    bodies: dict[str, str] = {}
    for value in prior:
        found = re.match(r"\s*CREATE(?: OR REPLACE)? FUNCTION ([a-z_]+)\(", value)
        if found:
            bodies[found.group(1)] = value
    path = Path(__file__).parents[2] / "migrations/versions/0015_source_polling.py"
    spec = importlib.util.spec_from_file_location("polling_rewrite_check", path)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    loaded.__dict__["op"] = SimpleNamespace(execute=lambda _: None)
    checked: list[str] = []

    def rewrite(name: str, arguments: str, replacements: tuple[tuple[str, str], ...]) -> None:
        body = bodies[name]
        for before, after in replacements:
            assert before in body, (name, before)
            body = body.replace(before, after)
        checked.append(name)

    loaded.__dict__["_rewrite"] = rewrite
    loaded.upgrade()
    assert set(checked) == {name for name, _ in loaded.REWRITTEN}
