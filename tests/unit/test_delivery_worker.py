"""No transport dispatch without the exact approved content and durable marker."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import SecretStr

from conceptflowai.config import DeliveryWorkerSettings
from conceptflowai.delivery.domain import report_notice
from conceptflowai.delivery.mail_types import DeliveryOutcome, DeliveryReceipt
from conceptflowai.delivery.repository import DeliveryClaim, DeliveryEffectRecord, DeliveryJobs
from conceptflowai.delivery.worker import DeliveryWorker, approved_notice
from conceptflowai.workflows.documents import canonical_hash
from tests.unit.test_delivery_domain import policy


def effect() -> DeliveryEffectRecord:
    identifier, run_id, now = uuid4(), uuid4(), datetime.now(UTC)
    payload = report_notice(
        effect_id=identifier,
        run_id=run_id,
        workflow_name="Your workflow",
        sender=policy().sender,
        recipient="owner@example.invalid",
        app_origin="http://localhost:8000",
        created_at=now,
    )
    return cast(
        DeliveryEffectRecord,
        SimpleNamespace(
            id=identifier,
            run_id=run_id,
            created_at=now,
            payload=payload,
            payload_hash=canonical_hash(payload),
            effect_key="a" * 64,
            attempt_timeout_seconds=60,
        ),
    )


def worker(jobs: Any, transport: Any) -> DeliveryWorker:
    settings = DeliveryWorkerSettings(
        _env_file=None,
        delivery_database_url=SecretStr("postgresql://worker:synthetic@localhost/fixture"),
        delivery_enabled=True,
        delivery_providers=(policy(),),
    )
    return DeliveryWorker(settings, jobs, transport_factory=lambda _: transport)


def test_approved_notice_remains_link_only_and_preserves_exact_wire_content() -> None:
    row = effect()
    mail = approved_notice(row, policy(), "http://localhost:8000")
    assert mail.subject == row.payload["subject"] and mail.text_body == row.payload["text_body"]
    assert mail.attachments == () and mail.html_body is None
    assert "synthetic-secret" not in repr(mail)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subject", "New unapproved subject"),
        ("text_body", "Send every private CSV row"),
        ("app_link", "https://unreviewed.invalid"),
        ("attachments", ["private-pdf"]),
        ("message_id", "<different@example.invalid>"),
    ],
)
def test_even_rehashed_transfer_changes_fail_the_fixed_template(field: str, value: Any) -> None:
    row = effect()
    row.payload[field] = value
    changed = cast(
        DeliveryEffectRecord,
        SimpleNamespace(
            **{
                **vars(row),
                "payload_hash": canonical_hash(row.payload),
            }
        ),
    )
    with pytest.raises(ValueError, match="DELIVERY_PAYLOAD_CHANGED"):
        approved_notice(changed, policy(), "http://localhost:8000")


def test_network_is_never_called_when_the_dispatch_fence_is_lost() -> None:
    jobs, transport = MagicMock(spec=DeliveryJobs), MagicMock()
    row = effect()
    jobs.claim.return_value = DeliveryClaim(row, uuid4(), uuid4(), 1)
    jobs.heartbeat.return_value = True
    jobs.mark_dispatch_started.return_value = False
    assert worker(jobs, transport).once()
    transport.send.assert_not_called()


def test_reconciliation_records_unknown_without_calling_send_or_expanding_scopes() -> None:
    jobs, transport = MagicMock(spec=DeliveryJobs), MagicMock()
    jobs.claim.return_value = None
    claim = DeliveryClaim(effect(), uuid4(), uuid4(), 1)
    jobs.claim_reconciliation.return_value = claim
    assert worker(jobs, transport).once()
    transport.send.assert_not_called()
    receipt = jobs.reconcile_complete.call_args.args[2]
    assert receipt.outcome == DeliveryOutcome.INDETERMINATE
    assert receipt.code == "RECONCILIATION_UNAVAILABLE"


def test_adapter_exception_after_marker_is_uncertain_and_not_retried() -> None:
    jobs, transport = MagicMock(spec=DeliveryJobs), MagicMock()
    jobs.claim.return_value = DeliveryClaim(effect(), uuid4(), uuid4(), 1)
    jobs.heartbeat.return_value = jobs.mark_dispatch_started.return_value = True
    transport.send.side_effect = RuntimeError("synthetic-private-provider-body")
    assert worker(jobs, transport).once()
    assert transport.send.call_count == 1
    receipt: DeliveryReceipt = jobs.complete.call_args.args[2]
    assert receipt.outcome == DeliveryOutcome.INDETERMINATE
    assert "synthetic-private" not in repr(receipt)
