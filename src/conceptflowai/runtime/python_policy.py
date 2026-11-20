"""Fail-closed admission for the operator-pinned isolated Python capability."""

from conceptflowai.config import Settings
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.sandbox import SandboxClient, SandboxError


def require_python_runner(settings: Settings) -> None:
    if (
        not settings.python_nodes_enabled
        or not settings.sandbox_socket_path
        or not settings.sandbox_image_digest
    ):
        raise KernelError("PYTHON_SANDBOX_UNAVAILABLE")
    try:
        status = SandboxClient(
            settings.sandbox_socket_path,
            expected_image_digest=settings.sandbox_image_digest,
            expected_policy_version=settings.sandbox_policy_version,
        ).readiness()
        if not status.get("ready"):
            raise KernelError("PYTHON_SANDBOX_UNAVAILABLE")
    except (SandboxError, OSError, ValueError):
        raise KernelError("PYTHON_SANDBOX_UNAVAILABLE") from None
