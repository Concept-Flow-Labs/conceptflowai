"""Real PostgreSQL review binding, quota reservations and uncertain-send recovery."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import DBAPIError

from conceptflowai.artifacts.generated import PDF_MEDIA_TYPE, GeneratedArtifacts
from conceptflowai.artifacts.models import Artifact
from conceptflowai.db import RuntimeRoleError, create_database_engine, transaction
from conceptflowai.delivery.mail_types import DeliveryOutcome, DeliveryReceipt
from conceptflowai.delivery.models import (
    DeliveryApproval,
    DeliveryEffect,
    DeliveryQuotaWindow,
    DeliveryWorkspaceQuotaWindow,
)
from conceptflowai.delivery.repository import (
    DeliveryConflictError,
    DeliveryContext,
    DeliveryEffectRecord,
    DeliveryIdempotencyConflict,
    DeliveryInputError,
    DeliveryJobs,
    DeliveryLimits,
    DeliveryNotFoundError,
    DeliveryPermissionError,
    DeliveryQuotaError,
    DeliveryRepository,
    DeliverySender,
    verify_delivery_worker_role,
)
from conceptflowai.runtime.repository import RunRepository, RuntimeJobs
from conceptflowai.tenancy.models import Membership, User
from tests.integration.test_runtime_repository import Actors, accept
from tests.integration.test_runtime_repository import actors as actors
from tests.integration.test_runtime_repository import runtime_worker_engine as runtime_worker_engine

pytestmark = pytest.mark.integration
SENDER = DeliverySender("smtp", "9" * 64, "reports@example.com", "private-report-link-v1")
LIMITS = DeliveryLimits()
ACCEPTED = DeliveryReceipt(
    DeliveryOutcome.ACCEPTED,
    provider_message_id="fixture-message",
    request_id="fixture-request",
    status_code=202,
)
REJECTED = DeliveryReceipt(DeliveryOutcome.NOT_ACCEPTED, code="PROVIDER_REJECTED", status_code=400)
UNKNOWN = DeliveryReceipt(DeliveryOutcome.INDETERMINATE, code="PROVIDER_TIMEOUT")


@pytest.fixture
def delivery_engine(runtime_engine: Engine) -> Iterator[Engine]:
    url = runtime_engine.url.set(
        username="conceptflowai_delivery_worker", password="conceptflowai-delivery-worker-local"
    )
    engine = create_database_engine(url.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()


@dataclass(frozen=True)
class Report:
    run_id: UUID
    artifact_id: UUID
    execution_hash: str


def report(
    runtime_engine: Engine, runtime_worker_engine: Engine, admin_engine: Engine, actors: Actors
) -> Report:
    # Only metadata is synthesized here; no object-store or email provider is contacted.
    with transaction(admin_engine) as session:
        session.execute(
            update(User)
            .where(User.id == actors.owner)
            .values(email=actors.owner.hex + "@example.com", email_verified=True)
        )
    run = accept(RunRepository(runtime_engine), actors)
    jobs, generated = RuntimeJobs(runtime_worker_engine), GeneratedArtifacts(runtime_worker_engine)
    artifact_id = None
    for ordinal in range(4):
        claim = jobs.claim("delivery-report-fixture")
        assert claim is not None and claim.run.id == run.id and claim.step.ordinal == ordinal
        assert jobs.mark_started(claim.step.id, claim.lease_token, "a" * 64)
        if ordinal == 2:
            artifact = generated.stage(
                claim.step.id,
                claim.lease_token,
                "artifact_id",
                PDF_MEDIA_TYPE,
                "report.pdf",
                12,
                "1" * 64,
                {"page_count": 1},
            )
            assert generated.bind_version(
                artifact.id, claim.step.id, claim.lease_token, "fixture-version"
            )
            artifact_id = artifact.id
            assert jobs.finish(
                claim.step.id,
                claim.lease_token,
                {"artifact_id": str(artifact.id)},
                generated_artifact_ids=[artifact.id],
            )
        else:
            assert jobs.finish(
                claim.step.id,
                claim.lease_token,
                {"value": ordinal},
                run_outputs={"report": str(artifact_id)} if ordinal == 3 else None,
            )
    assert artifact_id is not None
    return Report(run.id, artifact_id, run.execution_hash)


def payload(context: DeliveryContext) -> dict[str, Any]:
    link = "https://example.invalid/runs/" + str(context.run_id)
    return {
        "sender": context.sender.sender,
        "recipient": context.recipient,
        "subject": "Your report is ready",
        "text_body": "Open your private report: " + link,
        "app_link": link,
        "message_id": context.message_id,
        "created_at": context.created_at.isoformat(),
        "template_version": context.sender.template_version,
        "html_body": None,
        "attachments": [],
    }


def prepare(
    repository: DeliveryRepository,
    actors: Actors,
    source: Report,
    *,
    key: str | None = None,
    limits: DeliveryLimits = LIMITS,
    standing_id: UUID | None = None,
) -> DeliveryEffectRecord:
    return repository.prepare(
        actors.owner,
        source.run_id,
        key or uuid4().hex,
        "e" * 64,
        SENDER,
        payload,
        limits,
        artifact_id=source.artifact_id,
        standing_id=standing_id,
    )


def approve(
    repository: DeliveryRepository, actors: Actors, effect: DeliveryEffectRecord
) -> DeliveryEffectRecord:
    return repository.decide(
        actors.owner,
        effect.id,
        effect.state_version,
        effect.payload_hash,
        "APPROVE",
        uuid4().hex,
        "f" * 64,
    )


def test_prepared_notice_is_private_reviewed_and_link_only(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    repo = DeliveryRepository(runtime_engine)
    effect = prepare(repo, actors, source, key="one-notice")
    assert effect.state == "AWAITING_APPROVAL" and effect.payload["attachments"] == []
    assert effect.payload["html_body"] is None and effect.payload["message_id"].startswith("<cfa.")
    assert actors.owner.hex + "@example.com" not in repr(effect)
    assert prepare(repo, actors, source, key="one-notice") == effect
    assert prepare(repo, actors, source, key="another-key") == effect
    with pytest.raises(DeliveryIdempotencyConflict):
        repo.prepare(actors.owner, source.run_id, "changed", "f" * 64, SENDER, payload, LIMITS)
    with pytest.raises(DeliveryNotFoundError):
        repo.get(actors.outsider, effect.id)
    approved = approve(repo, actors, effect)
    assert approved.state == "READY"


def test_decision_hash_version_and_idempotency_never_double_reserve(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo = DeliveryRepository(runtime_engine)
    effect = prepare(
        repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    )
    with pytest.raises(DeliveryConflictError):
        repo.decide(
            actors.owner, effect.id, effect.state_version, "0" * 64, "APPROVE", "approve", "f" * 64
        )
    with pytest.raises(DeliveryConflictError):
        repo.decide(
            actors.owner, effect.id, 99, effect.payload_hash, "APPROVE", "approve", "f" * 64
        )
    ready = repo.decide(
        actors.owner,
        effect.id,
        effect.state_version,
        effect.payload_hash,
        "APPROVE",
        "approve",
        "f" * 64,
    )
    assert (
        repo.decide(
            actors.owner,
            effect.id,
            effect.state_version,
            effect.payload_hash,
            "APPROVE",
            "approve",
            "f" * 64,
        )
        == ready
    )
    with pytest.raises(DeliveryIdempotencyConflict):
        repo.decide(
            actors.owner,
            effect.id,
            effect.state_version,
            effect.payload_hash,
            "APPROVE",
            "approve",
            "a" * 64,
        )
    with transaction(admin_engine) as session:
        quota = session.get(
            DeliveryQuotaWindow, (actors.workspace, actors.owner, ready.created_at.date())
        )
        assert quota is not None and quota.reserved == 1


@pytest.mark.parametrize("marker", [False, True])
def test_cancellation_cannot_retract_an_inflight_accepted_message(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    marker: bool,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None
    if marker:
        assert jobs.mark_dispatch_started(effect.id, claim.lease_token)
    current = repo.get(actors.owner, effect.id)
    cancelled = repo.cancel(actors.owner, effect.id, current.state_version)
    assert not jobs.heartbeat(effect.id, claim.lease_token)
    if marker:
        assert cancelled.state == "DISPATCHING" and cancelled.cancel_requested
        assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
        assert repo.get(actors.owner, effect.id).state == "ACCEPTED"
    else:
        assert cancelled.state == "CANCELLED"
        assert not jobs.mark_dispatch_started(effect.id, claim.lease_token)
        assert jobs.claim(SENDER.identity_hash, "worker") is None


def test_lost_response_stays_unknown_until_verified_receipt_and_never_resends(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    effect = approve(repo, actors, prepare(repo, actors, source))
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and jobs.mark_dispatch_started(effect.id, claim.lease_token)
    assert jobs.complete(effect.id, claim.lease_token, UNKNOWN)
    unknown = repo.get(actors.owner, effect.id)
    assert unknown.state == "INDETERMINATE" and unknown.error_code == "EFFECT_OUTCOME_UNKNOWN"
    assert jobs.claim(SENDER.identity_hash, "worker") is None
    assert prepare(repo, actors, source, key="new-client-key").id == unknown.id
    with pytest.raises(DeliveryConflictError):
        repo.retry(actors.owner, effect.id, unknown.state_version, "unsafe-resend", "a" * 64)
    pending = repo.request_reconciliation(actors.owner, effect.id, unknown.state_version)
    assert pending.reconcile_requested
    lookup = jobs.claim_reconciliation(SENDER.identity_hash, "readonly-lookup")
    assert lookup is not None
    assert jobs.reconcile_complete(
        effect.id,
        lookup.lease_token,
        DeliveryReceipt(DeliveryOutcome.INDETERMINATE, code="RECONCILIATION_UNAVAILABLE"),
    )
    still_unknown = repo.get(actors.owner, effect.id)
    assert still_unknown.state == "INDETERMINATE" and not still_unknown.reconcile_requested
    assert still_unknown.reconciliation_attempts == 1
    assert jobs.claim(SENDER.identity_hash, "worker") is None
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
    accepted = repo.get(actors.owner, effect.id)
    assert accepted.state == "ACCEPTED"
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
    with transaction(admin_engine) as session:
        quota = session.get(
            DeliveryQuotaWindow, (actors.workspace, actors.owner, accepted.created_at.date())
        )
        assert (
            quota is not None
            and quota.reserved == 0
            and quota.indeterminate == 0
            and quota.accepted == 1
        )


@pytest.mark.parametrize("marker", [False, True])
def test_lease_recovery_distinguishes_unsent_claim_from_unknown_effect(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    marker: bool,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None
    if marker:
        assert jobs.mark_dispatch_started(effect.id, claim.lease_token)
    with admin_engine.begin() as connection:
        connection.execute(
            update(DeliveryEffect)
            .where(DeliveryEffect.id == effect.id)
            .values(lease_expires_at=text("clock_timestamp()-interval '1 second'"))
        )
    assert jobs.reap() == 1
    assert not jobs.mark_dispatch_started(effect.id, claim.lease_token)
    recovered = repo.get(actors.owner, effect.id)
    if marker:
        assert recovered.state == "INDETERMINATE"
        assert jobs.claim(SENDER.identity_hash, "worker") is None
    else:
        assert recovered.state == "READY"
        second = jobs.claim(SENDER.identity_hash, "worker")
        assert second is not None and second.lease_epoch > claim.lease_epoch
        assert second.effect.effect_key == claim.effect.effect_key


def test_definitive_rejection_allows_only_explicit_bounded_same_effect_retry(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    original_hash, original_key = effect.payload_hash, effect.effect_key
    for number in range(1, 4):
        claim = jobs.claim(SENDER.identity_hash, "worker")
        assert claim is not None and claim.effect.attempts == number
        assert jobs.mark_dispatch_started(effect.id, claim.lease_token)
        assert jobs.complete(effect.id, claim.lease_token, REJECTED)
        rejected = repo.get(actors.owner, effect.id)
        assert rejected.state == "NOT_ACCEPTED"
        assert jobs.claim(SENDER.identity_hash, "worker") is None
        if number < 3:
            retried = repo.retry(
                actors.owner, effect.id, rejected.state_version, "retry-" + str(number), "a" * 64
            )
            assert retried.payload_hash == original_hash and retried.effect_key == original_key
            assert (
                repo.retry(
                    actors.owner,
                    effect.id,
                    rejected.state_version,
                    "retry-" + str(number),
                    "a" * 64,
                )
                == retried
            )
    with pytest.raises(DeliveryConflictError):
        repo.retry(actors.owner, effect.id, rejected.state_version, "exhausted", "a" * 64)


@pytest.mark.parametrize("change", ["email", "malformed_email", "account", "artifact"])
def test_current_source_revocation_blocks_dispatch_without_reading_private_sources(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    change: str,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    effect = approve(repo, actors, prepare(repo, actors, source))
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None
    with transaction(admin_engine) as session:
        if change == "email":
            session.execute(
                update(User).where(User.id == actors.owner).values(email="changed@example.com")
            )
        elif change == "malformed_email":
            session.execute(
                update(User)
                .where(User.id == actors.owner)
                .values(email=actors.owner.hex + "@example.com@other.invalid")
            )
        elif change == "account":
            session.execute(update(User).where(User.id == actors.owner).values(active=False))
        else:
            session.execute(
                update(Artifact).where(Artifact.id == source.artifact_id).values(state="EXPIRED")
            )
    assert not jobs.mark_dispatch_started(effect.id, claim.lease_token)
    assert not jobs.heartbeat(effect.id, claim.lease_token)
    with transaction(delivery_engine) as session:
        assert not session.scalar(text("SELECT delivery_source_authorized(:id)"), {"id": effect.id})


def test_standing_scope_binds_exact_revision_address_sender_and_total_uses(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo = DeliveryRepository(runtime_engine)
    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    policy = repo.create_standing(
        actors.owner,
        actors.workspace,
        actors.workflow,
        1,
        SENDER,
        "standing",
        "a" * 64,
        daily_limit=3,
        max_uses=1,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        expected_execution_hash=source.execution_hash,
    )
    assert policy.recipient == actors.owner.hex + "@example.com" and policy.sender == SENDER.sender
    effect = prepare(repo, actors, source, standing_id=policy.id)
    assert effect.state == "READY"
    assert prepare(repo, actors, source, standing_id=policy.id, key="other-key").id == effect.id
    current = repo.list_standing(actors.owner, actors.workspace)[0]
    assert current.used_count == current.max_uses == 1
    second = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    with pytest.raises(DeliveryQuotaError):
        prepare(repo, actors, second, standing_id=policy.id)
    revoked = repo.revoke_standing(actors.owner, policy.id, current.state_version)
    assert revoked.revoked_at is not None
    assert repo.get(actors.owner, effect.id).state == "CANCELLED"
    with pytest.raises(DeliveryConflictError):
        repo.create_standing(
            actors.owner,
            actors.workspace,
            actors.workflow,
            1,
            SENDER,
            "different",
            "b" * 64,
            daily_limit=3,
            expires_at=datetime.now(UTC) + timedelta(days=7),
            expected_execution_hash="0" * 64,
        )


def test_worker_role_can_only_read_boolean_source_authorization(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo = DeliveryRepository(runtime_engine)
    effect = prepare(
        repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    )
    verify_delivery_worker_role(delivery_engine)
    for engine in [runtime_engine, runtime_worker_engine, admin_engine]:
        with pytest.raises(RuntimeRoleError):
            verify_delivery_worker_role(engine)
    for table in [
        "users",
        "memberships",
        "runs",
        "artifacts",
        "workflows",
        "workflow_drafts",
        "auth_sessions",
    ]:
        with pytest.raises(DBAPIError), delivery_engine.begin() as connection:
            connection.execute(text(f"SELECT * FROM {table}"))
    with transaction(delivery_engine) as session:
        assert session.scalar(text("SELECT delivery_source_authorized(:id)"), {"id": effect.id})
        assert (
            session.scalar(
                text(
                    "SELECT pg_has_role(current_user,'conceptflowai_delivery_authorizer','MEMBER')"
                )
            )
            is False
        )
    with transaction(runtime_engine, actors.outsider, actors.other_workspace) as session:
        assert (
            session.scalar(text("SELECT delivery_source_authorized(:id)"), {"id": effect.id})
            is False
        )


def test_actor_and_workspace_list_filters_apply_before_pagination(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo = DeliveryRepository(runtime_engine)
    first = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    second = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    older, newer = prepare(repo, actors, first), prepare(repo, actors, second)
    assert [row.id for row in repo.list_effects(actors.owner, actors.workspace)] == [
        newer.id,
        older.id,
    ]
    assert repo.list_effects(actors.owner, actors.workspace, run_id=first.run_id) == [older]
    with pytest.raises(DeliveryNotFoundError):
        repo.list_effects(actors.owner, actors.workspace, run_id=first.run_id, before=newer.id)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="builder")
        )
    assert repo.list_effects(actors.outsider, actors.workspace) == []
    with pytest.raises(DeliveryNotFoundError):
        repo.get(actors.outsider, older.id)


def test_actor_and_workspace_quota_reservations_are_atomic_across_actors(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    repo = DeliveryRepository(runtime_engine)
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="operator")
        )
    second_actor = replace(actors, owner=actors.outsider)
    first_source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    second_source = report(runtime_engine, runtime_worker_engine, admin_engine, second_actor)
    limits = replace(LIMITS, daily_sends=2, workspace_daily_sends=1)
    effects = [
        prepare(repo, actors, first_source, limits=limits),
        prepare(repo, second_actor, second_source, limits=limits),
    ]

    def decision(index: int) -> bool:
        try:
            approve(repo, [actors, second_actor][index], effects[index])
        except DeliveryQuotaError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(decision, [0, 1])).count(True) == 1
    with transaction(admin_engine) as session:
        workspace = session.get(
            DeliveryWorkspaceQuotaWindow, (actors.workspace, effects[0].created_at.date())
        )
        assert workspace is not None and workspace.reserved == 1
        assert (
            sum(
                row.reserved
                for row in session.scalars(
                    select(DeliveryQuotaWindow).where(
                        DeliveryQuotaWindow.workspace_id == actors.workspace
                    )
                )
            )
            == 1
        )
    with pytest.raises(DeliveryNotFoundError):
        repo.get(second_actor.owner, effects[0].id)


def test_approval_expiry_and_reaper_batch_skip_healthy_older_jobs(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conceptflowai.delivery import repository as persistence

    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    healthy = prepare(
        repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    )
    newer = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and claim.effect.id == newer.id
    with admin_engine.begin() as connection:
        connection.execute(
            update(DeliveryEffect)
            .where(DeliveryEffect.id == newer.id)
            .values(lease_expires_at=text("clock_timestamp()-interval '1 second'"))
        )
    assert jobs.reap(limit=1) == 1
    assert repo.get(actors.owner, healthy.id).state == "AWAITING_APPROVAL"
    future = healthy.approval_expires_at + timedelta(seconds=1)
    monkeypatch.setattr(persistence, "_now", lambda session: future)
    expired = repo.decide(
        actors.owner,
        healthy.id,
        healthy.state_version,
        healthy.payload_hash,
        "APPROVE",
        "expired-decision",
        "f" * 64,
    )
    assert expired.state == "CANCELLED" and expired.error_code == "APPROVAL_EXPIRED"
    with transaction(admin_engine) as session:
        approval = session.scalar(
            select(DeliveryApproval).where(DeliveryApproval.effect_id == healthy.id)
        )
        assert approval is not None and approval.state == "EXPIRED"


def test_reconciliation_is_bounded_and_never_schedules_send(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and jobs.mark_dispatch_started(effect.id, claim.lease_token)
    assert jobs.complete(effect.id, claim.lease_token, UNKNOWN)
    for number in range(1, 11):
        current = repo.get(actors.owner, effect.id)
        pending = repo.request_reconciliation(actors.owner, effect.id, current.state_version)
        assert (
            repo.request_reconciliation(actors.owner, effect.id, pending.state_version) == pending
        )
        lookup = jobs.claim_reconciliation(SENDER.identity_hash, "lookup")
        assert lookup is not None and lookup.effect.reconciliation_attempts == number
        assert jobs.claim_reconciliation(SENDER.identity_hash, "duplicate") is None
        assert jobs.reconcile_complete(
            effect.id,
            lookup.lease_token,
            DeliveryReceipt(DeliveryOutcome.INDETERMINATE, code="RECONCILIATION_UNAVAILABLE"),
        )
        assert jobs.claim(SENDER.identity_hash, "sender") is None
    current = repo.get(actors.owner, effect.id)
    with pytest.raises(DeliveryQuotaError):
        repo.request_reconciliation(actors.owner, effect.id, current.state_version)
    assert len(repo.attempts(actors.owner, effect.id)) == 11


def test_standing_role_downgrade_and_changed_address_require_new_review(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    with transaction(admin_engine) as session:
        session.add(
            Membership(workspace_id=actors.workspace, user_id=actors.outsider, role="builder")
        )
    actor = replace(actors, owner=actors.outsider)
    source = report(runtime_engine, runtime_worker_engine, admin_engine, actor)
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    policy = repo.create_standing(
        actor.owner,
        actor.workspace,
        actor.workflow,
        1,
        SENDER,
        "bounded",
        "a" * 64,
        daily_limit=3,
        max_uses=5,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        expected_execution_hash=source.execution_hash,
    )
    effect = prepare(repo, actor, source, standing_id=policy.id)
    with transaction(admin_engine) as session:
        session.execute(
            update(Membership)
            .where(Membership.workspace_id == actor.workspace, Membership.user_id == actor.owner)
            .values(role="operator")
        )
    assert jobs.claim(SENDER.identity_hash, "worker") is None
    assert repo.get(actor.owner, effect.id).state == "CANCELLED"
    with pytest.raises(DeliveryPermissionError):
        repo.create_standing(
            actor.owner,
            actor.workspace,
            actor.workflow,
            1,
            SENDER,
            "not-builder",
            "a" * 64,
            daily_limit=3,
            expires_at=datetime.now(UTC) + timedelta(days=7),
            expected_execution_hash=source.execution_hash,
        )
    with transaction(admin_engine) as session:
        session.execute(
            update(User).where(User.id == actor.owner).values(email="changed@example.com")
        )
    # Existing reviewed destination remains visible as its original exact address.
    assert (
        repo.list_standing(actor.owner, actor.workspace, workflow_id=actor.workflow)[0].recipient
        == policy.recipient
    )
    assert repo.list_standing(actor.owner, actor.workspace, workflow_id=uuid4()) == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("recipient", "external@example.com"),
        ("sender", "unapproved@example.com"),
        ("message_id", "<not-the-reviewed-trace@example.com>"),
        ("template_version", "different"),
        ("html_body", "<strong>unexpected</strong>"),
        ("attachments", [{"filename": "report.pdf"}]),
    ],
)
def test_renderer_cannot_expand_reviewed_destination_or_transfer_scope(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    field: str,
    value: Any,
) -> None:
    repo = DeliveryRepository(runtime_engine)
    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)

    def forged(context: DeliveryContext) -> dict[str, Any]:
        return {**payload(context), field: value}

    with pytest.raises(DeliveryInputError):
        repo.prepare(actors.owner, source.run_id, uuid4().hex, "e" * 64, SENDER, forged, LIMITS)
    assert repo.list_effects(actors.owner, actors.workspace) == []


def test_payload_and_scope_pins_are_immutable_to_both_runtime_principals(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo = DeliveryRepository(runtime_engine)
    effect = prepare(
        repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    )
    for engine in [runtime_engine, delivery_engine]:
        with (
            pytest.raises(DBAPIError),
            transaction(engine, actors.owner, actors.workspace) as session,
        ):
            session.execute(
                update(DeliveryEffect)
                .where(DeliveryEffect.id == effect.id)
                .values(
                    payload={**effect.payload, "recipient": "external@example.com"},
                    payload_hash="0" * 64,
                )
            )
    assert repo.get(actors.owner, effect.id).payload == effect.payload


def test_late_send_receipt_closes_superseded_reconciliation_lease(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    send = jobs.claim(SENDER.identity_hash, "send")
    assert send is not None and jobs.mark_dispatch_started(effect.id, send.lease_token)
    assert jobs.complete(effect.id, send.lease_token, UNKNOWN)
    current = repo.get(actors.owner, effect.id)
    repo.request_reconciliation(actors.owner, effect.id, current.state_version)
    lookup = jobs.claim_reconciliation(SENDER.identity_hash, "lookup")
    assert lookup is not None
    assert jobs.complete(effect.id, send.lease_token, ACCEPTED)
    assert repo.get(actors.owner, effect.id).state == "ACCEPTED"
    assert repo.attempts(actors.owner, effect.id)[1].state == "CANCELLED"
    assert not jobs.reconcile_complete(
        effect.id,
        lookup.lease_token,
        DeliveryReceipt(DeliveryOutcome.INDETERMINATE, code="RECONCILIATION_UNAVAILABLE"),
    )


def test_delayed_send_reservation_moves_to_actual_dispatch_utc_day(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conceptflowai.delivery import repository as persistence

    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    clock = [datetime.now(UTC).replace(hour=23, minute=30, second=0, microsecond=0)]
    monkeypatch.setattr(persistence, "_now", lambda session: clock[0])
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(repo, actors, prepare(repo, actors, source))
    first_day = clock[0].date()
    clock[0] += timedelta(minutes=35)
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and jobs.mark_dispatch_started(effect.id, claim.lease_token)
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
    with transaction(admin_engine) as session:
        previous = session.get(DeliveryQuotaWindow, (actors.workspace, actors.owner, first_day))
        current = session.get(
            DeliveryQuotaWindow, (actors.workspace, actors.owner, clock[0].date())
        )
        workspace = session.get(DeliveryWorkspaceQuotaWindow, (actors.workspace, clock[0].date()))
        assert previous is not None and previous.reserved == previous.accepted == 0
        assert current is not None and current.reserved == 0 and current.accepted == 1
        assert workspace is not None and workspace.reserved == 0 and workspace.accepted == 1


def test_explicit_retry_obeys_active_pending_admission_ceiling(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    limits = replace(LIMITS, max_pending=1)
    first = prepare(
        repo,
        actors,
        report(runtime_engine, runtime_worker_engine, admin_engine, actors),
        limits=limits,
    )
    ready = approve(repo, actors, first)
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and jobs.mark_dispatch_started(ready.id, claim.lease_token)
    assert jobs.complete(ready.id, claim.lease_token, REJECTED)
    rejected = repo.get(actors.owner, ready.id)
    prepare(
        repo,
        actors,
        report(runtime_engine, runtime_worker_engine, admin_engine, actors),
        limits=limits,
    )
    with pytest.raises(DeliveryQuotaError):
        repo.retry(actors.owner, rejected.id, rejected.state_version, "too-many-pending", "a" * 64)


def test_durable_dispatch_marker_and_final_receipt_cannot_be_rewritten(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    from conceptflowai.delivery.models import DeliveryAttempt

    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(
        repo,
        actors,
        prepare(repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)),
    )
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and jobs.mark_dispatch_started(effect.id, claim.lease_token)
    with pytest.raises(DBAPIError), transaction(delivery_engine) as session:
        session.execute(
            update(DeliveryAttempt)
            .where(DeliveryAttempt.id == claim.attempt_id)
            .values(dispatch_started_at=None)
        )
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
    with pytest.raises(DBAPIError), transaction(delivery_engine) as session:
        session.execute(
            update(DeliveryAttempt)
            .where(DeliveryAttempt.id == claim.attempt_id)
            .values(state="NOT_ACCEPTED", receipt={"outcome": "not_accepted"})
        )
    assert repo.get(actors.owner, effect.id).state == "ACCEPTED"


def test_broker_rejects_forged_recipient_even_with_a_new_matching_payload_hash(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
) -> None:
    from sqlalchemy import insert

    from conceptflowai.workflows.documents import canonical_hash

    repo = DeliveryRepository(runtime_engine)
    effect = prepare(
        repo, actors, report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    )
    with transaction(admin_engine) as session:
        row = session.get(DeliveryEffect, effect.id)
        assert row is not None
        values = {
            column.name: getattr(row, column.name) for column in DeliveryEffect.__table__.columns
        }
        session.delete(row)
    values.update(
        id=uuid4(),
        idempotency_key="forged-recipient",
        effect_key="0" * 64,
        payload={**effect.payload, "recipient": "external@example.com"},
    )
    values["payload_hash"] = canonical_hash(values["payload"])
    with transaction(runtime_engine, actors.owner, actors.workspace) as session:
        session.execute(insert(DeliveryEffect).values(**values))
    with transaction(delivery_engine) as session:
        assert (
            session.scalar(text("SELECT delivery_source_authorized(:id)"), {"id": values["id"]})
            is False
        )


def test_dispatch_marker_rebases_a_claim_that_crossed_utc_midnight(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conceptflowai.delivery import repository as persistence

    source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    clock = [datetime.now(UTC).replace(hour=23, minute=59, second=50, microsecond=0)]
    monkeypatch.setattr(persistence, "_now", lambda session: clock[0])
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    effect = approve(repo, actors, prepare(repo, actors, source))
    previous_day = clock[0].date()
    clock[0] += timedelta(seconds=9)
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None
    clock[0] += timedelta(seconds=2)
    assert jobs.mark_dispatch_started(effect.id, claim.lease_token)
    assert jobs.complete(effect.id, claim.lease_token, ACCEPTED)
    with transaction(admin_engine) as session:
        previous = session.get(DeliveryQuotaWindow, (actors.workspace, actors.owner, previous_day))
        current = session.get(
            DeliveryQuotaWindow, (actors.workspace, actors.owner, clock[0].date())
        )
        workspace = session.get(DeliveryWorkspaceQuotaWindow, (actors.workspace, clock[0].date()))
        assert previous is not None and previous.reserved == previous.accepted == 0
        assert current is not None and current.reserved == 0 and current.accepted == 1
        assert workspace is not None and workspace.reserved == 0 and workspace.accepted == 1


@pytest.mark.parametrize("full_scope", ["actor", "workspace"])
def test_midnight_dispatch_marker_refuses_a_full_current_day_allowance(
    runtime_engine: Engine,
    runtime_worker_engine: Engine,
    delivery_engine: Engine,
    admin_engine: Engine,
    actors: Actors,
    monkeypatch: pytest.MonkeyPatch,
    full_scope: str,
) -> None:
    from conceptflowai.delivery import repository as persistence

    first_source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    second_source = report(runtime_engine, runtime_worker_engine, admin_engine, actors)
    clock = [datetime.now(UTC).replace(hour=23, minute=59, second=50, microsecond=0)]
    monkeypatch.setattr(persistence, "_now", lambda session: clock[0])
    limits = replace(
        LIMITS,
        daily_sends=1 if full_scope == "actor" else 2,
        workspace_daily_sends=1 if full_scope == "workspace" else 2,
    )
    repo, jobs = DeliveryRepository(runtime_engine), DeliveryJobs(delivery_engine)
    first = approve(repo, actors, prepare(repo, actors, first_source, limits=limits))
    clock[0] += timedelta(seconds=9)
    claim = jobs.claim(SENDER.identity_hash, "worker")
    assert claim is not None and claim.effect.id == first.id
    clock[0] += timedelta(seconds=1)
    second = approve(repo, actors, prepare(repo, actors, second_source, limits=limits))
    clock[0] += timedelta(seconds=1)
    assert not jobs.mark_dispatch_started(first.id, claim.lease_token)
    blocked = repo.get(actors.owner, first.id)
    attempt = repo.attempts(actors.owner, first.id)[0]
    assert blocked.state == "READY" and blocked.error_code == "DELIVERY_QUOTA_EXCEEDED"
    assert attempt.state == "CANCELLED" and attempt.dispatch_started_at is None
    assert not jobs.heartbeat(first.id, claim.lease_token)
    assert not jobs.complete(first.id, claim.lease_token, REJECTED)
    with transaction(admin_engine) as session:
        current = session.get(
            DeliveryQuotaWindow, (actors.workspace, actors.owner, clock[0].date())
        )
        workspace = session.get(DeliveryWorkspaceQuotaWindow, (actors.workspace, clock[0].date()))
        assert current is not None and current.reserved == 1 and current.accepted == 0
        assert workspace is not None and workspace.reserved == 1 and workspace.accepted == 0
    repo.cancel(actors.owner, second.id, second.state_version)
    reclaimed = jobs.claim(SENDER.identity_hash, "worker")
    assert reclaimed is not None and reclaimed.effect.id == first.id
    assert reclaimed.lease_epoch > claim.lease_epoch
    assert not jobs.mark_dispatch_started(first.id, claim.lease_token)
    assert jobs.mark_dispatch_started(first.id, reclaimed.lease_token)
    assert jobs.complete(first.id, reclaimed.lease_token, ACCEPTED)
