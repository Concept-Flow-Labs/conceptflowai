"""Fail-closed admission to the operator-pinned credential broker."""

from conceptflowai.config import Settings
from conceptflowai.connectors.catalog import catalog_hash
from conceptflowai.connectors.client import ConnectorClient
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.runtime.kernel import KernelError


def require_connector_broker(settings: Settings) -> None:
    if (
        not settings.connectors_enabled
        or not settings.connector_socket_path
        or not settings.connector_broker_digest
    ):
        raise KernelError("CONNECTOR_UNAVAILABLE")
    try:
        status = ConnectorClient(
            settings.connector_socket_path, expected_broker_digest=settings.connector_broker_digest
        ).readiness()
        if status["catalog_hash"] != catalog_hash():
            raise ConnectorError("CONNECTOR_POLICY_INVALID")
    except (ConnectorError, OSError, ValueError):
        raise KernelError("CONNECTOR_UNAVAILABLE") from None
