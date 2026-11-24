"""Configure the installed runtime implementations."""

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import ExecutionKernel


def configured_kernel(settings: RuntimeWorkerSettings) -> ExecutionKernel:
    ai_node_model = (
        settings.ai_node_model if settings.planning_external_processing_allowed else None
    )
    return installed_kernel(
        settings.step_inline_json_max_bytes,
        python_image_digest=settings.sandbox_image_digest
        if settings.python_nodes_enabled
        else None,
        ai_node_model=ai_node_model,
        python_policy_version=settings.sandbox_policy_version,
        connector_broker_digest=settings.connector_broker_digest
        if settings.connectors_enabled
        else None,
    )
