"""Encrypted SQL-record contracts; all credentials and stores are synthetic."""

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.repository import OAuthStateRecord, VaultRecord
from conceptflowai.connectors.vault import CredentialScope, CredentialVault, state_digest

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
KEY = base64.b64encode(bytes(range(32))).decode()
SESSION = "a" * 64


class MemoryStore:
    def __init__(self, scope: CredentialScope) -> None:
        self.scope = scope
        self.credentials: dict[UUID, VaultRecord] = {}
        self.states: dict[str, OAuthStateRecord] = {}
        self.lock_depth = 0
        self.events: list[str] = []

    @contextmanager
    def credential_lock(self, connection_id: Any) -> Iterator[None]:
        assert connection_id == self.scope.connection_id
        self.events.append("lock")
        self.lock_depth += 1
        try:
            yield
        finally:
            self.lock_depth -= 1
            self.events.append("unlock")

    def load_credential(self, connection_id: UUID) -> VaultRecord | None:
        return self.credentials.get(connection_id)

    def save_credential(
        self,
        connection_id: UUID,
        *,
        ciphertext: bytes,
        nonce: bytes,
        key_id: str,
        expected_version: int | None,
        expires_at: datetime | None,
    ) -> VaultRecord:
        previous = self.credentials.get(connection_id)
        if (previous.version if previous else None) != expected_version:
            raise ConnectorError("CONNECTOR_CREDENTIAL_CONFLICT")
        record = VaultRecord(
            connection_id,
            self.scope.workspace_id,
            self.scope.owner_user_id,
            self.scope.provider,
            ciphertext,
            nonce,
            key_id,
            1 if expected_version is None else expected_version + 1,
            expires_at,
        )
        self.credentials[connection_id] = record
        self.events.append("save")
        return record

    def delete_credential(self, connection_id: UUID, expected_version: int | None = None) -> None:
        self.credentials.pop(connection_id, None)
        self.events.append("delete")

    def create_oauth_state(
        self,
        state_hash: str,
        session_hash: str,
        connection_id: UUID,
        *,
        ciphertext: bytes,
        nonce: bytes,
        key_id: str,
        expires_at: datetime,
    ) -> None:
        self.states[state_hash] = OAuthStateRecord(
            state_hash,
            session_hash,
            connection_id,
            self.scope.workspace_id,
            self.scope.owner_user_id,
            self.scope.provider,
            ciphertext,
            nonce,
            key_id,
            expires_at,
        )

    def consume_oauth_state(
        self, state_hash: str, session_hash: str, user_id: UUID, connection_id: UUID
    ) -> OAuthStateRecord:
        record = self.states.get(state_hash)
        if (
            record is None
            or record.session_hash != session_hash
            or record.owner_user_id != user_id
            or record.connection_id != connection_id
        ):
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        return self.states.pop(state_hash)


def vault_fixture() -> tuple[CredentialScope, MemoryStore, CredentialVault]:
    scope = CredentialScope(uuid4(), uuid4(), uuid4(), "google_drive")
    store = MemoryStore(scope)
    return scope, store, CredentialVault(store, {"first": KEY}, "first")


def test_ciphertext_roundtrip_rotation_and_safe_reprs() -> None:
    scope, store, vault = vault_fixture()
    stored = vault.save(
        scope,
        {"access_token": "synthetic-private-token"},
        expected_version=None,
        expires_at=NOW + timedelta(hours=1),
    )
    record = store.credentials[scope.connection_id]
    assert b"synthetic-private-token" not in record.ciphertext
    assert len(record.nonce) == 12
    assert "synthetic-private-token" not in repr(stored)
    assert "ciphertext" not in repr(record)
    assert vault.load(scope) == stored
    rotated = vault.save(scope, {"access_token": "second"}, expected_version=1, expires_at=None)
    assert rotated.version == 2
    assert store.credentials[scope.connection_id].nonce != record.nonce
    assert vault.load(scope) == rotated
    vault.delete(scope)
    assert vault.load(scope) is None


@pytest.mark.parametrize(
    "field",
    [
        "connection_id",
        "workspace_id",
        "owner_user_id",
        "provider",
        "version",
        "expires_at",
        "ciphertext",
        "nonce",
        "key_id",
    ],
)
def test_tampered_ciphertext_or_authenticated_metadata_rejected(field: str) -> None:
    scope, store, vault = vault_fixture()
    vault.save(scope, {"access_token": "private"}, expected_version=None, expires_at=NOW)
    record = store.credentials[scope.connection_id]
    value: Any = {
        "provider": "teams",
        "version": 2,
        "expires_at": NOW + timedelta(days=1),
        "ciphertext": bytes([record.ciphertext[0] ^ 1]) + record.ciphertext[1:],
        "nonce": b"x" * 12,
        "key_id": "missing",
    }.get(field, uuid4())
    store.credentials[scope.connection_id] = replace(record, **{field: value})
    with pytest.raises(ConnectorError, match="could not complete") as error:
        vault.load(scope)
    assert error.value.code == "CONNECTOR_VAULT_INVALID"


def test_compare_and_swap_and_key_rotation() -> None:
    scope, store, vault = vault_fixture()
    vault.save(scope, {"access_token": "first"}, expected_version=None, expires_at=None)
    with pytest.raises(ConnectorError) as error:
        vault.save(scope, {"access_token": "collision"}, expected_version=None, expires_at=None)
    assert error.value.code == "CONNECTOR_CREDENTIAL_CONFLICT"
    next_key = base64.b64encode(bytes(reversed(range(32)))).decode()
    rotated = CredentialVault(store, {"first": KEY, "second": next_key}, "second")
    assert rotated.load(scope) is not None
    rotated.save(scope, {"access_token": "second"}, expected_version=1, expires_at=None)
    assert store.credentials[scope.connection_id].key_id == "second"
    assert CredentialVault(store, {"second": next_key}, "second").load(scope) is not None


@pytest.mark.parametrize("key", ["notbase64", "", base64.b64encode(b"too-short").decode()])
def test_invalid_keyring_rejected_without_secret_errors(key: str) -> None:
    scope, store, _ = vault_fixture()
    with pytest.raises(ConnectorError) as error:
        CredentialVault(store, {"first": key}, "first")
    assert error.value.code == "CONNECTOR_VAULT_KEY_INVALID"
    assert key not in str(error.value) or key == ""
    assert scope.connection_id not in store.credentials


def test_state_is_encrypted_session_bound_and_one_time() -> None:
    scope, store, vault = vault_fixture()
    state = "s" * 43
    vault.create_state(
        scope, state, SESSION, {"verifier": "private-verifier"}, NOW + timedelta(minutes=10)
    )
    record = store.states[state_digest(state)]
    assert b"private-verifier" not in record.ciphertext
    with pytest.raises(ConnectorError):
        vault.consume_state(scope, state, "b" * 64, now=NOW)
    assert vault.consume_state(scope, state, SESSION, now=NOW) == {"verifier": "private-verifier"}
    with pytest.raises(ConnectorError):
        vault.consume_state(scope, state, SESSION, now=NOW)


def test_expired_and_tampered_state_expiry_fail() -> None:
    scope, store, vault = vault_fixture()
    state = "s" * 43
    vault.create_state(scope, state, SESSION, {"verifier": "private"}, NOW)
    with pytest.raises(ConnectorError):
        vault.consume_state(scope, state, SESSION, now=NOW)
    vault.create_state(scope, state, SESSION, {"verifier": "private"}, NOW)
    record = store.states[state_digest(state)]
    store.states[record.state_hash] = replace(record, expires_at=NOW + timedelta(hours=1))
    with pytest.raises(ConnectorError) as error:
        vault.consume_state(scope, state, SESSION, now=NOW)
    assert error.value.code == "CONNECTOR_VAULT_INVALID"


@pytest.mark.parametrize(
    "value", [{"token": float("nan")}, {"token": "x" * 65_536}, {"token": {"bytes": b"secret"}}]
)
def test_non_json_or_oversized_plaintext_rejected(value: dict[str, Any]) -> None:
    scope, store, vault = vault_fixture()
    with pytest.raises(ConnectorError):
        vault.save(scope, value, expected_version=None, expires_at=None)
    assert not store.credentials
