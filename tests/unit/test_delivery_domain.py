"""Report notices expose only the exact reviewed link-only transfer."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.config import DeliveryWorkerSettings
from conceptflowai.delivery.configuration import DeliveryConfiguration, DeliveryProviderPolicy
from conceptflowai.delivery.domain import (
    DeliveryDecisionRequest,
    PrepareDeliveryRequest,
    StandingAuthorizationRequest,
    normalize_mailbox,
    payload_hash,
    report_notice,
)
from conceptflowai.delivery.mail_types import MailProfile
from conceptflowai.delivery.service import sender_for_policy


def policy(**changes: Any) -> DeliveryProviderPolicy:
    return DeliveryProviderPolicy(
        **{
            "id": "resend",
            "label": "Reviewed sender",
            "profile": MailProfile.RESEND,
            "sender": "reports@example.invalid",
            "sender_verified": True,
            "account_identity": "reviewed-test-account",
            "endpoint": "https://api.resend.com/emails",
            "allowed_origins": ("https://api.resend.com",),
            "api_key": SecretStr("synthetic-secret"),
            **changes,
        }
    )


def test_notice_contains_auth_required_app_link_and_no_bearer_or_attachment() -> None:
    effect_id, run_id = uuid4(), uuid4()
    result = report_notice(
        effect_id=effect_id,
        run_id=run_id,
        workflow_name="Sales",
        sender="reports@example.invalid",
        recipient="Owner@EXAMPLE.invalid",
        app_origin="http://localhost:8000",
        created_at=datetime.now(UTC),
    )
    assert result["recipient"] == "Owner@example.invalid"
    assert result["attachments"] == [] and result["html_body"] is None
    assert result["app_link"] == f"http://localhost:8000/app/runs/{run_id}"
    assert "Sign in" in result["text_body"] and "signature" not in result["text_body"].lower()
    assert (
        len(payload_hash(result)) == 64
        and result["message_id"] == f"<cfa.{effect_id.hex}@example.invalid>"
    )
    changed = {**result, "recipient": "Other@example.invalid"}
    assert payload_hash(result) != payload_hash(changed)


@pytest.mark.parametrize(
    "mailbox",
    [
        "a@example.invalid\r\nBcc:evil@example.invalid",
        "Name <a@example.invalid>",
        "a@example.invalid,b@example.invalid",
        "a..b@example.invalid",
        ".a@example.invalid",
        "a@bad-.invalid",
        "a@localhost",
        "a b@example.invalid",
    ],
)
def test_mailbox_header_injection_and_ambiguous_profiles_are_rejected(mailbox: str) -> None:
    with pytest.raises(ValueError):
        normalize_mailbox(mailbox)


@pytest.mark.parametrize(
    "origin",
    [
        "https://user:secret@example.invalid",
        "https://example.invalid/path",
        "http://example.invalid",
        "https://example.invalid?bearer=secret",
    ],
)
def test_notice_rejects_unreviewed_or_secret_bearing_application_origins(origin: str) -> None:
    with pytest.raises(ValueError):
        report_notice(
            effect_id=uuid4(),
            run_id=uuid4(),
            workflow_name="Report",
            sender="a@example.invalid",
            recipient="b@example.invalid",
            app_origin=origin,
            created_at=datetime.now(UTC),
        )


def test_sender_scope_binds_destination_but_allows_secret_rotation() -> None:
    initial = policy()
    rotated = policy(api_key=SecretStr("rotated-synthetic-secret"))
    assert initial.sender_identity_hash == rotated.sender_identity_hash
    assert (
        sender_for_policy(initial, "https://localhost:8000").identity_hash
        != sender_for_policy(initial, "https://localhost:8001").identity_hash
    )
    assert (
        initial.sender_identity_hash
        != policy(account_identity="other-account").sender_identity_hash
    )
    for text in (repr(initial), initial.model_dump_json()):
        assert "synthetic-secret" not in text


@pytest.mark.parametrize(
    "changes",
    [
        {"endpoint": "https://unapproved.invalid/emails"},
        {"api_key": SecretStr("synthetic-secret\ninvalid")},
        {"sender": "Sender@example.INVALID"},
    ],
)
def test_operator_profile_fails_closed_without_leaking_credentials(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as caught:
        policy(**changes)
    assert "synthetic-secret" not in str(caught.value)


@pytest.mark.parametrize(
    "model,payload",
    [
        (PrepareDeliveryRequest, {"provider_id": "resend", "recipient": "other@example.invalid"}),
        (PrepareDeliveryRequest, {"provider_id": "resend", "attachments": ["private-pdf"]}),
        (
            DeliveryDecisionRequest,
            {"decision": "approve", "payload_hash": "a" * 64, "sender": "other"},
        ),
        (
            StandingAuthorizationRequest,
            {
                "provider_id": "resend",
                "revision": 1,
                "execution_hash": "a" * 64,
                "allow_report_link_processing": False,
            },
        ),
    ],
)
def test_command_allowlists_do_not_allow_model_or_client_to_change_transfer_scope(
    model: Any, payload: Any
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_worker_configuration_is_separate_and_defaults_never_enable_sends() -> None:
    assert DeliveryConfiguration(_env_file=None).delivery_policies() == ()
    settings = DeliveryWorkerSettings(
        _env_file=None,
        delivery_database_url=SecretStr(
            "postgresql://worker:synthetic-private-password@localhost/fixture"
        ),
    )
    assert not settings.delivery_enabled and "synthetic-private-password" not in repr(settings)


@pytest.mark.parametrize("consent", [1, "true", None, False])
def test_standing_consent_requires_explicit_true_boolean(consent: Any) -> None:
    with pytest.raises(ValidationError):
        StandingAuthorizationRequest.model_validate(
            {
                "provider_id": "resend",
                "revision": 1,
                "execution_hash": "a" * 64,
                "allow_report_link_processing": consent,
            }
        )


def test_api_preview_preserves_exact_canonical_payload_hash() -> None:
    from conceptflowai.api.deliveries import DeliveryPayloadView

    payload = report_notice(
        effect_id=uuid4(),
        run_id=uuid4(),
        workflow_name="Your workflow",
        sender="a@example.invalid",
        recipient="b@example.invalid",
        app_origin="http://localhost:8000",
        created_at=datetime.now(UTC),
    )
    exposed = DeliveryPayloadView.model_validate(payload).model_dump(mode="json")
    assert exposed == payload and payload_hash(exposed) == payload_hash(payload)
