"""Execute only a durable, lease-bound effect through the private broker."""

from __future__ import annotations

import time
from typing import Any, cast

from sqlalchemy import select

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.connectors.client import ConnectorClient
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.connectors.models import ConnectorEffect
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError, NodeContext
from conceptflowai.runtime.repository import RuntimeJobs


class ConnectorExecutor:
    def __init__(
        self, settings: RuntimeWorkerSettings, trusted_executor: Any, jobs: RuntimeJobs
    ) -> None:
        self.settings, self.trusted_executor, self.jobs = settings, trusted_executor, jobs

    def run(
        self,
        kernel: ExecutionKernel,
        definition: dict[str, Any],
        node_id: str,
        inputs: dict[str, Any],
        context: NodeContext,
        **options: Any,
    ) -> dict[str, Any]:
        node = next(n for n in definition["nodes"] if n["id"] == node_id)
        lease_token = options.pop("connector_lease_token", None)
        if node["type"] != "connector.operation":
            return cast(
                dict[str, Any],
                self.trusted_executor.run(kernel, definition, node_id, inputs, context, **options),
            )
        if (
            not self.settings.connectors_enabled
            or self.settings.connector_socket_path is None
            or lease_token is None
        ):
            raise KernelError("CONNECTOR_UNAVAILABLE")
        with self.jobs._transaction() as session:
            effect_id = session.scalar(
                select(ConnectorEffect.id).where(
                    ConnectorEffect.step_id == context.step_id,
                    ConnectorEffect.run_id == context.run_id,
                )
            )
        if effect_id is None:
            raise KernelError("CONNECTOR_EFFECT_UNAVAILABLE")
        last_heartbeat = 0.0

        def cancelled() -> bool:
            nonlocal last_heartbeat
            if context.cancelled():
                return True
            now = time.monotonic()
            if now - last_heartbeat >= options.get("heartbeat_seconds", 5):
                last_heartbeat = now
                return not options["heartbeat"]()
            return False

        try:
            result = ConnectorClient(
                self.settings.connector_socket_path,
                expected_broker_digest=self.settings.connector_broker_digest,
            ).execute(effect_id, context.attempt_id, lease_token, cancelled=cancelled)
        except ConnectorError as error:
            raise KernelError(
                "CONNECTOR_OUTCOME_UNKNOWN" if error.outcome_unknown else error.code
            ) from None
        return kernel.validate_node_output(definition, node_id, {"value": result})
