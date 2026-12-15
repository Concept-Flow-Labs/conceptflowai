"""Dispatch Python through the isolated runner capability."""

from __future__ import annotations

import time
from typing import Any, cast

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.runtime.kernel import ExecutionKernel, KernelError, NodeContext
from conceptflowai.sandbox import SandboxClient, SandboxError, source_hash, source_issues


class FunctionExecutor:
    def __init__(self, settings: RuntimeWorkerSettings, trusted_executor: Any) -> None:
        self.settings, self.trusted_executor = settings, trusted_executor

    def run(
        self,
        kernel: ExecutionKernel,
        definition: dict[str, Any],
        node_id: str,
        inputs: dict[str, Any],
        context: NodeContext,
        **options: Any,
    ) -> dict[str, Any]:
        node = next(item for item in definition["nodes"] if item["id"] == node_id)
        if node["type"] != "python.function":
            return cast(
                dict[str, Any],
                self.trusted_executor.run(kernel, definition, node_id, inputs, context, **options),
            )
        if not self.settings.python_nodes_enabled or self.settings.sandbox_socket_path is None:
            raise KernelError("PYTHON_SANDBOX_UNAVAILABLE")
        config = node["config"]
        if source_issues(
            config["source"],
            config["input_schema"] if isinstance(config["input_schema"], dict) else None,
        ):
            raise KernelError("PYTHON_SOURCE_INVALID")
        if not context.preview and config["approved_source_hash"] != source_hash(config["source"]):
            raise KernelError("PYTHON_REVIEW_REQUIRED")
        last_heartbeat = 0.0

        def cancelled() -> bool:
            nonlocal last_heartbeat
            if context.cancelled():
                return True
            now = time.monotonic()
            if now - last_heartbeat >= options.get("heartbeat_seconds", 5):
                last_heartbeat = now
                if not options["heartbeat"]():
                    return True
            return False

        try:
            result = SandboxClient(
                self.settings.sandbox_socket_path,
                expected_image_digest=self.settings.sandbox_image_digest,
                expected_policy_version=self.settings.sandbox_policy_version,
            ).execute(
                config["source"],
                inputs["value"],
                timeout_seconds=min(30, options["timeout_seconds"]),
                cancelled=cancelled,
            )
        except SandboxError as error:
            raise KernelError(error.code) from None
        return kernel.validate_node_output(definition, node_id, {"value": result})
