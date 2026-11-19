"""Mailbox identity survives auth rotation; complete grant policy remains pinned."""

from uuid import uuid4

import pytest
from pydantic import SecretStr

from conceptflowai.connections.configuration import ImapConnectionPolicy
from conceptflowai.connections.imap import ImapSource
from conceptflowai.connections.source_types import ImapSourcePolicy


def _source(**updates: object) -> ImapSourcePolicy:
    values: dict[str, object] = {
        "host": "imap.fixture.invalid",
        "port": 993,
        "folder": "Reports",
        "account_identity": "synthetic-account",
        "username": "fixture@example.test",
        "credential": SecretStr("synthetic-test-credential-never-dispatched"),
        "auth": "plain",
        "allowed_servers": (("imap.fixture.invalid", 993),),
    }
    values.update(updates)
    values["allowed_servers"] = ((values["host"], values["port"]),)
    return ImapSourcePolicy.model_validate(values)


@pytest.mark.parametrize("change", [{"auth": "xoauth2"}, {"policy_version": "imap-readonly-v2"}])
def test_auth_policy_rotation_preserves_receipt_namespace_but_requires_new_review(
    change: dict[str, object],
) -> None:
    first, changed = _source(), _source(**change)
    assert ImapSource(first).source_identity == ImapSource(changed).source_identity
    common = {
        "id": "fixture",
        "label": "Synthetic IMAP",
        "workspace_id": uuid4(),
        "owner_user_id": uuid4(),
    }
    original = ImapConnectionPolicy.model_validate({**common, "source": first})
    rotated = ImapConnectionPolicy.model_validate({**common, "source": changed})
    assert original.binding_hash() != rotated.binding_hash()


@pytest.mark.parametrize(
    "change",
    [
        {"host": "other.fixture.invalid"},
        {"port": 1993},
        {"folder": "Other reports"},
        {"account_identity": "other-synthetic-account"},
        {"username": "other@example.test"},
    ],
)
def test_account_resource_changes_have_different_receipt_namespaces(
    change: dict[str, object],
) -> None:
    assert ImapSource(_source()).source_identity != ImapSource(_source(**change)).source_identity


def test_secret_rotation_alone_never_changes_mailbox_identity() -> None:
    changed = _source(credential=SecretStr("another-synthetic-test-credential"))
    assert ImapSource(_source()).source_identity == ImapSource(changed).source_identity
