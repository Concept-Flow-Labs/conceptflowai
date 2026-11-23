"""Separate local connector authority, encrypted credentials and bounded egress.

The capability socket carries opaque effect references, never operator secrets.
Same-UID processes remain inside the local development trust boundary; this is
not a claim of production host isolation or live-provider certification.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import hmac
import importlib.metadata
import json
import os
import platform
import re
import secrets
import select
import socket
import socketserver
import ssl
import stat
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from jsonschema import Draft202012Validator
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from conceptflowai.connectors import database
from conceptflowai.connectors.adapters import (
    google,
    http,
    hubspot,
    microsoft,
    notion,
    salesforce,
    slack,
)
from conceptflowai.connectors.catalog import catalog_hash, get_operation
from conceptflowai.connectors.configuration import DATABASE_PROVIDERS, PROVIDERS, ConnectorPolicy
from conceptflowai.connectors.contracts import AdapterResult, ConnectorError, RequestPlan, Response
from conceptflowai.connectors.oauth import (
    OAuthClientConfiguration,
    OAuthService,
    encode_static_credential,
)
from conceptflowai.connectors.projection import project_result
from conceptflowai.connectors.transport import ConnectorHttpTransport
from conceptflowai.connectors.vault import CredentialScope, CredentialVault
from conceptflowai.sandbox.client import capability_path, receive_frame, send_frame
from conceptflowai.sandbox.contract import MAX_FRAME_BYTES, decode_json, encode_json
from conceptflowai.sandbox.errors import SandboxError
from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.schema_compatibility import is_schema_assignable
from conceptflowai.workflows.validation import _input_schema_issues

PROTOCOL_VERSION = "connector-broker-v1"
_TRUSTED_HELPER_FILES = (
    "workflows/documents.py",
    "workflows/validation.py",
    "workflows/schema_compatibility.py",
    "sandbox/__init__.py",
    "sandbox/client.py",
    "sandbox/contract.py",
    "sandbox/errors.py",
    "process_safety.py",
    "db.py",
)
_DEPENDENCY_DISTRIBUTIONS = (
    "authlib",
    "cryptography",
    "httpx",
    "sqlalchemy",
    "pydantic",
    "pydantic-core",
    "pydantic-settings",
    "jsonschema",
    "psutil",
    "psycopg",
    "psycopg-binary",
    "mysql-connector-python",
    "pymysql",
    "mssql-python",
    "mssql-python-rs",
    "mssql-python-odbc",
    "oracledb",
    "pymongo",
    "dnspython",
    "redis",
)
_ADAPTERS: dict[str, Any] = {
    "google_drive": google,
    "google_sheets": google,
    "onedrive": microsoft,
    "sharepoint": microsoft,
    "teams": microsoft,
    "slack": slack,
    "notion": notion,
    "salesforce": salesforce,
    "hubspot": hubspot,
    "http": http,
    "webhook": http,
}


class BrokerSettings(BaseSettings):
    """The broker has its own env profile and never imports application Settings."""

    model_config = SettingsConfigDict(
        env_file=".env.connectors",
        extra="ignore",
        hide_input_in_errors=True,
    )
    connectors_enabled: bool = False
    connector_database_url: SecretStr = Field(default=SecretStr(""), repr=False)
    connector_socket_path: Path = Path(".secrets/connectors/broker.sock")
    connector_policies: tuple[ConnectorPolicy, ...] = ()
    connector_oauth_clients: tuple[OAuthClientConfiguration, ...] = Field(default=(), repr=False)
    connector_vault_keys: dict[str, SecretStr] = Field(default_factory=dict, repr=False)
    connector_vault_active_key: str = ""
    connector_secrets: dict[str, SecretStr] = Field(default_factory=dict, repr=False)


class BrokerAuthority(Protocol):
    def oauth_state_context(
        self, state_hash: str, session_hash: str, owner_user_id: UUID
    ) -> dict[str, Any]: ...
    def authorize_effect(
        self, effect_id: UUID, attempt_id: UUID, lease_token: UUID
    ) -> dict[str, Any]: ...
    def mark_dispatch(
        self, effect_id: UUID, attempt_id: UUID, lease_token: UUID, dispatch_token: UUID
    ) -> dict[str, Any]: ...
    def settle_effect(
        self,
        effect_id: UUID,
        attempt_id: UUID,
        lease_token: UUID,
        dispatch_token: UUID,
        state: Literal["SUCCEEDED", "FAILED", "UNKNOWN"],
        result: Any = None,
        error_code: str | None = None,
    ) -> dict[str, Any]: ...
    def authorize_connection(
        self,
        connection_id: UUID,
        *,
        owner_user_id: UUID | None = None,
        workspace_id: UUID | None = None,
        session_hash: str | None = None,
        allow_draft: bool = False,
    ) -> Any: ...
    def credential_lock(self, connection_id: Any) -> AbstractContextManager[None]: ...


class BrokerTransport(Protocol):
    def execute(
        self,
        plan: RequestPlan,
        policy: ConnectorPolicy,
        *,
        auth_headers: Mapping[str, str] | None = None,
        write: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> Response: ...


def dependency_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {
        "python": platform.python_version(),
        "openssl": ssl.OPENSSL_VERSION,
    }
    for name in _DEPENDENCY_DISTRIBUTIONS:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def implementation_digest() -> str:
    """Pin connector code, imported boundary helpers and dependencies, no config."""
    digest = hashlib.sha256()
    root = files("conceptflowai.connectors")

    def visit(directory: Any, prefix: str = "") -> None:
        for item in sorted(directory.iterdir(), key=lambda child: child.name):
            relative = prefix + item.name
            if item.is_dir() and item.name != "__pycache__":
                visit(item, relative + "/")
            elif item.is_file() and item.name.endswith((".py", ".json")):
                data = item.read_bytes()
                digest.update(relative.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)

    visit(root)
    # These imported helpers execute inside the broker/driver-child authority.
    # Explicit files avoid hashing unrelated application code or private state.
    package = files("conceptflowai")
    for relative in _TRUSTED_HELPER_FILES:
        data = package.joinpath(relative).read_bytes()
        name = "trusted-helper/" + relative
        digest.update(name.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    digest.update(json.dumps(dependency_versions(), sort_keys=True).encode())
    return digest.hexdigest()


def _scope(connection: Mapping[str, Any]) -> CredentialScope:
    return CredentialScope(
        UUID(str(connection["id"])),
        UUID(str(connection["workspace_id"])),
        UUID(str(connection["owner_user_id"])),
        connection["provider"],
    )


def _effect_hash(effect: Mapping[str, Any]) -> str:
    # Keep the canonical format independent of application DB/runtime imports.
    return canonical_hash(
        {
            "format": "connector-effect-v1",
            "operation_id": effect["operation_id"],
            "operation_version": 1,
            "connection_id": str(effect["connection_id"]),
            "connection_version": effect["connection_version"],
            "grant_generation": effect["grant_generation"],
            "scope_hash": effect["scope_hash"],
            "policy_hash": effect["policy_hash"],
            "arguments": effect["arguments"],
            "output_schema": effect["output_schema"],
            "result_pointer": effect["result_pointer"],
            "catalog_hash": effect["catalog_hash"],
            "broker_digest": effect["broker_digest"],
        }
    )


def _redact_credentials(value: Any, sensitive: tuple[str, ...]) -> Any:
    """Strip actual credential echoes before user-selected result projection."""
    if isinstance(value, str):
        for secret in sorted(set(sensitive), key=len, reverse=True):
            if secret:
                value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, list):
        return [_redact_credentials(item, sensitive) for item in value]
    if isinstance(value, dict):
        return {
            key: _redact_credentials(item, sensitive)
            for key, item in value.items()
            if not any(secret and secret in key for secret in sensitive)
        }
    return value


class ConnectorBroker:
    def __init__(
        self,
        authority: BrokerAuthority,
        policies: tuple[ConnectorPolicy, ...],
        *,
        vault: CredentialVault | None = None,
        oauth: OAuthService | None = None,
        credentials: Mapping[str, SecretStr] | None = None,
        transport: BrokerTransport | None = None,
        digest: Callable[[], str] = implementation_digest,
    ) -> None:
        if len(policies) > 100 or len({p.id for p in policies}) != len(policies):
            raise ConnectorError("CONNECTOR_POLICY_INVALID")
        self.authority, self.policies = authority, {p.id: p for p in policies}
        self.vault, self.oauth = vault, oauth
        self._credentials = dict(credentials or {})
        self.transport = transport or ConnectorHttpTransport()
        self._digest = digest
        self.digest = digest()
        self.catalog_digest = catalog_hash()

    def _installed(self) -> None:
        if self._digest() != self.digest or catalog_hash() != self.catalog_digest:
            raise ConnectorError("CONNECTOR_IMPLEMENTATION_CHANGED")

    def readiness(self) -> dict[str, Any]:
        self._installed()
        return {
            "ready": True,
            "protocol_version": PROTOCOL_VERSION,
            "catalog_hash": self.catalog_digest,
            "implementation_digest": self.digest,
            "providers": {
                provider: {
                    "available": provider not in DATABASE_PROVIDERS
                    or database.driver_available(provider),
                    "oauth_configured": bool(self.oauth and provider in self.oauth.clients),
                }
                for provider in sorted(PROVIDERS)
            },
            "versions": dependency_versions(),
        }

    def public_policies(self, owner_user_id: UUID, workspace_id: UUID) -> list[dict[str, Any]]:
        self._installed()
        return [
            {
                **policy.model_dump(mode="json", exclude={"credential_ref"}),
                "policy_hash": policy.binding_hash(),
            }
            for policy in self.policies.values()
            if policy.owner_user_id == owner_user_id and policy.workspace_id == workspace_id
        ]

    def _policy(self, connection: Mapping[str, Any]) -> ConnectorPolicy:
        policy = self.policies.get(connection.get("policy_id", ""))
        if (
            policy is None
            or policy.binding_hash() != connection.get("policy_hash")
            or (
                str(policy.owner_user_id) != str(connection.get("owner_user_id"))
                or str(policy.workspace_id) != str(connection.get("workspace_id"))
                or policy.provider != connection.get("provider")
                or policy.credential_version != connection.get("credential_version")
            )
        ):
            raise ConnectorError("CONNECTOR_POLICY_CHANGED")
        return policy

    def _connection(
        self,
        connection_id: UUID,
        owner_user_id: UUID,
        workspace_id: UUID,
        session_hash: str,
    ) -> tuple[dict[str, Any], ConnectorPolicy]:
        self._installed()
        if re.fullmatch(r"[0-9a-f]{64}", session_hash) is None:
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        connection = self.authority.authorize_connection(
            connection_id,
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            session_hash=session_hash,
            allow_draft=True,
        )
        if not isinstance(connection, dict):
            raise ConnectorError("CONNECTOR_AUTHORITY_INVALID")
        return connection, self._policy(connection)

    def oauth_start(
        self, connection_id: UUID, owner_user_id: UUID, workspace_id: UUID, session_hash: str
    ) -> dict[str, Any]:
        connection, policy = self._connection(
            connection_id, owner_user_id, workspace_id, session_hash
        )
        if connection.get("credential_source") != "oauth" or self.oauth is None:
            raise ConnectorError("CONNECTOR_OAUTH_UNAVAILABLE")
        return self.oauth.start(_scope(connection), policy, session_hash)

    def oauth_finish(
        self,
        connection_id: UUID,
        owner_user_id: UUID,
        workspace_id: UUID,
        session_hash: str,
        state: str,
        code: str,
    ) -> dict[str, Any]:
        connection, policy = self._connection(
            connection_id, owner_user_id, workspace_id, session_hash
        )
        if connection.get("credential_source") != "oauth" or self.oauth is None:
            raise ConnectorError("CONNECTOR_OAUTH_UNAVAILABLE")
        return self.oauth.finish(_scope(connection), policy, session_hash, state, code)

    def connection_status(
        self, connection_id: UUID, owner_user_id: UUID, workspace_id: UUID, session_hash: str
    ) -> dict[str, Any]:
        connection, policy = self._connection(
            connection_id, owner_user_id, workspace_id, session_hash
        )
        if connection.get("credential_source") == "oauth":
            authenticated = bool(
                self.oauth and self.oauth.authenticated(_scope(connection), policy)
            )
        else:
            authenticated = policy.auth_mode == "none" or policy.credential_ref in self._credentials
        return {
            "connection_id": str(connection_id),
            "provider": policy.provider,
            "authenticated": authenticated,
        }

    def oauth_finish_callback(
        self, state: str, code: str, owner_user_id: UUID, session_hash: str
    ) -> dict[str, Any]:
        from conceptflowai.connectors.vault import state_digest

        if re.fullmatch(r"[0-9a-f]{64}", session_hash) is None:
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID")
        context = self.authority.oauth_state_context(
            state_digest(state), session_hash, owner_user_id
        )
        try:
            return self.oauth_finish(
                UUID(str(context["id"])),
                owner_user_id,
                UUID(str(context["workspace_id"])),
                session_hash,
                state,
                code,
            )
        except (ValueError, TypeError, KeyError):
            raise ConnectorError("CONNECTOR_OAUTH_STATE_INVALID") from None

    def _credential(self, connection: Mapping[str, Any], policy: ConnectorPolicy) -> str:
        if connection.get("credential_source") == "oauth":
            if self.oauth is None:
                raise ConnectorError("CONNECTOR_OAUTH_UNAVAILABLE")
            return self.oauth.credential(_scope(connection), policy).get_secret_value()
        if policy.auth_mode == "none":
            return ""
        if policy.credential_ref is None or policy.credential_ref not in self._credentials:
            raise ConnectorError("CONNECTOR_CREDENTIAL_UNAVAILABLE")
        return encode_static_credential(self._credentials[policy.credential_ref])

    @staticmethod
    def _headers(policy: ConnectorPolicy, credential: str) -> dict[str, str]:
        if policy.auth_mode in {"bearer", "oauth2"}:
            return {"Authorization": "Bearer " + credential}
        if policy.auth_mode == "api_key":
            return {"X-API-Key": credential}
        if policy.auth_mode == "basic":
            try:
                value = decode_json(credential.encode(), 65_536, "CONNECTOR_CREDENTIAL_INVALID")
                if (
                    not isinstance(value, dict)
                    or set(value) != {"username", "password"}
                    or any(not isinstance(item, str) for item in value.values())
                    or ":" in value["username"]
                ):
                    raise ValueError
                return {
                    "Authorization": "Basic "
                    + base64.b64encode(
                        (value["username"] + ":" + value["password"]).encode()
                    ).decode("ascii")
                }
            except (ValueError, SandboxError):
                raise ConnectorError("CONNECTOR_CREDENTIAL_INVALID") from None
        if policy.auth_mode != "none":
            raise ConnectorError("CONNECTOR_AUTH_MODE_FORBIDDEN")
        return {}

    def execute(
        self,
        effect_id: UUID,
        attempt_id: UUID,
        lease_token: UUID,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any:
        self._installed()
        context = self.authority.authorize_effect(effect_id, attempt_id, lease_token)
        try:
            effect, connection, node = context["effect"], context["connection"], context["node"]
            policy = self._policy(connection)
            operation = get_operation(effect["operation_id"], require_implemented=True)
            config, arguments = node["config"], context["binding_value"]
            if (
                effect["catalog_hash"] != self.catalog_digest
                or effect["broker_digest"] != self.digest
                or str(effect["id"]) != str(effect_id)
                or str(context["attempt_id"]) != str(attempt_id)
                or str(context["lease_token"]) != str(lease_token)
                or str(effect["connection_id"]) != str(connection["id"])
                or str(effect["owner_user_id"]) != str(connection["owner_user_id"])
                or str(effect["workspace_id"]) != str(connection["workspace_id"])
                or effect["policy_hash"] != policy.binding_hash()
                or effect["scope_hash"] != connection["scope_hash"]
                or effect["connection_version"] != connection["state_version"]
                or effect["grant_generation"] != connection["revocation_generation"]
                or effect["effect_kind"] != operation.effect
                or operation.provider != policy.provider
                or policy.auth_mode not in operation.auth_modes
                or operation.token_kinds
                and policy.token_kind not in operation.token_kinds
                or node["type"] != "connector.operation"
                or node["type_version"] != "1.0.0"
                or config["operation_id"] != operation.operation_id
                or config["output_schema"] != effect["output_schema"]
                or config["result_pointer"] != effect["result_pointer"]
                or context["binding"] != node["inputs"]["value"]
                or context["input_schema"] != config["input_schema"]
                or not isinstance(arguments, dict)
                or canonical_hash(arguments) != canonical_hash(effect["arguments"])
                or _effect_hash(effect) != effect["request_hash"]
                or _input_schema_issues(config["input_schema"])
                or _input_schema_issues(config["output_schema"])
                or not is_schema_assignable(config["input_schema"], operation.input_schema)
                or not Draft202012Validator(config["input_schema"]).is_valid(arguments)
                or not Draft202012Validator(operation.input_schema).is_valid(arguments)
            ):
                raise ConnectorError("CONNECTOR_REQUEST_CHANGED")
            encode_json(arguments, 262_144, "CONNECTOR_ARGUMENT_INVALID")
            policy.require_operation(operation.operation_id)
            adapter = _ADAPTERS.get(policy.provider)
            if policy.provider in DATABASE_PROVIDERS:
                database.validate_arguments(operation.operation_id, arguments, policy)
                if not database.driver_available(policy.provider):
                    raise ConnectorError("CONNECTOR_DRIVER_UNAVAILABLE")
                plan = None
            elif adapter is not None:
                plan = adapter.plan(operation.operation_id, arguments, policy)
            else:
                raise ConnectorError("CONNECTOR_PROVIDER_UNAVAILABLE")
            credential = self._credential(connection, policy)
            sensitive: tuple[str, ...] = (credential,) if credential else ()
            if connection.get("credential_source") == "oauth" and self.oauth is not None:
                sensitive += self.oauth.sensitive_values(_scope(connection), policy)
            elif policy.auth_mode in {"basic", "database"}:
                secret_json = decode_json(
                    credential.encode(), 65_536, "CONNECTOR_CREDENTIAL_INVALID"
                )
                if isinstance(secret_json, dict) and isinstance(secret_json.get("password"), str):
                    sensitive += (secret_json["password"],)
            headers = self._headers(policy, credential) if plan is not None else {}
            sensitive += tuple(headers.values())
            authorization = headers.get("Authorization", "")
            if authorization.startswith("Basic "):
                # A provider can echo the credential token without its header prefix.
                sensitive += (authorization.removeprefix("Basic "),)
        except ConnectorError:
            raise
        except (KeyError, TypeError, ValueError, SandboxError, RecursionError):
            raise ConnectorError("CONNECTOR_AUTHORITY_INVALID") from None
        if cancelled and cancelled():
            raise ConnectorError("CONNECTOR_CANCELLED")
        self._installed()
        dispatch_token = uuid4()
        self.authority.mark_dispatch(effect_id, attempt_id, lease_token, dispatch_token)
        write = operation.effect == "write"
        try:
            if plan is None:
                result = database.execute(
                    operation.operation_id, arguments, policy, credential, cancelled=cancelled
                )
            else:
                if adapter is None:
                    raise ConnectorError("CONNECTOR_PROVIDER_UNAVAILABLE")
                response = self.transport.execute(
                    plan, policy, auth_headers=headers, write=write, cancelled=cancelled
                )
                try:
                    if adapter is http:
                        result = adapter.finish(
                            operation.operation_id,
                            arguments,
                            policy,
                            response.value,
                            response.headers,
                            status_code=response.status_code,
                        )
                    else:
                        result = adapter.finish(
                            operation.operation_id,
                            arguments,
                            policy,
                            response.value,
                            response.headers,
                        )
                except ConnectorError as error:
                    raise ConnectorError(error.code, outcome_unknown=write) from None
            if (
                not isinstance(result, AdapterResult)
                or not 1 <= result.request_count <= policy.max_requests
            ):
                raise ConnectorError("CONNECTOR_OUTPUT_INVALID", outcome_unknown=write)
            try:
                value = _redact_credentials(result.value, sensitive)
                if (
                    operation.operation_id == "http.get_json"
                    and effect["result_pointer"] == "/body_json"
                ):
                    # Serialize after credential redaction so arbitrary JSON shapes
                    # fit the guided connector's single text result contract.
                    value = {
                        "body_json": json.dumps(value["body"], ensure_ascii=False, allow_nan=False)
                    }
                projected = project_result(
                    value,
                    effect["output_schema"],
                    result_pointer=effect["result_pointer"],
                    max_bytes=policy.max_response_bytes,
                )
            except ConnectorError as error:
                raise ConnectorError(error.code, outcome_unknown=write) from None
            self.authority.settle_effect(
                effect_id, attempt_id, lease_token, dispatch_token, "SUCCEEDED", result=projected
            )
            return projected
        except ConnectorError as error:
            state: Literal["FAILED", "UNKNOWN"] = (
                "UNKNOWN" if write and error.outcome_unknown else "FAILED"
            )
            self.authority.settle_effect(
                effect_id, attempt_id, lease_token, dispatch_token, state, error_code=error.code
            )
            raise
        except Exception:
            self.authority.settle_effect(
                effect_id,
                attempt_id,
                lease_token,
                dispatch_token,
                "UNKNOWN" if write else "FAILED",
                error_code="CONNECTOR_PROVIDER_FAILED",
            )
            raise ConnectorError("CONNECTOR_PROVIDER_FAILED", outcome_unknown=write) from None


class ConnectorServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 8

    def __init__(self, path: Path, broker: ConnectorBroker) -> None:
        self.broker = broker
        self.requests = threading.BoundedSemaphore(8)
        self.closing = threading.Event()
        self.socket_path, self.token_path = path.absolute(), capability_path(path.absolute())
        parent = self.socket_path.parent
        if (
            parent.is_symlink()
            or not parent.is_dir()
            or parent.stat().st_uid != os.getuid()
            or stat.S_IMODE(parent.stat().st_mode) != 0o700
        ):
            raise ConnectorError("CONNECTOR_SOCKET_INVALID")
        if any(p.exists() or p.is_symlink() for p in (self.socket_path, self.token_path)):
            raise ConnectorError("CONNECTOR_SOCKET_INVALID")
        self.capability = secrets.token_hex(32)
        self._created_token, self._bound_socket = False, False
        try:
            descriptor = os.open(
                self.token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(self.capability)
            self._created_token = True
            super().__init__(str(self.socket_path), ConnectorHandler, bind_and_activate=False)
            self.server_bind()
            self._bound_socket = True
            self.socket_path.chmod(0o600)
            self.server_activate()
        except (OSError, ValueError):
            self.server_close()
            raise ConnectorError("CONNECTOR_UNAVAILABLE") from None

    def server_close(self) -> None:
        self.closing.set()
        if hasattr(self, "socket"):
            super().server_close()
        if self._bound_socket:
            self.socket_path.unlink(missing_ok=True)
        if self._created_token:
            self.token_path.unlink(missing_ok=True)

    def dispatch(self, request: Any, connection: socket.socket) -> dict[str, Any]:
        if (
            not isinstance(request, dict)
            or type(request.get("version")) is not int
            or request.get("version") != 1
            or not isinstance(request.get("capability"), str)
            or not hmac.compare_digest(request["capability"], self.capability)
        ):
            raise ConnectorError("CONNECTOR_REQUEST_INVALID")
        operation = request.get("operation")
        expected = {"version", "operation", "capability", "expected_broker_digest"}
        if operation == "execute":
            expected |= {"effect_id", "attempt_id", "lease_token"}
        elif operation == "policies":
            expected |= {"owner_user_id", "workspace_id"}
        elif operation in {"oauth_start", "oauth_finish", "connection_status"}:
            expected |= {"connection_id", "owner_user_id", "workspace_id", "session_hash"}
            if operation == "oauth_finish":
                expected |= {"state", "code"}
        elif operation == "oauth_finish_callback":
            expected |= {"state", "code", "owner_user_id", "session_hash"}
        elif operation != "readiness":
            raise ConnectorError("CONNECTOR_REQUEST_INVALID")
        if (
            set(request) != expected
            or request["expected_broker_digest"] not in {None, self.broker.digest}
            or operation != "readiness"
            and request["expected_broker_digest"] != self.broker.digest
        ):
            raise ConnectorError("CONNECTOR_IMPLEMENTATION_CHANGED")

        def disconnected() -> bool:
            try:
                return self.closing.is_set() or bool(select.select([connection], [], [], 0)[0])
            except (OSError, ValueError):
                return True

        try:
            if operation == "readiness":
                result: Any = self.broker.readiness()
            elif operation == "execute":
                result = self.broker.execute(
                    UUID(request["effect_id"]),
                    UUID(request["attempt_id"]),
                    UUID(request["lease_token"]),
                    cancelled=disconnected,
                )
            elif operation == "policies":
                result = self.broker.public_policies(
                    UUID(request["owner_user_id"]), UUID(request["workspace_id"])
                )
            elif operation == "oauth_finish_callback":
                result = self.broker.oauth_finish_callback(
                    request["state"],
                    request["code"],
                    UUID(request["owner_user_id"]),
                    request["session_hash"],
                )
            else:
                args = (
                    UUID(request["connection_id"]),
                    UUID(request["owner_user_id"]),
                    UUID(request["workspace_id"]),
                    request["session_hash"],
                )
                if operation == "oauth_start":
                    result = self.broker.oauth_start(*args)
                elif operation == "connection_status":
                    result = self.broker.connection_status(*args)
                else:
                    result = self.broker.oauth_finish(*args, request["state"], request["code"])
        except (ValueError, TypeError, AttributeError):
            raise ConnectorError("CONNECTOR_REQUEST_INVALID") from None
        return {
            "ok": True,
            "result": result,
            "implementation_digest": self.broker.digest,
            "protocol_version": PROTOCOL_VERSION,
        }


class ConnectorHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server = self.server
        if not isinstance(server, ConnectorServer) or not server.requests.acquire(blocking=False):
            return
        try:
            self.request.settimeout(2)
            request = decode_json(
                receive_frame(self.request, time.monotonic() + 2),
                MAX_FRAME_BYTES,
                "CONNECTOR_REQUEST_INVALID",
            )
            reply = server.dispatch(request, self.request)
        except ConnectorError as error:
            reply = {"ok": False, "code": error.code, "outcome_unknown": error.outcome_unknown}
        except Exception:
            reply = {"ok": False, "code": "CONNECTOR_UNAVAILABLE", "outcome_unknown": False}
        finally:
            server.requests.release()
        with contextlib.suppress(OSError, SandboxError):
            self.request.settimeout(2)
            send_frame(self.request, reply)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the separate local connector broker.")
    parser.add_argument(
        "--describe",
        action="store_true",
        help="Print installed public pins without reading environment files.",
    )
    parser.add_argument("--env-file", default=".env.connectors")
    parser.add_argument("--socket", type=Path)
    args = parser.parse_args(argv)
    if args.describe:
        print(
            json.dumps(
                {
                    "implementation_digest": implementation_digest(),
                    "catalog_hash": catalog_hash(),
                    "protocol_version": PROTOCOL_VERSION,
                    "versions": dependency_versions(),
                },
                sort_keys=True,
            )
        )
        return 0
    engine: Any = None
    try:
        settings = BrokerSettings(_env_file=args.env_file)
        if (
            not settings.connectors_enabled
            or not settings.connector_database_url.get_secret_value()
        ):
            raise ConnectorError("CONNECTOR_DISABLED")
        from sqlalchemy import create_engine, text

        from conceptflowai.connectors.repository import ConnectorBrokerRepository

        engine = create_engine(
            settings.connector_database_url.get_secret_value(), pool_pre_ping=True
        )
        with engine.connect() as connection:
            if (
                connection.scalar(
                    text("""
                SELECT current_user='conceptflowai_connector_worker'
                    AND r.rolcanlogin
                    AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolinherit
                        OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication)
                    AND NOT EXISTS (SELECT 1 FROM pg_auth_members m
                        WHERE m.member=r.oid OR m.roleid=r.oid)
                FROM pg_roles r WHERE r.rolname=current_user
            """)
                )
                is not True
            ):
                raise ConnectorError("CONNECTOR_DATABASE_ROLE_INVALID")
        authority = ConnectorBrokerRepository(engine)
        vault = CredentialVault(
            authority, settings.connector_vault_keys, settings.connector_vault_active_key
        )
        transport = ConnectorHttpTransport()
        oauth = OAuthService(vault, authority, transport, settings.connector_oauth_clients)
        broker = ConnectorBroker(
            authority,
            settings.connector_policies,
            vault=vault,
            oauth=oauth,
            credentials=settings.connector_secrets,
            transport=transport,
        )
        with (
            ConnectorServer(args.socket or settings.connector_socket_path, broker) as server,
            contextlib.suppress(KeyboardInterrupt),
        ):
            server.serve_forever(poll_interval=0.05)
        return 0
    except Exception:
        print("The connector broker could not start safely.", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
