"""Authenticated encryption for the broker-only, purge-bound SQL credential store.

Only ciphertext is persisted. The operator supplies the AES keyring to the
separate broker; an application database backup alone cannot decrypt tokens.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.sandbox.contract import decode_json, encode_json
from conceptflowai.sandbox.errors import SandboxError

MAX_SECRET_BYTES = 65_536


def _expiry(value: datetime | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ConnectorError("CONNECTOR_VAULT_INVALID")
    return value.astimezone(UTC).isoformat()


class VaultStore(Protocol):
    def load_credential(self, connection_id: UUID) -> Any: ...
    def save_credential(
        self,
        connection_id: UUID,
        *,
        ciphertext: bytes,
        nonce: bytes,
        key_id: str,
        expected_version: int | None,
        expires_at: datetime | None,
    ) -> Any: ...
    def delete_credential(
        self, connection_id: UUID, expected_version: int | None = None
    ) -> None: ...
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
    ) -> Any: ...
    def consume_oauth_state(
        self, state_hash: str, session_hash: str, user_id: UUID, connection_id: UUID
    ) -> Any: ...


@dataclass(frozen=True)
class CredentialScope:
    connection_id: UUID
    workspace_id: UUID
    owner_user_id: UUID
    provider: str


@dataclass(frozen=True)
class SecretValue:
    value: dict[str, Any] = field(repr=False)
    version: int
    expires_at: datetime | None


def state_digest(state: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{43,128}", state) is None:
        raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
    return hashlib.sha256(state.encode("ascii")).hexdigest()


class CredentialVault:
    def __init__(
        self,
        store: VaultStore,
        keys: Mapping[str, str | SecretStr],
        active_key_id: str,
    ) -> None:
        self.store, self.active_key_id = store, active_key_id
        self._keys: dict[str, bytes] = {}
        try:
            if not 1 <= len(keys) <= 10:
                raise ValueError
            for key_id, encoded in keys.items():
                if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id) is None:
                    raise ValueError
                text = encoded.get_secret_value() if isinstance(encoded, SecretStr) else encoded
                key = base64.b64decode(text, validate=True)
                if len(key) != 32:
                    raise ValueError
                self._keys[key_id] = key
            if active_key_id not in self._keys:
                raise ValueError
        except (ValueError, TypeError):
            raise ConnectorError("CONNECTOR_VAULT_KEY_INVALID") from None

    @staticmethod
    def _aad(scope: CredentialScope, purpose: str, **binding: Any) -> bytes:
        return encode_json(
            {
                "format": "connector-vault-v1",
                "connection_id": str(scope.connection_id),
                "workspace_id": str(scope.workspace_id),
                "owner_user_id": str(scope.owner_user_id),
                "provider": scope.provider,
                "purpose": purpose,
                **binding,
            },
            2048,
            "CONNECTOR_VAULT_INVALID",
        )

    @staticmethod
    def _scope_matches(record: Any, scope: CredentialScope) -> bool:
        return all(
            getattr(record, key, None) == value
            for key, value in (
                ("connection_id", scope.connection_id),
                ("workspace_id", scope.workspace_id),
                ("owner_user_id", scope.owner_user_id),
                ("provider", scope.provider),
            )
        )

    def _seal(self, value: dict[str, Any], aad: bytes) -> tuple[bytes, bytes, str]:
        try:
            if not isinstance(value, dict):
                raise ValueError
            plaintext = encode_json(value, MAX_SECRET_BYTES, "CONNECTOR_CREDENTIAL_INVALID")
            nonce = os.urandom(12)
            ciphertext = AESGCM(self._keys[self.active_key_id]).encrypt(nonce, plaintext, aad)
            return ciphertext, nonce, self.active_key_id
        except (SandboxError, ValueError, TypeError):
            raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID") from None

    def _open(self, record: Any, aad: bytes) -> dict[str, Any]:
        try:
            key = self._keys[record.key_id]
            if (
                not isinstance(record.nonce, bytes)
                or len(record.nonce) != 12
                or not isinstance(record.ciphertext, bytes)
                or len(record.ciphertext) > MAX_SECRET_BYTES + 16
            ):
                raise ValueError
            data = AESGCM(key).decrypt(record.nonce, record.ciphertext, aad)
            value = decode_json(data, MAX_SECRET_BYTES, "CONNECTOR_CREDENTIAL_INVALID")
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (InvalidTag, KeyError, AttributeError, ValueError, TypeError, SandboxError):
            raise ConnectorError("CONNECTOR_VAULT_INVALID") from None

    def load(self, scope: CredentialScope) -> SecretValue | None:
        record = self.store.load_credential(scope.connection_id)
        if record is None:
            return None
        if not self._scope_matches(record, scope) or type(record.version) is not int:
            raise ConnectorError("CONNECTOR_VAULT_INVALID")
        value = self._open(
            record,
            self._aad(
                scope, "credential", version=record.version, expires_at=_expiry(record.expires_at)
            ),
        )
        return SecretValue(value, record.version, record.expires_at)

    def save(
        self,
        scope: CredentialScope,
        value: dict[str, Any],
        *,
        expected_version: int | None,
        expires_at: datetime | None,
    ) -> SecretValue:
        version = 1 if expected_version is None else expected_version + 1
        if type(version) is not int or version < 1:
            raise ConnectorError("CONNECTOR_VAULT_INVALID")
        ciphertext, nonce, key_id = self._seal(
            value, self._aad(scope, "credential", version=version, expires_at=_expiry(expires_at))
        )
        record = self.store.save_credential(
            scope.connection_id,
            ciphertext=ciphertext,
            nonce=nonce,
            key_id=key_id,
            expected_version=expected_version,
            expires_at=expires_at,
        )
        if not self._scope_matches(record, scope) or record.version != version:
            raise ConnectorError("CONNECTOR_VAULT_INVALID")
        return SecretValue(value, version, expires_at)

    def delete(self, scope: CredentialScope, *, expected_version: int | None = None) -> None:
        self.store.delete_credential(scope.connection_id, expected_version=expected_version)

    def create_state(
        self,
        scope: CredentialScope,
        state: str,
        session_hash: str,
        value: dict[str, Any],
        expires_at: datetime,
    ) -> None:
        if re.fullmatch(r"[0-9a-f]{64}", session_hash) is None:
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        state_hash = state_digest(state)
        ciphertext, nonce, key_id = self._seal(
            value,
            self._aad(
                scope,
                "oauth_state",
                state_hash=state_hash,
                session_hash=session_hash,
                expires_at=_expiry(expires_at),
            ),
        )
        self.store.create_oauth_state(
            state_hash,
            session_hash,
            scope.connection_id,
            ciphertext=ciphertext,
            nonce=nonce,
            key_id=key_id,
            expires_at=expires_at,
        )

    def consume_state(
        self,
        scope: CredentialScope,
        state: str,
        session_hash: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        state_hash = state_digest(state)
        if re.fullmatch(r"[0-9a-f]{64}", session_hash) is None:
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        # The restricted SQL function consumes atomically and checks the live session.
        record = self.store.consume_oauth_state(
            state_hash, session_hash, scope.owner_user_id, scope.connection_id
        )
        if (
            record is None
            or not self._scope_matches(record, scope)
            or record.state_hash != state_hash
            or record.session_hash != session_hash
            or record.expires_at <= (now or datetime.now(UTC))
        ):
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        return self._open(
            record,
            self._aad(
                scope,
                "oauth_state",
                state_hash=state_hash,
                session_hash=session_hash,
                expires_at=_expiry(record.expires_at),
            ),
        )
