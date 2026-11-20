"""Bounded capability client; no provider keys or application settings are loaded."""

from __future__ import annotations

import os
import re
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.sandbox.client import capability_path, read_capability, receive_frame, send_frame
from conceptflowai.sandbox.contract import MAX_FRAME_BYTES, decode_json
from conceptflowai.sandbox.errors import SandboxError

PROTOCOL_VERSION = "connector-broker-v1"


class ConnectorClient:
    def __init__(
        self, socket_path: str | Path, *, expected_broker_digest: str | None = None
    ) -> None:
        self.socket_path = Path(socket_path)
        if (
            expected_broker_digest is not None
            and re.fullmatch(r"[0-9a-f]{64}", expected_broker_digest) is None
        ):
            raise ConnectorError("CONNECTOR_POLICY_INVALID")
        self.expected_broker_digest = expected_broker_digest

    def _request(
        self,
        body: dict[str, Any],
        *,
        timeout: float = 90,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any:
        if self.expected_broker_digest is None and body["operation"] != "readiness":
            self.readiness()
        try:
            token = read_capability(capability_path(self.socket_path))
            info = self.socket_path.lstat()
            if (
                not stat.S_ISSOCK(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ConnectorError("CONNECTOR_SOCKET_INVALID")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(2)
                connection.connect(str(self.socket_path))
                send_frame(
                    connection,
                    {
                        "version": 1,
                        "capability": token,
                        "expected_broker_digest": self.expected_broker_digest,
                        **body,
                    },
                )
                connection.settimeout(None)
                reply = decode_json(
                    receive_frame(connection, time.monotonic() + timeout, cancelled),
                    MAX_FRAME_BYTES,
                    "CONNECTOR_OUTPUT_INVALID",
                )
            if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
            if reply["ok"] and set(reply) == {
                "ok",
                "result",
                "implementation_digest",
                "protocol_version",
            }:
                digest = reply["implementation_digest"]
                if (
                    not isinstance(digest, str)
                    or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                    or reply["protocol_version"] != PROTOCOL_VERSION
                    or self.expected_broker_digest not in {None, digest}
                ):
                    raise ConnectorError("CONNECTOR_IMPLEMENTATION_CHANGED")
                self.expected_broker_digest = digest
                return reply["result"]
            if (
                not reply["ok"]
                and set(reply) == {"ok", "code", "outcome_unknown"}
                and isinstance(reply["code"], str)
                and type(reply["outcome_unknown"]) is bool
            ):
                raise ConnectorError(reply["code"], outcome_unknown=reply["outcome_unknown"])
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        except SandboxError as error:
            code = {
                "SANDBOX_CANCELLED": "CONNECTOR_CANCELLED",
                "SANDBOX_TIMEOUT": "CONNECTOR_TIMEOUT",
            }.get(error.code, "CONNECTOR_UNAVAILABLE")
            raise ConnectorError(code, outcome_unknown=body["operation"] == "execute") from None
        except (OSError, ValueError, OverflowError):
            raise ConnectorError(
                "CONNECTOR_UNAVAILABLE", outcome_unknown=body["operation"] == "execute"
            ) from None

    def readiness(self) -> dict[str, Any]:
        result = self._request({"operation": "readiness"}, timeout=10)
        if (
            not isinstance(result, dict)
            or set(result)
            != {
                "ready",
                "protocol_version",
                "catalog_hash",
                "implementation_digest",
                "providers",
                "versions",
            }
            or result["ready"] is not True
            or result["implementation_digest"] != self.expected_broker_digest
            or result["protocol_version"] != PROTOCOL_VERSION
            or not isinstance(result["catalog_hash"], str)
            or re.fullmatch(r"[0-9a-f]{64}", result["catalog_hash"]) is None
            or not isinstance(result["providers"], dict)
            or not isinstance(result["versions"], dict)
        ):
            raise ConnectorError("CONNECTOR_POLICY_INVALID")
        return result

    def execute(
        self,
        effect_id: UUID,
        attempt_id: UUID,
        lease_token: UUID,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> Any:
        return self._request(
            {
                "operation": "execute",
                "effect_id": str(effect_id),
                "attempt_id": str(attempt_id),
                "lease_token": str(lease_token),
            },
            cancelled=cancelled,
        )

    def policies(self, owner_user_id: UUID, workspace_id: UUID) -> list[dict[str, Any]]:
        result = self._request(
            {
                "operation": "policies",
                "owner_user_id": str(owner_user_id),
                "workspace_id": str(workspace_id),
            }
        )
        if (
            not isinstance(result, list)
            or len(result) > 100
            or not all(isinstance(item, dict) for item in result)
        ):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        return result

    def _interactive(
        self,
        operation: str,
        connection_id: UUID,
        owner_user_id: UUID,
        workspace_id: UUID,
        session_hash: str,
        **extra: str,
    ) -> dict[str, Any]:
        result = self._request(
            {
                "operation": operation,
                "connection_id": str(connection_id),
                "owner_user_id": str(owner_user_id),
                "workspace_id": str(workspace_id),
                "session_hash": session_hash,
                **extra,
            }
        )
        if not isinstance(result, dict):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        return result

    def oauth_start(
        self, connection_id: UUID, owner_user_id: UUID, workspace_id: UUID, session_hash: str
    ) -> dict[str, Any]:
        return self._interactive(
            "oauth_start", connection_id, owner_user_id, workspace_id, session_hash
        )

    def oauth_finish(
        self,
        connection_id: UUID,
        owner_user_id: UUID,
        workspace_id: UUID,
        session_hash: str,
        state: str,
        code: str,
    ) -> dict[str, Any]:
        return self._interactive(
            "oauth_finish",
            connection_id,
            owner_user_id,
            workspace_id,
            session_hash,
            state=state,
            code=code,
        )

    def connection_status(
        self, connection_id: UUID, owner_user_id: UUID, workspace_id: UUID, session_hash: str
    ) -> dict[str, Any]:
        return self._interactive(
            "connection_status", connection_id, owner_user_id, workspace_id, session_hash
        )

    def oauth_finish_callback(
        self, state: str, code: str, owner_user_id: UUID, session_hash: str
    ) -> dict[str, Any]:
        result = self._request(
            {
                "operation": "oauth_finish_callback",
                "state": state,
                "code": code,
                "owner_user_id": str(owner_user_id),
                "session_hash": session_hash,
            }
        )
        if not isinstance(result, dict):
            raise ConnectorError("CONNECTOR_OUTPUT_INVALID")
        return result
