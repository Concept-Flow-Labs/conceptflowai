"""Disposable SQL authority checks; these tests never contact a connector provider."""

import copy
import hashlib
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.connectors.broker import ConnectorBroker, implementation_digest
from conceptflowai.connectors.catalog import catalog_hash, get_operation
from conceptflowai.connectors.configuration import ConnectorPolicy
from conceptflowai.connectors.contracts import RequestPlan, Response
from conceptflowai.connectors.models import ConnectorCommand, ConnectorConnection, ConnectorEffect
from conceptflowai.connectors.repository import (
    ConnectionRecord,
    ConnectionSpec,
    ConnectorBrokerRepository,
    ConnectorRepository,
    capture_bindings,
    prepare_connector_step,
)
from conceptflowai.db import create_database_engine, transaction
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.operations.models import WorkspaceDeletionJob
from conceptflowai.operations.purge import PurgeRepository
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError
from conceptflowai.runtime.models import Run, RunStep, RuntimeWorkspaceCapacity, StepAttempt
from conceptflowai.runtime.repository import PreparedRun, RunRecord, RunRepository, RuntimeJobs
from conceptflowai.runtime.service import RunAdmissionLimits, prepare_run
from conceptflowai.sandbox import source_hash
from conceptflowai.tenancy.models import AuthSession, Membership, User, Workspace
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.triggers.models import JsonTrigger, JsonTriggerCommand
from conceptflowai.triggers.repository import JsonTriggerRepository, TriggerSpec
from conceptflowai.workflows.documents import empty_definition, publication_snapshot
from conceptflowai.workflows.models import Workflow, WorkflowRevision
from conceptflowai.workflows.repository import RevisionRecord, WorkflowRepository
from tests.integration.conftest import PrivateDatabaseURL

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        re.fullmatch(r"[0-9a-f]{32}", os.environ.get("CFA_ISOLATED_RUN_ID", "")) is None
        or not all(
            os.environ.get(name)
            for name in (
                "MIGRATION_DATABASE_URL",
                "DATABASE_URL",
                "RUNTIME_DATABASE_URL",
                "CONNECTOR_DATABASE_URL",
            )
        ),
        reason="Connector SQL checks require the disposable isolated harness",
    ),
]


@dataclass(frozen=True)
class Actors:
    owner: UUID
    workspace: UUID
    outsider: UUID
    other_workspace: UUID
    session_hash: str


@pytest.fixture
def actors(runtime_engine: Engine, admin_engine: Engine) -> Iterator[Actors]:
    auth, tenancy = AuthStore(runtime_engine), TenancyRepository(runtime_engine)
    token, principal = auth.sign_in(
        VerifiedIdentity("connector-tests", uuid4().hex, None, False), 600
    )
    other = auth.sign_in(VerifiedIdentity("connector-tests", uuid4().hex, None, False), 600)[1]
    workspace, second = (
        tenancy.list_workspaces(principal.user_id)[0].id,
        tenancy.list_workspaces(other.user_id)[0].id,
    )
    yield Actors(
        principal.user_id,
        workspace,
        other.user_id,
        second,
        hashlib.sha256(token.encode()).hexdigest(),
    )
    with admin_engine.begin() as connection:
        for table in (
            JsonTriggerCommand,
            JsonTrigger,
            ConnectorCommand,
            ConnectorEffect,
            Run,
            RuntimeWorkspaceCapacity,
            ConnectorConnection,
            Workflow,
        ):
            connection.execute(delete(table).where(table.workspace_id.in_([workspace, second])))
        connection.execute(
            delete(AuthSession).where(AuthSession.user_id.in_([principal.user_id, other.user_id]))
        )
        connection.execute(
            delete(Membership).where(Membership.workspace_id.in_([workspace, second]))
        )
        connection.execute(delete(Workspace).where(Workspace.id.in_([workspace, second])))
        # Purged workspaces retain owner status/audit by design; the disposable
        # database itself is removed by the session harness.
        connection.execute(
            delete(User).where(
                User.id.in_([principal.user_id, other.user_id]),
                ~select(WorkspaceDeletionJob.id)
                .where(WorkspaceDeletionJob.owner_user_id == User.id)
                .exists(),
            )
        )


@pytest.fixture
def broker_engine(runtime_engine: Engine) -> Iterator[Engine]:
    url = make_url(PrivateDatabaseURL(os.environ["CONNECTOR_DATABASE_URL"]))
    engine = create_database_engine(
        url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    yield engine
    engine.dispose()


@pytest.fixture
def worker_engine(runtime_engine: Engine) -> Iterator[Engine]:
    url = make_url(PrivateDatabaseURL(os.environ["RUNTIME_DATABASE_URL"]))
    engine = create_database_engine(
        url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    yield engine
    engine.dispose()


def repository(engine: Engine, actors: Actors, *, oauth: bool = False) -> ConnectorRepository:
    policy = ConnectorPolicy(
        id="slack_test",
        label="Slack fixture",
        provider="slack",
        workspace_id=actors.workspace,
        owner_user_id=actors.owner,
        base_url="https://slack.com",
        auth_mode="oauth2" if oauth else "bearer",
        allowed_operations=("slack.messages.create", "slack.conversations.info"),
        scopes=("chat:write", "channels:read"),
        allowed_resource_ids={"channels": ("C12345",)},
        token_kind="bot",
        credential_ref="CONNECTOR_TEST_TOKEN",
    )
    return ConnectorRepository(engine, (policy,))


def create(repo: ConnectorRepository, actors: Actors, *, oauth: bool = False) -> ConnectionRecord:
    return repo.create_connection(
        actors.owner,
        actors.workspace,
        ConnectionSpec("Slack test", "slack_test", "oauth" if oauth else "operator"),
        uuid4().hex,
    )


def activate(
    repo: ConnectorRepository, actors: Actors, grant: ConnectionRecord
) -> ConnectionRecord:
    return repo.transition_connection(
        actors.owner,
        actors.workspace,
        grant.id,
        "activate",
        grant.state_version,
        uuid4().hex,
        grant.scope_hash,
    )


def test_owned_grant_scope_idempotency_and_version(runtime_engine: Engine, actors: Actors) -> None:
    repo = repository(runtime_engine, actors)
    key = uuid4().hex
    first = repo.create_connection(
        actors.owner, actors.workspace, ConnectionSpec("Slack test", "slack_test"), key
    )
    replay = repo.create_connection(
        actors.owner, actors.workspace, ConnectionSpec("Slack test", "slack_test"), key
    )
    assert first.id == replay.id and first.state == "DRAFT"
    assert repo.get_connection(actors.outsider, actors.other_workspace, first.id) is None
    active = activate(repo, actors, first)
    assert (
        active.state == "ACTIVE" and active.state_version == 2 and active.revocation_generation == 2
    )
    with pytest.raises(DBAPIError):
        repo.transition_connection(
            actors.owner,
            actors.workspace,
            first.id,
            "pause",
            first.state_version,
            uuid4().hex,
            first.scope_hash,
        )
    with transaction(
        runtime_engine, user_id=actors.owner, workspace_id=actors.workspace
    ) as session:
        snapshots = capture_bindings(
            session,
            actors.owner,
            actors.workspace,
            {
                "nodes": [
                    {
                        "type": "connector.operation",
                        "config": {
                            "connection_alias": "slack",
                            "operation_id": "slack.messages.create",
                        },
                    }
                ],
                "connection_bindings": {"slack": str(active.id)},
            },
        )
    assert snapshots[0]["connection_version"] == 2
    assert "credential_ref" not in active.permissions


def test_oauth_vault_cas_state_consumption_and_atomic_revoke(
    runtime_engine: Engine, broker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo, broker = (
        repository(runtime_engine, actors, oauth=True),
        ConnectorBrokerRepository(broker_engine),
    )
    grant = create(repo, actors, oauth=True)
    with pytest.raises(DBAPIError):
        activate(repo, actors, grant)
    stored = broker.save_credential(
        grant.id, ciphertext=b"x" * 32, nonce=b"n" * 12, key_id="test", expected_version=None
    )
    assert stored.version == 1 and stored.owner_user_id == actors.owner
    assert repo.get_connection(actors.owner, actors.workspace, grant.id).state == "DRAFT"  # type: ignore[union-attr]
    with pytest.raises(DBAPIError):
        broker.save_credential(
            grant.id, ciphertext=b"y" * 32, nonce=b"n" * 12, key_id="test", expected_version=None
        )
    stored = broker.save_credential(
        grant.id, ciphertext=b"z" * 32, nonce=b"m" * 12, key_id="test", expected_version=1
    )
    assert stored.version == 2
    state_hash = hashlib.sha256(uuid4().bytes).hexdigest()
    broker.create_oauth_state(
        state_hash,
        actors.session_hash,
        grant.id,
        ciphertext=b"s" * 32,
        nonce=b"o" * 12,
        key_id="test",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    context = broker.oauth_state_context(state_hash, actors.session_hash, actors.owner)
    assert context["id"] == str(grant.id)
    with pytest.raises(DBAPIError):
        broker.consume_oauth_state(state_hash, actors.session_hash, actors.outsider, grant.id)
    state_row = broker.consume_oauth_state(state_hash, actors.session_hash, actors.owner, grant.id)
    assert state_row.ciphertext == b"s" * 32
    with pytest.raises(DBAPIError):
        broker.consume_oauth_state(state_hash, actors.session_hash, actors.owner, grant.id)
    active = activate(repo, actors, grant)
    repo.transition_connection(
        actors.owner,
        actors.workspace,
        grant.id,
        "revoke",
        active.state_version,
        uuid4().hex,
        active.scope_hash,
    )
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT count(*) FROM connector_credentials WHERE connection_id=:id"),
                {"id": grant.id},
            )
            == 0
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM connector_oauth_states WHERE connection_id=:id"),
                {"id": grant.id},
            )
            == 0
        )


@pytest.mark.parametrize("table", ["connector_credentials", "connector_oauth_states"])
def test_app_and_runtime_have_no_private_vault_access(
    runtime_engine: Engine, worker_engine: Engine, table: str
) -> None:
    for engine in (runtime_engine, worker_engine):
        with pytest.raises(DBAPIError), engine.connect() as connection:
            connection.execute(text(f"SELECT * FROM {table}"))


@pytest.mark.parametrize(
    "table", ["runs", "run_steps", "users", "auth_sessions", "connector_connections"]
)
def test_broker_cannot_read_arbitrary_application_rows(broker_engine: Engine, table: str) -> None:
    with pytest.raises(DBAPIError), broker_engine.connect() as connection:
        connection.execute(text(f"SELECT * FROM {table}"))


class FixtureKernel:
    def resolve_node_inputs(self, definition: dict[str, Any], *args: Any) -> dict[str, Any]:
        return {"value": copy.deepcopy(definition["nodes"][0]["inputs"]["value"]["value"])}


def stage(
    admin: Engine, worker: Engine, actors: Actors, grant: ConnectionRecord
) -> tuple[UUID, UUID, UUID]:
    workflow, run_id, step_id = uuid4(), uuid4(), uuid4()
    operation = get_operation("slack.messages.create")
    arguments = {"channel_id": "C12345", "text": "SQL approved text"}
    definition = {
        "workflow_id": "wf_" + workflow.hex,
        "revision": 1,
        "connection_bindings": {"slack": str(grant.id)},
        "nodes": [
            {
                "id": "send",
                "type": "connector.operation",
                "type_version": "1.0.0",
                "config": {
                    "operation_id": operation.id,
                    "connection_alias": "slack",
                    "input_schema": operation.default_input_schema,
                    "output_schema": operation.output_schema,
                    "result_pointer": "",
                },
                "inputs": {"value": {"source": "literal", "value": arguments}},
            },
            {
                "id": "private",
                "type": "python.function",
                "config": {"source": "PRIVATE_PYTHON_SOURCE_MUST_NOT_LEAK"},
            },
        ],
    }
    pins = [
        {
            "type": "connector.operation",
            "type_version": "1.0.0",
            "asset_digests": {"connector:broker": "b" * 64, "connector:catalog": catalog_hash()},
        }
    ]
    snapshot = {
        "alias": "slack",
        "connection_id": str(grant.id),
        "connection_version": grant.state_version,
        "grant_generation": grant.revocation_generation,
        "policy_hash": grant.policy_hash,
        "scope_hash": grant.scope_hash,
    }
    with Session(admin) as session, session.begin():
        now = session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)
        session.add(
            Workflow(
                id=workflow,
                workspace_id=actors.workspace,
                owner_user_id=actors.owner,
                name="Connector SQL fixture",
                description="",
                idempotency_key=uuid4().hex,
                request_hash="a" * 64,
            )
        )
        session.flush()
        session.add(
            WorkflowRevision(
                id=uuid4(),
                workflow_id=workflow,
                workspace_id=actors.workspace,
                revision=1,
                definition=definition,
                definition_hash="a" * 64,
                execution_hash="b" * 64,
                pinned_dependencies=pins,
                publisher_user_id=actors.owner,
                source_draft_edit_token=str(uuid4()),
                idempotency_key=uuid4().hex,
                request_hash="c" * 64,
            )
        )
        session.flush()
        session.add(
            Run(
                id=run_id,
                workspace_id=actors.workspace,
                workflow_id=workflow,
                revision=1,
                initiator_user_id=actors.owner,
                definition=definition,
                inputs={},
                pinned_dependencies=pins,
                definition_hash="a" * 64,
                execution_hash="b" * 64,
                artifact_snapshots=[],
                connector_snapshots=[snapshot],
                state="QUEUED",
                state_version=1,
                max_attempts=1,
                idempotency_key=uuid4().hex,
                request_hash="d" * 64,
                expires_at=now + timedelta(minutes=30),
            )
        )
        session.flush()
        session.add(
            RunStep(
                id=step_id,
                workspace_id=actors.workspace,
                run_id=run_id,
                node_id="send",
                ordinal=0,
                state="READY",
                attempts=0,
                wake_version=1,
                timeout_seconds=60,
            )
        )
    with transaction(worker) as session:
        run = session.get(Run, run_id, with_for_update=True)
        step = session.get(RunStep, step_id, with_for_update=True)
        assert run is not None and step is not None
        now = session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)
        assert not prepare_connector_step(
            session, run, step, cast(ExecutionKernel, FixtureKernel()), now
        )
        effect = session.scalar(select(ConnectorEffect).where(ConnectorEffect.step_id == step_id))
        assert effect is not None and step.attempts == 0 and step.state == "WAITING_APPROVAL"
        return run_id, step_id, effect.id


def claim(admin: Engine, run_id: UUID, step_id: UUID) -> tuple[UUID, UUID]:
    lease, attempt = uuid4(), uuid4()
    with Session(admin) as session, session.begin():
        step = session.get(RunStep, step_id)
        run = session.get(Run, run_id)
        assert step is not None and run is not None and step.state == "READY"
        now = session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)
        step.state, step.attempts, step.lease_token = "RUNNING", 1, lease
        step.lease_expires_at, step.hard_deadline_at = (
            now + timedelta(minutes=1),
            now + timedelta(minutes=1),
        )
        session.add(
            StepAttempt(
                id=attempt,
                workspace_id=run.workspace_id,
                run_id=run_id,
                step_id=step_id,
                attempt_number=1,
                worker_id="connector-sql-test",
                lease_token=lease,
                state="RUNNING",
                hard_deadline_at=step.hard_deadline_at,
            )
        )
    return attempt, lease


def test_write_approval_dispatch_once_and_lost_response_unknown(
    runtime_engine: Engine,
    worker_engine: Engine,
    broker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, broker = repository(runtime_engine, actors), ConnectorBrokerRepository(broker_engine)
    grant = activate(repo, actors, create(repo, actors))
    run_id, step_id, effect_id = stage(admin_engine, worker_engine, actors, grant)
    effect = repo.list_effects(actors.owner, actors.workspace, run_id)[0]
    assert effect.state == "WAITING_APPROVAL" and effect.arguments["text"] == "SQL approved text"
    key = uuid4().hex
    repo.decide_effect(
        actors.owner,
        actors.workspace,
        effect_id,
        approve=True,
        expected_version=effect.state_version,
        request_hash=effect.request_hash,
        idempotency_key=key,
    )
    repo.decide_effect(
        actors.owner,
        actors.workspace,
        effect_id,
        approve=True,
        expected_version=effect.state_version,
        request_hash=effect.request_hash,
        idempotency_key=key,
    )
    with admin_engine.connect() as connection:
        assert connection.scalar(select(RunStep.attempts).where(RunStep.id == step_id)) == 0
        assert (
            connection.scalar(
                text("SELECT count(*) FROM runtime_outbox WHERE step_id=:id"), {"id": step_id}
            )
            == 1
        )
    attempt, lease = claim(admin_engine, run_id, step_id)
    context = broker.authorize_effect(effect_id, attempt, lease)
    assert context["binding_value"] == effect.arguments and "PRIVATE_PYTHON_SOURCE" not in str(
        context
    )
    dispatch = uuid4()
    broker.mark_dispatch(effect_id, attempt, lease, dispatch)
    with pytest.raises(DBAPIError):
        broker.mark_dispatch(effect_id, attempt, lease, dispatch)
    settled = broker.settle_effect(
        effect_id, attempt, lease, dispatch, "UNKNOWN", error_code="CONNECTOR_OUTCOME_UNKNOWN"
    )
    assert settled["state"] == "UNKNOWN"
    with pytest.raises(DBAPIError):
        broker.authorize_effect(effect_id, attempt, lease)


def test_revoke_after_approval_blocks_broker_dispatch(
    runtime_engine: Engine,
    worker_engine: Engine,
    broker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, broker = repository(runtime_engine, actors), ConnectorBrokerRepository(broker_engine)
    grant = activate(repo, actors, create(repo, actors))
    run_id, step_id, effect_id = stage(admin_engine, worker_engine, actors, grant)
    effect = repo.list_effects(actors.owner, actors.workspace, run_id)[0]
    repo.decide_effect(
        actors.owner,
        actors.workspace,
        effect_id,
        approve=True,
        expected_version=1,
        request_hash=effect.request_hash,
        idempotency_key=uuid4().hex,
    )
    attempt, lease = claim(admin_engine, run_id, step_id)
    repo.transition_connection(
        actors.owner,
        actors.workspace,
        grant.id,
        "revoke",
        grant.state_version,
        uuid4().hex,
        grant.scope_hash,
    )
    with pytest.raises(DBAPIError):
        broker.mark_dispatch(effect_id, attempt, lease, uuid4())


def test_denial_wakes_without_attempt_and_cannot_be_approved_later(
    runtime_engine: Engine, worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo = repository(runtime_engine, actors)
    grant = activate(repo, actors, create(repo, actors))
    run_id, step_id, effect_id = stage(admin_engine, worker_engine, actors, grant)
    effect = repo.list_effects(actors.owner, actors.workspace, run_id)[0]
    denied = repo.decide_effect(
        actors.owner,
        actors.workspace,
        effect_id,
        approve=False,
        expected_version=1,
        request_hash=effect.request_hash,
        idempotency_key=uuid4().hex,
    )
    assert denied.state == "DENIED"
    with pytest.raises(DBAPIError):
        repo.decide_effect(
            actors.owner,
            actors.workspace,
            effect_id,
            approve=True,
            expected_version=2,
            request_hash=effect.request_hash,
            idempotency_key=uuid4().hex,
        )
    with admin_engine.connect() as connection:
        assert connection.scalar(select(RunStep.attempts).where(RunStep.id == step_id)) == 0


def published_connector(
    engine: Engine,
    actors: Actors,
    grant: ConnectionRecord,
    kernel: ExecutionKernel,
    *,
    with_followup: bool = False,
) -> tuple[UUID, RevisionRecord]:
    workflows = WorkflowRepository(engine)
    operation = get_operation("slack.messages.create")

    def document(identity: UUID) -> dict[str, Any]:
        value = empty_definition(identity, "Connector runtime fixture")
        value["policy"]["max_external_actions"] = 1
        value.update(
            input_schema=operation.default_input_schema,
            connection_bindings={"slack": str(grant.id)},
            entry_node_id="send",
            nodes=[
                {
                    "id": "send",
                    "type": "connector.operation",
                    "type_version": "1.0.0",
                    "label": "Send approved message",
                    "config": {
                        "operation_id": operation.id,
                        "connection_alias": "slack",
                        "input_schema": operation.default_input_schema,
                        "output_schema": operation.output_schema,
                        "result_pointer": "",
                    },
                    "inputs": {"value": {"source": "input", "pointer": ""}},
                }
            ],
            outputs={"result": {"source": "node", "node_id": "send", "pointer": "/value"}},
        )
        if with_followup:
            value["policy"]["max_external_actions"] = 2
            source = "def main(inputs):\n    return inputs\n"
            value["nodes"].append(
                {
                    "id": "check",
                    "type": "python.function",
                    "type_version": "1.0.0",
                    "label": "Check result",
                    "config": {
                        "source": source,
                        "approved_source_hash": source_hash(source),
                        "input_schema": {"type": "string"},
                        "output_schema": {"type": "string"},
                    },
                    "inputs": {
                        "value": {"source": "node", "node_id": "send", "pointer": "/value/ts"}
                    },
                }
            )
            followup = copy.deepcopy(value["nodes"][0])
            followup.update(id="notify", label="Notify after the check")
            followup["inputs"] = {
                "value": {
                    "source": "literal",
                    "value": {
                        "channel_id": "C12345",
                        "text": "New action after the check",
                    },
                }
            }
            value["nodes"].append(followup)
            value["edges"] = [
                {"from": "send", "port": "success", "to": "check"},
                {"from": "check", "port": "success", "to": "notify"},
            ]
            value["outputs"] = {
                "result": {"source": "node", "node_id": "check", "pointer": "/value"}
            }
        return value

    workflow, draft = workflows.create(
        actors.owner,
        actors.workspace,
        "Connector runtime fixture",
        "",
        document,
        uuid4().hex,
        "a" * 64,
    )

    def prepare(
        value: dict[str, Any], revision: int
    ) -> tuple[dict[str, Any], str, str, list[dict[str, Any]]]:
        snapshot = publication_snapshot(value, revision, kernel.installed_implementations())
        return (
            snapshot.definition,
            snapshot.definition_hash,
            snapshot.execution_hash,
            snapshot.pinned_dependencies,
        )

    published = workflows.publish(
        actors.owner, workflow.id, draft.draft_edit_token, prepare, uuid4().hex, "b" * 64
    )
    return workflow.id, published


def accepted_connector(
    engine: Engine,
    actors: Actors,
    grant: ConnectionRecord,
    kernel: ExecutionKernel,
    *,
    with_followup: bool = False,
) -> UUID:
    workflow, _ = published_connector(engine, actors, grant, kernel, with_followup=with_followup)
    return (
        RunRepository(engine)
        .accept(
            actors.owner,
            workflow,
            1,
            uuid4().hex,
            "d" * 64,
            lambda session, published: prepare_run(
                published,
                {"channel_id": "C12345", "text": "Runtime approved text"},
                kernel,
                RunAdmissionLimits(),
            ),
        )
        .id
    )


class FakeProvider:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, plan: RequestPlan, policy: ConnectorPolicy, **options: Any) -> Response:
        self.calls += 1
        assert options["write"] and plan.path == "/api/chat.postMessage"
        assert plan.json_body["text"] == "Runtime approved text"
        return Response(
            {
                "ok": True,
                "channel": "C12345",
                "ts": "12345.123456",
                "ignored_private_field": "drop me",
            }
        )


@pytest.mark.parametrize("outcome", ["committed", "unknown", "uncommitted"])
def test_resume_reuses_committed_connector_write_or_blocks_uncertain_write(
    runtime_engine: Engine,
    worker_engine: Engine,
    broker_engine: Engine,
    actors: Actors,
    outcome: str,
) -> None:
    repo, runs = repository(runtime_engine, actors), RunRepository(runtime_engine)
    grant = activate(repo, actors, create(repo, actors))
    kernel = installed_kernel(
        include_reports=False,
        connector_broker_digest=implementation_digest(),
        python_image_digest="sha256:" + "a" * 64,
    )
    jobs = RuntimeJobs(worker_engine)
    jobs.kernel = kernel
    run_id = accepted_connector(runtime_engine, actors, grant, kernel, with_followup=True)
    assert jobs.claim("resume-connector-test") is None
    effect = repo.list_effects(actors.owner, actors.workspace, run_id)[0]
    repo.decide_effect(
        actors.owner,
        actors.workspace,
        effect.id,
        approve=True,
        expected_version=effect.state_version,
        request_hash=effect.request_hash,
        idempotency_key=uuid4().hex,
    )
    send = jobs.claim("resume-connector-test")
    assert send is not None and send.step.node_id == "send"
    assert jobs.mark_started(send.step.id, send.lease_token, "e" * 64)
    provider = FakeProvider()
    authority = ConnectorBrokerRepository(broker_engine)
    if outcome == "unknown":
        dispatch = uuid4()
        authority.mark_dispatch(effect.id, send.attempt_id, send.lease_token, dispatch)
        authority.settle_effect(
            effect.id,
            send.attempt_id,
            send.lease_token,
            dispatch,
            "UNKNOWN",
            error_code="CONNECTOR_OUTCOME_UNKNOWN",
        )
        assert jobs.fail(send.step.id, send.lease_token, "CONNECTOR_OUTCOME_UNKNOWN")
    else:
        broker = ConnectorBroker(
            authority,
            tuple(repo.policies.values()),
            credentials={"CONNECTOR_TEST_TOKEN": SecretStr("fake-fixture-token-only")},
            transport=provider,
        )
        result = broker.execute(effect.id, send.attempt_id, send.lease_token)
        if outcome == "uncommitted":
            assert jobs.fail(send.step.id, send.lease_token, "WORKER_LEASE_EXPIRED")
        else:
            assert jobs.finish(send.step.id, send.lease_token, {"value": result})
            check = jobs.claim("resume-connector-test")
            assert check is not None and check.step.node_id == "check"
            assert jobs.fail(check.step.id, check.lease_token, "PYTHON_EXECUTION_FAILED")
    source = runs.get(actors.owner, run_id)
    assert source.state == "FAILED"
    revision = WorkflowRepository(runtime_engine).get_revision(actors.owner, source.workflow_id, 1)

    def prepare(original: RunRecord) -> tuple[RevisionRecord, PreparedRun]:
        return revision, prepare_run(revision, original.inputs, kernel, RunAdmissionLimits())

    if outcome != "committed":
        with pytest.raises(KernelError, match="could not execute safely") as trouble:
            runs.resume(actors.owner, run_id, source.state_version, "resume", "f" * 64, prepare)
        assert trouble.value.code == "RUN_RESUME_WRITE_REQUIRES_REVIEW"
        assert jobs.claim("resume-connector-test") is None
    else:
        resumed = runs.resume(
            actors.owner, run_id, source.state_version, "resume", "f" * 64, prepare
        )
        assert resumed.resumed_from_run_id == run_id
        check = jobs.claim("resume-connector-test")
        assert check is not None and check.step.node_id == "check"
        assert check.prior_outputs["send"]["value"]["ts"] == "12345.123456"
        assert repo.list_effects(actors.owner, actors.workspace, resumed.id) == []
        assert jobs.mark_started(check.step.id, check.lease_token, "e" * 64)
        assert jobs.finish(check.step.id, check.lease_token, {"value": "checked"})
        assert jobs.claim("resume-connector-test") is None
        new_effects = repo.list_effects(actors.owner, actors.workspace, resumed.id)
        assert len(new_effects) == 1 and new_effects[0].node_id == "notify"
        assert new_effects[0].state == "WAITING_APPROVAL"
        assert provider.calls == 1


def test_real_runtime_claim_approval_broker_and_success(
    runtime_engine: Engine,
    worker_engine: Engine,
    broker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo = repository(runtime_engine, actors)
    grant = activate(repo, actors, create(repo, actors))
    kernel = installed_kernel(
        include_reports=False, connector_broker_digest=implementation_digest()
    )
    run_id = accepted_connector(runtime_engine, actors, grant, kernel)
    jobs = RuntimeJobs(worker_engine)
    jobs.kernel = kernel
    assert jobs.claim("connector-runtime-test") is None
    run = RunRepository(runtime_engine).get(actors.owner, run_id)
    assert run.state == "RUNNING" and run.connector_snapshots[0]["connection_id"] == str(grant.id)
    effect = repo.list_effects(actors.owner, actors.workspace, run_id)[0]
    with admin_engine.connect() as connection:
        assert connection.scalar(select(RunStep.attempts).where(RunStep.id == effect.step_id)) == 0
        assert (
            connection.scalar(
                select(func.count()).select_from(StepAttempt).where(StepAttempt.run_id == run_id)
            )
            == 0
        )
    repo.decide_effect(
        actors.owner,
        actors.workspace,
        effect.id,
        approve=True,
        expected_version=1,
        request_hash=effect.request_hash,
        idempotency_key=uuid4().hex,
    )
    claim_row = jobs.claim("connector-runtime-test")
    assert claim_row is not None and claim_row.step.attempts == 1
    provider = FakeProvider()
    broker = ConnectorBroker(
        ConnectorBrokerRepository(broker_engine),
        tuple(repo.policies.values()),
        credentials={"CONNECTOR_TEST_TOKEN": SecretStr("fake-fixture-token-only")},
        transport=provider,
    )
    output = broker.execute(effect.id, claim_row.attempt_id, claim_row.lease_token)
    assert output == {"channel": "C12345", "ts": "12345.123456"} and provider.calls == 1
    assert jobs.mark_started(claim_row.step.id, claim_row.lease_token, "e" * 64)
    assert jobs.finish(
        claim_row.step.id, claim_row.lease_token, {"value": output}, run_outputs={"result": output}
    )
    assert RunRepository(runtime_engine).get(actors.owner, run_id).state == "SUCCEEDED"
    assert repo.list_effects(actors.owner, actors.workspace, run_id)[0].state == "SUCCEEDED"
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            == 0
        )


@pytest.mark.parametrize("reason", ["deny", "revoke", "cancel", "expiry", "approval_expiry"])
def test_real_waiting_run_releases_capacity_without_attempt(
    runtime_engine: Engine,
    worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    repo = repository(runtime_engine, actors)
    grant = activate(repo, actors, create(repo, actors))
    kernel = installed_kernel(
        include_reports=False, connector_broker_digest=implementation_digest()
    )
    run_id = accepted_connector(runtime_engine, actors, grant, kernel)
    jobs, runs = RuntimeJobs(worker_engine), RunRepository(runtime_engine)
    jobs.kernel = kernel
    assert jobs.claim("connector-runtime-test") is None
    effect = repo.list_effects(actors.owner, actors.workspace, run_id)[0]
    if reason == "deny":
        repo.decide_effect(
            actors.owner,
            actors.workspace,
            effect.id,
            approve=False,
            expected_version=1,
            request_hash=effect.request_hash,
            idempotency_key=uuid4().hex,
        )
        assert jobs.claim("connector-runtime-test") is None
    elif reason == "revoke":
        repo.transition_connection(
            actors.owner,
            actors.workspace,
            grant.id,
            "revoke",
            grant.state_version,
            uuid4().hex,
            grant.scope_hash,
        )
    elif reason == "cancel":
        current = runs.get(actors.owner, run_id)
        runs.cancel(actors.owner, run_id, current.state_version)
    else:
        now = (
            runs.get(actors.owner, run_id).expires_at if reason == "expiry" else effect.expires_at
        ) + timedelta(seconds=1)
        monkeypatch.setattr("conceptflowai.runtime.repository._now", lambda session: now)
    jobs.reconcile()
    result = runs.get(actors.owner, run_id)
    assert result.state == (
        "CANCELLED" if reason == "cancel" else "EXPIRED" if reason == "expiry" else "FAILED"
    )
    with admin_engine.connect() as connection:
        assert (
            connection.scalar(
                select(RuntimeWorkspaceCapacity.active_runs).where(
                    RuntimeWorkspaceCapacity.workspace_id == actors.workspace
                )
            )
            == 0
        )
        assert connection.scalar(select(RunStep.attempts).where(RunStep.id == effect.step_id)) == 0
        assert connection.scalar(select(RunStep.state).where(RunStep.id == effect.step_id)) in {
            "FAILED",
            "CANCELLED",
        }
        assert connection.scalar(
            select(ConnectorEffect.state).where(ConnectorEffect.id == effect.id)
        ) not in {"WAITING_APPROVAL", "APPROVED"}


def test_timer_admission_captures_current_grant_snapshot(
    runtime_engine: Engine, admin_engine: Engine, actors: Actors
) -> None:
    repo = repository(runtime_engine, actors)
    grant = activate(repo, actors, create(repo, actors))
    kernel = installed_kernel(
        include_reports=False, connector_broker_digest=implementation_digest()
    )
    workflow, revision = published_connector(runtime_engine, actors, grant, kernel)
    triggers = JsonTriggerRepository(runtime_engine, kernel)
    anchor = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=10)
    created = triggers.create(
        actors.owner,
        workflow,
        TriggerSpec(
            "Connector timer",
            "timer",
            1,
            revision.execution_hash,
            inputs={"channel_id": "C12345", "text": "Timer approved text"},
            recurrence={
                "kind": "interval",
                "timezone": "UTC",
                "interval_minutes": 5,
                "anchor": anchor.isoformat(),
            },
        ),
        uuid4().hex,
        "f" * 64,
    ).trigger
    active = triggers.transition(
        actors.owner, created.id, "activate", 1, uuid4().hex, created.scope_hash
    )
    now = datetime.now(UTC)
    slot = anchor + ((now - anchor) // timedelta(minutes=5)) * timedelta(minutes=5)
    with admin_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE json_triggers SET next_due_at=:slot,state_version=state_version+1 "
                "WHERE id=:id"
            ),
            {"slot": slot, "id": active.id},
        )
    url = make_url(PrivateDatabaseURL(os.environ["SCHEDULER_DATABASE_URL"]))
    scheduler_engine = create_database_engine(
        url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    try:
        assert JsonTriggerRepository(scheduler_engine, kernel).advance(active.id)
    finally:
        scheduler_engine.dispose()
    with admin_engine.connect() as connection:
        row = connection.execute(
            select(Run)
            .join(JsonTriggerCommand, JsonTriggerCommand.run_id == Run.id)
            .where(JsonTriggerCommand.trigger_id == active.id)
        ).one()
        assert row.connector_snapshots[0]["connection_id"] == str(grant.id)
        assert row.connector_snapshots[0]["connection_version"] == grant.state_version
        assert row.max_attempts == 1


def test_workspace_purge_removes_encrypted_vault_and_oauth_state_offline(
    runtime_engine: Engine,
    broker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    from tests.integration.test_workspace_purge import _claim, _fenced, _time

    repo, broker = (
        repository(runtime_engine, actors, oauth=True),
        ConnectorBrokerRepository(broker_engine),
    )
    grant = create(repo, actors, oauth=True)
    broker.save_credential(
        grant.id, ciphertext=b"c" * 32, nonce=b"n" * 12, key_id="fixture", expected_version=None
    )
    broker.create_oauth_state(
        hashlib.sha256(uuid4().bytes).hexdigest(),
        actors.session_hash,
        grant.id,
        ciphertext=b"s" * 32,
        nonce=b"o" * 12,
        key_id="fixture",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    url = make_url(PrivateDatabaseURL(os.environ["OPERATIONS_DATABASE_URL"]))
    operator_engine = create_database_engine(
        url.set(database=runtime_engine.url.database).render_as_string(hide_password=False)
    )
    try:
        operator = PurgeRepository(operator_engine)
        plan, receipt = _fenced(runtime_engine, operator, cast(Any, actors))
        assert plan.record_counts["connector_connections"] == 1
        assert plan.record_counts["connector_credentials"] == 1
        assert plan.record_counts["connector_oauth_states"] == 1
        _time(admin_engine, plan.not_before + timedelta(seconds=1))
        plan = operator.plan(plan.id, plan.generation)
        claimed = _claim(operator, plan, receipt)
        assert claimed.lease_token is not None
        operator.objects_verified_empty(claimed.id, claimed.lease_token)
        operator.delete_content(claimed.id, claimed.lease_token)
        assert operator.complete(claimed.id, claimed.lease_token).state == "COMPLETED"
        with admin_engine.connect() as connection:
            for table in (
                "connector_connections",
                "connector_credentials",
                "connector_oauth_states",
            ):
                assert (
                    connection.scalar(
                        text(f"SELECT count(*) FROM {table} WHERE workspace_id=:id"),
                        {"id": actors.workspace},
                    )
                    == 0
                )
            assert (
                connection.scalar(
                    select(Workspace.id).where(Workspace.id == actors.other_workspace)
                )
                is not None
            )
    finally:
        operator_engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION operations_purge_clock() RETURNS timestamptz "
                    "LANGUAGE sql VOLATILE SET search_path=pg_catalog "
                    "AS $$ SELECT clock_timestamp() $$"
                )
            )
