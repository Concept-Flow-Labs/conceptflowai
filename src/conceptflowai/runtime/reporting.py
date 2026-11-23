"""Trusted application wiring for report code and parent-side storage capabilities."""

from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import Engine

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.runtime.context import ArtifactIO
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.repository import Claim
from conceptflowai.workflows.validation import JSON_NODE_TYPES


def _close_nothing() -> None:
    pass


@dataclass(frozen=True)
class RuntimeComponents:
    kernel: ExecutionKernel
    artifact_io_factory: Callable[[Claim], ArtifactIO | None] | None = field(
        default=None, repr=False
    )
    close: Callable[[], None] = field(default=_close_nothing, repr=False)


def configured_runtime(settings: RuntimeWorkerSettings, engine: Engine) -> RuntimeComponents:
    ai_node_model = (
        settings.ai_node_model if settings.planning_external_processing_allowed else None
    )
    if (
        ai_node_model is None
        and not settings.report_nodes_enabled
        and not settings.python_nodes_enabled
        and not settings.connectors_enabled
    ):
        return RuntimeComponents(
            ExecutionKernel(max_inline_bytes=settings.step_inline_json_max_bytes)
        )
    from conceptflowai.artifacts.configuration import storage_from_settings
    from conceptflowai.artifacts.generated import GeneratedArtifacts
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.runtime.artifact_io import ArtifactBroker

    kernel = installed_kernel(
        settings.step_inline_json_max_bytes,
        python_image_digest=settings.sandbox_image_digest
        if settings.python_nodes_enabled
        else None,
        include_reports=settings.report_nodes_enabled,
        ai_node_model=ai_node_model,
        python_policy_version=settings.sandbox_policy_version,
        connector_broker_digest=settings.connector_broker_digest
        if settings.connectors_enabled
        else None,
    )
    if not settings.report_nodes_enabled:
        return RuntimeComponents(kernel)

    storage = storage_from_settings(settings)
    generated = GeneratedArtifacts(
        engine,
        retention_seconds=settings.artifact_retention_days * 86400,
        max_run_bytes=settings.run_artifact_max_bytes,
    )
    return RuntimeComponents(
        kernel,
        lambda claim: (
            None
            if any(node["type"] in JSON_NODE_TYPES for node in claim.run.definition["nodes"])
            else ArtifactBroker(claim, generated, storage)
        ),
        storage.close,
    )
