"""Trusted application wiring for report code and parent-side storage capabilities."""

from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import Engine

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.runtime.context import ArtifactIO
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.repository import Claim


def _close_nothing() -> None:
    pass


@dataclass(frozen=True)
class RuntimeComponents:
    kernel: ExecutionKernel
    artifact_io_factory: Callable[[Claim], ArtifactIO] | None = field(default=None, repr=False)
    close: Callable[[], None] = field(default=_close_nothing, repr=False)


def configured_runtime(settings: RuntimeWorkerSettings, engine: Engine) -> RuntimeComponents:
    if not settings.report_nodes_enabled:
        return RuntimeComponents(
            ExecutionKernel(max_inline_bytes=settings.step_inline_json_max_bytes)
        )
    from conceptflowai.artifacts.configuration import storage_from_settings
    from conceptflowai.artifacts.generated import GeneratedArtifacts
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.runtime.artifact_io import ArtifactBroker

    storage = storage_from_settings(settings)
    generated = GeneratedArtifacts(
        engine,
        retention_seconds=settings.artifact_retention_days * 86400,
        max_run_bytes=settings.run_artifact_max_bytes,
    )
    return RuntimeComponents(
        installed_kernel(settings.step_inline_json_max_bytes),
        lambda claim: ArtifactBroker(claim, generated, storage),
        storage.close,
    )
