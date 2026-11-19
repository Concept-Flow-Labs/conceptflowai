"""Fenced email submission; uncertain sends never re-enter the send queue."""

from __future__ import annotations

import argparse
import signal
import threading
import time
from collections.abc import Callable
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.config import DeliveryWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.delivery.configuration import DeliveryProviderPolicy, transport_from_policy
from conceptflowai.delivery.domain import report_notice
from conceptflowai.delivery.mail_types import (
    DeliveryOutcome,
    DeliveryReceipt,
    MailPayload,
    MailTransport,
    SendRequest,
)
from conceptflowai.delivery.repository import DeliveryClaim, DeliveryEffectRecord, DeliveryJobs
from conceptflowai.delivery.service import sender_for_policy
from conceptflowai.workflows.documents import canonical_hash

TransportFactory = Callable[[DeliveryProviderPolicy], MailTransport]


def approved_notice(
    effect: DeliveryEffectRecord, policy: DeliveryProviderPolicy, app_origin: str
) -> MailPayload:
    expected = report_notice(
        effect_id=effect.id,
        run_id=effect.run_id,
        workflow_name="Your workflow",
        sender=policy.sender,
        recipient=effect.payload["recipient"],
        app_origin=app_origin,
        created_at=effect.created_at,
    )
    if expected != effect.payload or canonical_hash(expected) != effect.payload_hash:
        raise ValueError("DELIVERY_PAYLOAD_CHANGED")
    return MailPayload(
        sender=expected["sender"],
        recipient=expected["recipient"],
        subject=expected["subject"],
        text_body=expected["text_body"],
        message_id=expected["message_id"],
        created_at=effect.created_at,
    )


class DeliveryWorker:
    def __init__(
        self,
        settings: DeliveryWorkerSettings,
        jobs: DeliveryJobs,
        *,
        transport_factory: TransportFactory = transport_from_policy,
        stopping: threading.Event | None = None,
    ) -> None:
        self.settings, self.jobs, self.transport_factory = settings, jobs, transport_factory
        self.stopping = stopping or threading.Event()
        self.worker_id = "delivery-" + uuid4().hex

    def once(self) -> bool:
        for policy in self.settings.delivery_policies():
            if not policy.sender_verified:
                continue
            transport = self.transport_factory(policy)
            sender = sender_for_policy(policy, self.settings.app_public_origin)
            claim = self.jobs.claim(
                sender.identity_hash, self.worker_id, self.settings.delivery_lease_seconds
            )
            if claim is None:
                # Read-only reconciliation is a different claim kind. The
                # initial profiles cannot prove submission from a lost response
                # without extra provider-specific evidence/scopes. Preserve the
                # attention state; never treat this as authority to resend.
                reconciliation = self.jobs.claim_reconciliation(
                    sender.identity_hash, self.worker_id, self.settings.delivery_lease_seconds
                )
                if reconciliation is not None:
                    self.jobs.reconcile_complete(
                        reconciliation.effect.id,
                        reconciliation.lease_token,
                        DeliveryReceipt(
                            DeliveryOutcome.INDETERMINATE, code="RECONCILIATION_UNAVAILABLE"
                        ),
                    )
                    return True
                continue
            return self._send_claim(claim, policy, transport)
        return False

    def _send_claim(
        self, claim: DeliveryClaim, policy: DeliveryProviderPolicy, transport: MailTransport
    ) -> bool:
        try:
            payload = approved_notice(claim.effect, policy, self.settings.app_public_origin)
        except (ValueError, KeyError, TypeError):
            self.jobs.complete(
                claim.effect.id,
                claim.lease_token,
                DeliveryReceipt(DeliveryOutcome.NOT_ACCEPTED, code="DELIVERY_PAYLOAD_CHANGED"),
            )
            return True
        last_heartbeat = 0.0
        lost = False

        def cancelled() -> bool:
            nonlocal last_heartbeat, lost
            now = time.monotonic()
            if self.stopping.is_set() or lost:
                return True
            if now - last_heartbeat >= self.settings.delivery_heartbeat_seconds:
                last_heartbeat = now
                try:
                    lost = not self.jobs.heartbeat(
                        claim.effect.id,
                        claim.lease_token,
                        self.settings.delivery_lease_seconds,
                    )
                except (SQLAlchemyError, RuntimeRoleError):
                    lost = True
            return lost

        if cancelled():
            return True
        if not self.jobs.mark_dispatch_started(claim.effect.id, claim.lease_token):
            return True
        try:
            receipt = transport.send(
                SendRequest(
                    payload,
                    claim.effect.effect_key,
                    min(
                        claim.effect.attempt_timeout_seconds,
                        self.settings.delivery_timeout_seconds,
                    ),
                ),
                cancelled=cancelled,
            )
        except Exception:
            # After the durable marker, an unexpected adapter fault cannot
            # prove rejection. Retain uncertainty without raw exception IO.
            receipt = DeliveryReceipt(
                DeliveryOutcome.INDETERMINATE, code="DELIVERY_TRANSPORT_ERROR"
            )
        self.jobs.complete(claim.effect.id, claim.lease_token, receipt)
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--reconcile-once", action="store_true")
    arguments = parser.parse_args()
    settings = DeliveryWorkerSettings()
    engine = create_database_engine(settings.delivery_database_url.get_secret_value())
    stopping = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    jobs = DeliveryJobs(engine)
    worker = DeliveryWorker(settings, jobs, stopping=stopping)
    try:
        if arguments.reconcile_once:
            jobs.reap()
        elif arguments.once:
            worker.once()
        else:
            while not stopping.is_set():
                try:
                    jobs.reap()
                    worked = worker.once()
                except (SQLAlchemyError, RuntimeRoleError):
                    print("Delivery dependency unavailable.", flush=True)
                    worked = False
                if not worked:
                    stopping.wait(settings.delivery_poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
