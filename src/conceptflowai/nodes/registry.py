"""Single installed-code registry shared by publication and worker processes."""

import hashlib
import platform
from importlib.metadata import version
from pathlib import Path

from conceptflowai.nodes import handlers
from conceptflowai.nodes.pdf import renderer_assets
from conceptflowai.runtime.kernel import ExecutableNode, ExecutionKernel, KernelError
from conceptflowai.workflows.documents import InstalledImplementation, canonical_hash
from conceptflowai.workflows.validation import _contract_path

_SOURCE_MODULES = (
    "nodes/handlers.py",
    "process_safety.py",
    "operations/lifecycle.py",
    "artifacts/formats.py",
    "artifacts/worksheet_preview.py",
    "artifacts/xlsx.py",
    "artifacts/xlsx_preflight.py",
    "artifacts/xlsx_parser.py",
    "artifacts/xlsx_isolation.py",
    "nodes/tables.py",
    "nodes/filtering.py",
    "nodes/selection.py",
    "nodes/pdf.py",
    "nodes/registry.py",
    "runtime/context.py",
    "runtime/kernel.py",
    "runtime/artifact_io.py",
    "artifacts/generated.py",
    "artifacts/scan.py",
    "artifacts/storage.py",
    "runtime/worker.py",
    "workflows/documents.py",
    "workflows/validation.py",
    "workflows/profiles.py",
    "workflows/control.py",
    "workflows/conditions.py",
)


def _installed_entries() -> dict[tuple[str, str], ExecutableNode]:
    root = Path(__file__).resolve().parents[1]
    modules = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in _SOURCE_MODULES
    }
    assets = renderer_assets()
    assets["schema:workflow"] = hashlib.sha256(
        _contract_path("workflow.schema.json").read_bytes()
    ).hexdigest()
    assets["schema:node_contracts"] = hashlib.sha256(
        _contract_path("manifests.json").read_bytes()
    ).hexdigest()
    registered = {
        ("file.read_csv", "1.0.0"): handlers.read_csv,
        ("file.read_xlsx", "1.0.0"): handlers.read_xlsx,
        ("table.filter", "1.0.0"): handlers.filter_rows,
        ("table.aggregate", "1.0.0"): handlers.aggregate,
        ("table.aggregate", "1.1.0"): handlers.aggregate_v1_1,
        ("report.render_pdf", "1.0.0"): handlers.render_pdf,
        ("artifact.output", "1.0.0"): handlers.artifact_output,
    }
    return {
        key: ExecutableNode(
            InstalledImplementation(
                canonical_hash(
                    {
                        "implementation_profile": "report-v1",
                        "type": key[0],
                        "type_version": key[1],
                        "modules": modules,
                        "python": ".".join(platform.python_version_tuple()[:2]),
                        "parser_dependencies": {
                            name: version(name) for name in ("openpyxl", "defusedxml", "psutil")
                        },
                        "assets": assets,
                    }
                ),
                assets if key[0] == "report.render_pdf" else {},
            ),
            handler,
        )
        for key, handler in registered.items()
    }


def verify_current_installation(kernel: ExecutionKernel) -> None:
    current = {key: entry.implementation for key, entry in _installed_entries().items()}
    cached = kernel.installed_implementations()
    if current != cached:
        raise KernelError("NODE_IMPLEMENTATION_CHANGED")


def installed_kernel(max_inline_bytes: int = 262_144) -> ExecutionKernel:
    return ExecutionKernel(
        _installed_entries(),
        max_inline_bytes=max_inline_bytes,
        registry_verifier=verify_current_installation,
    )
