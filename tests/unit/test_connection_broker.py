import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import SecretStr

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE
from conceptflowai.connections.broker import ImapReadBroker, SourceAuthority
from conceptflowai.connections.configuration import ImapConnectionPolicy
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.source_types import (
    ImapSourcePolicy,
    SourceAttachment,
    SourceCursor,
    SourceError,
    SourceItem,
    SourcePage,
    SourceReceipt,
)

NOW = datetime(2026, 11, 19, 5, tzinfo=UTC)
DATA = b"region,revenue\nNorth,1.20\n"


def harness(*, page: bool = False) -> tuple[ImapReadBroker, Mock, Mock, SourceItem]:
    policy = ImapConnectionPolicy(
        id="fixture",
        label="Fixture mailbox",
        workspace_id=uuid4(),
        owner_user_id=uuid4(),
        source=ImapSourcePolicy(
            host="mail.example.test",
            port=993,
            folder="Reports",
            account_identity="fixture-account",
            username="fixture-user",
            credential="private-fixture-secret",
            auth="plain",
            allowed_servers=(("mail.example.test", 993),),
        ),
    )
    transport = Mock(spec=ImapSource)
    transport.source_identity = ImapSource(policy.source).source_identity
    authority = SourceAuthority(
        workspace_id=policy.workspace_id,
        actor_user_id=policy.owner_user_id,
        connection_id=uuid4(),
        collection_id=uuid4(),
        collection_policy_hash="a" * 64,
        job_id=uuid4(),
        lease_token=uuid4(),
        policy_hash=policy.binding_hash(),
        source_identity=transport.source_identity,
        connection_version=1,
        revocation_generation=1,
        credential_version=1,
        expires_at=NOW + timedelta(seconds=60),
        active=True,
        role="owner",
        inflight_uid=None if page else 42,
        uidvalidity=None if page else 7,
        page_available=page,
    )
    checkpoint = Mock(return_value=authority)
    item = SourceItem(transport.source_identity, 7, 42, len(DATA) + 100)
    receipt = SourceReceipt(
        transport.source_identity,
        policy.source.account_identity,
        policy.source.folder,
        7,
        42,
        "2",
        hashlib.sha256(DATA).hexdigest(),
        len(DATA),
    )
    transport.read_item.return_value = (
        SourceAttachment("sales.csv", CSV_MEDIA_TYPE, DATA, receipt),
    )
    transport.capture_cursor.return_value = SourceCursor(transport.source_identity, 7, 43)
    transport.list_page.return_value = SourcePage(
        (item,), SourceCursor(transport.source_identity, 7, 43), 42
    )
    return (
        ImapReadBroker(policy, authority, checkpoint, transport=transport, clock=lambda: NOW),
        transport,
        checkpoint,
        item,
    )


def test_read_is_fenced_before_and_after_io_and_preserves_exact_receipt() -> None:
    broker, transport, checkpoint, item = harness()
    result = broker.read_item(item)
    assert result[0].data == DATA and result[0].receipt.uid == 42
    assert checkpoint.call_count == 2
    transport.read_item.assert_called_once()
    assert "private-fixture-secret" not in repr(broker.policy)
    assert str(broker.authority.lease_token) not in repr(broker.authority)


@pytest.mark.parametrize(
    "field,value",
    [
        ("workspace_id", uuid4()),
        ("actor_user_id", uuid4()),
        ("connection_id", uuid4()),
        ("collection_id", uuid4()),
        ("collection_policy_hash", "b" * 64),
        ("lease_token", uuid4()),
        ("job_id", uuid4()),
        ("connection_version", 2),
        ("credential_version", 2),
        ("revocation_generation", 2),
        ("active", False),
        ("role", "viewer"),
        ("role", "operator"),
        ("policy_hash", "b" * 64),
        ("source_identity", "b" * 64),
    ],
)
def test_changed_durable_authority_prevents_provider_io(field: str, value: Any) -> None:
    broker, transport, checkpoint, item = harness()
    checkpoint.return_value = replace(broker.authority, **{field: value})
    with pytest.raises(SourceError, match="SOURCE_AUTHORIZATION_REVOKED"):
        broker.read_item(item)
    transport.read_item.assert_not_called()


def test_revocation_during_read_discards_bytes_without_retry() -> None:
    broker, transport, checkpoint, item = harness()
    checkpoint.side_effect = [broker.authority, replace(broker.authority, active=False)]
    with pytest.raises(SourceError, match="SOURCE_AUTHORIZATION_REVOKED"):
        broker.read_item(item)
    transport.read_item.assert_called_once()


def test_expired_or_unbounded_lease_prevents_provider_io() -> None:
    for expiration in (NOW, NOW + timedelta(seconds=61)):
        broker, transport, checkpoint, item = harness()
        broker.authority = replace(broker.authority, expires_at=expiration)
        checkpoint.return_value = broker.authority
        with pytest.raises(SourceError, match="SOURCE_LEASE_EXPIRED"):
            broker.read_item(item)
        transport.read_item.assert_not_called()


def test_checkpoint_failure_is_safe_and_never_retries_provider() -> None:
    broker, transport, checkpoint, item = harness()
    checkpoint.side_effect = RuntimeError("private-fixture-secret")
    with pytest.raises(SourceError, match="SOURCE_AUTHORIZATION_UNAVAILABLE") as caught:
        broker.read_item(item)
    assert "private-fixture-secret" not in str(caught.value)
    transport.read_item.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("uid", 43),
        ("uidvalidity", 8),
        ("source_identity", "b" * 64),
        ("account_identity", "other-account"),
        ("folder", "Other"),
        ("sha256", "b" * 64),
        ("size_bytes", 1),
        ("provider", "other"),
    ],
)
def test_receipts_cannot_substitute_another_source_or_bytes(field: str, value: object) -> None:
    broker, transport, _, item = harness()
    attachment = transport.read_item.return_value[0]
    transport.read_item.return_value = (
        replace(attachment, receipt=replace(attachment.receipt, **{field: value})),
    )
    with pytest.raises(SourceError, match="SOURCE_RECEIPT_INVALID"):
        broker.read_item(item)


def test_secret_rotation_keeps_account_binding_but_fences_old_credential_lease() -> None:
    broker, transport, _, item = harness()
    source = broker.policy.source.model_copy(
        update={"credential": SecretStr("rotated-fixture-secret")}
    )
    changed = broker.policy.model_copy(update={"source": source, "credential_version": 2})
    assert changed.binding_hash() == broker.policy.binding_hash()
    broker.policy = changed
    with pytest.raises(SourceError, match="SOURCE_AUTHORIZATION_REVOKED"):
        broker.read_item(item)
    transport.read_item.assert_not_called()


def test_foreign_cursor_or_item_cannot_cross_connection() -> None:
    broker, transport, _, item = harness()
    with pytest.raises(SourceError, match="SOURCE_RECEIPT_INVALID"):
        broker.read_item(replace(item, source_identity="b" * 64))
    transport.read_item.assert_not_called()
    broker, transport, _, _ = harness(page=True)
    with pytest.raises(SourceError, match="SOURCE_RECEIPT_INVALID"):
        broker.list_page(SourceCursor("b" * 64, 7, 1))
    transport.list_page.assert_not_called()
    transport.list_page.return_value = replace(
        transport.list_page.return_value, next_cursor=SourceCursor("b" * 64, 7, 43)
    )
    with pytest.raises(SourceError, match="SOURCE_RECEIPT_INVALID"):
        broker.list_page()


def test_one_reserved_operation_cannot_be_reused_for_another_provider_read() -> None:
    broker, transport, _, item = harness()
    broker.read_item(item)
    with pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
        broker.read_item(item)
    transport.read_item.assert_called_once()
    with pytest.raises(SourceError, match="SOURCE_ACTION_FORBIDDEN"):
        broker.list_page()
    broker, transport, _, _ = harness(page=True)
    broker.list_page()
    with pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
        broker.list_page()
    transport.list_page.assert_called_once()
    assert transport.list_page.call_args.kwargs["limit"] == 5


def test_durable_remaining_byte_limit_covers_all_attachments_in_reserved_message() -> None:
    broker, transport, checkpoint, item = harness()
    broker.authority = replace(broker.authority, max_bytes=len(DATA))
    checkpoint.return_value = broker.authority
    attachment = transport.read_item.return_value[0]
    transport.read_item.return_value = (
        attachment,
        replace(attachment, receipt=replace(attachment.receipt, part="3")),
    )
    with pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
        broker.read_item(item)
    transport.read_item.assert_called_once()


def test_durable_remaining_budget_is_not_reset_by_a_new_broker() -> None:
    broker, transport, checkpoint, item = harness()
    broker.authority = replace(broker.authority, max_messages=0, max_bytes=0, page_available=False)
    checkpoint.return_value = broker.authority
    with pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
        broker.read_item(item)
    transport.read_item.assert_not_called()


def test_same_token_lease_extension_does_not_extend_current_operation_deadline() -> None:
    broker, transport, checkpoint, item = harness()
    broker.authority = replace(broker.authority, expires_at=NOW + timedelta(seconds=30))
    checkpoint.return_value = replace(broker.authority, expires_at=NOW + timedelta(seconds=45))
    assert broker.read_item(item)[0].data == DATA
    broker.clock = lambda: NOW + timedelta(seconds=31)
    with pytest.raises(SourceError, match="SOURCE_LEASE_EXPIRED"):
        broker.read_item(item)
    transport.read_item.assert_called_once()


def test_new_only_bootstrap_cannot_read_historical_pages_or_bodies() -> None:
    broker, transport, checkpoint, item = harness()
    broker.authority = replace(broker.authority, mode="bootstrap")
    checkpoint.return_value = broker.authority
    with pytest.raises(SourceError, match="SOURCE_ACTION_FORBIDDEN"):
        broker.list_page()
    with pytest.raises(SourceError, match="SOURCE_ACTION_FORBIDDEN"):
        broker.read_item(item)
    transport.list_page.assert_not_called()
    transport.read_item.assert_not_called()


def test_bootstrap_is_one_read_only_cursor_capture_and_cannot_substitute_account() -> None:
    broker, transport, checkpoint, _ = harness(page=True)
    broker.authority = replace(broker.authority, mode="bootstrap", max_messages=0)
    checkpoint.return_value = broker.authority
    assert broker.capture_cursor().next_uid == 43
    with pytest.raises(SourceError, match="SOURCE_PROVIDER_LIMIT"):
        broker.capture_cursor()
    transport.capture_cursor.assert_called_once()
    transport.read_item.assert_not_called()
    transport.list_page.assert_not_called()
    broker, transport, checkpoint, _ = harness(page=True)
    broker.authority = replace(broker.authority, mode="bootstrap")
    checkpoint.return_value = broker.authority
    transport.capture_cursor.return_value = SourceCursor("b" * 64, 7, 1)
    with pytest.raises(SourceError, match="SOURCE_RECEIPT_INVALID"):
        broker.capture_cursor()


@pytest.mark.parametrize("field,value", [("inflight_uid", 43), ("uidvalidity", 8)])
def test_reserved_message_cannot_authorize_another_uid_or_epoch(field: str, value: int) -> None:
    broker, transport, checkpoint, item = harness()
    broker.authority = (
        replace(broker.authority, inflight_uid=value)
        if field == "inflight_uid"
        else replace(broker.authority, uidvalidity=value)
    )
    checkpoint.return_value = broker.authority
    with pytest.raises(SourceError, match="SOURCE_ACTION_FORBIDDEN"):
        broker.read_item(item)
    transport.read_item.assert_not_called()
