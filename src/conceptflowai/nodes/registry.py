"""Single installed-code registry shared by publication and worker processes."""

import hashlib
import platform
from functools import partial
from importlib.metadata import version
from pathlib import Path

from conceptflowai.nodes import handlers
from conceptflowai.nodes.pdf import renderer_assets
from conceptflowai.runtime.kernel import ExecutableNode, ExecutionKernel, KernelError
from conceptflowai.workflows.documents import InstalledImplementation, canonical_hash
from conceptflowai.workflows.profiles import CONDITIONAL_NODE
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
    "workflows/schema_compatibility.py",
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


def _python_handler(*_args: object) -> dict[str, object]:
    from conceptflowai.runtime.kernel import KernelError

    raise KernelError("PYTHON_SANDBOX_REQUIRED")


def _conditional_handler(
    inputs: dict[str, object], _config: object, _context: object
) -> dict[str, object]:
    return inputs


def _configured_entries(
    python_image_digest: str | None,
    include_reports: bool,
    connector_broker_digest: str | None = None,
    python_policy_version: str = "python-function-v1",
    ai_node_model: str | None = None,
) -> dict[tuple[str, str], ExecutableNode]:
    entries = _installed_entries() if include_reports else {}
    root = Path(__file__).resolve().parents[1]
    entries[CONDITIONAL_NODE, "1.0.0"] = ExecutableNode(
        InstalledImplementation(
            canonical_hash(
                {
                    name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                    for name in (
                        "nodes/registry.py",
                        "runtime/kernel.py",
                        "runtime/repository.py",
                        "runtime/worker.py",
                        "workflows/conditions.py",
                        "workflows/control.py",
                        "workflows/profiles.py",
                        "workflows/validation.py",
                    )
                }
            )
        ),
        _conditional_handler,
    )
    if python_image_digest is not None:
        import re

        if not re.fullmatch(r"sha256:[0-9a-f]{64}", python_image_digest):
            raise ValueError("Configure an immutable sandbox image ID")
        root = Path(__file__).resolve().parents[1]
        sources = {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for name in ("sandbox", "workflows/schema_compatibility.py", "runtime/functions.py")
            for path in ([root / name] if (root / name).is_file() else (root / name).glob("*.py"))
        }
        sources.update(
            {
                name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                for name in _SOURCE_MODULES
            }
        )
        sources["runtime/python_policy.py"] = hashlib.sha256(
            (root / "runtime/python_policy.py").read_bytes()
        ).hexdigest()
        if python_policy_version not in {"python-function-v1", "python-native-local-v1"}:
            raise ValueError("Configure a supported Python confinement policy")
        assets = {"sandbox:image": python_image_digest.removeprefix("sha256:")}
        if python_policy_version != "python-function-v1":
            assets["sandbox:policy"] = canonical_hash({"policy_version": python_policy_version})
        fingerprint = {
            "profile": "isolated-json-python-v1",
            "sources": sources,
            "image": python_image_digest,
            **(
                {"policy_version": python_policy_version}
                if python_policy_version != "python-function-v1"
                else {}
            ),
        }
        entries["python.function", "1.0.0"] = ExecutableNode(
            InstalledImplementation(
                canonical_hash(fingerprint),
                assets,
            ),
            _python_handler,
        )
    if connector_broker_digest is not None:
        import re

        from conceptflowai.connectors.catalog import catalog_hash

        if not re.fullmatch(r"[0-9a-f]{64}", connector_broker_digest):
            raise ValueError("Configure the reviewed connector broker digest")
        root = Path(__file__).resolve().parents[1]
        sources = {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in _SOURCE_MODULES
        }
        sources.update(
            {
                str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (root / "connectors").rglob("*.py")
            }
        )
        for name in ("runtime/connectors.py", "runtime/connector_policy.py"):
            sources[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
        assets = {"connector:broker": connector_broker_digest, "connector:catalog": catalog_hash()}
        entries["connector.operation", "1.0.0"] = ExecutableNode(
            InstalledImplementation(
                canonical_hash(
                    {"profile": "approved-json-connectors-v1", "sources": sources, "assets": assets}
                ),
                assets,
            ),
            _connector_handler,
        )
    if ai_node_model is not None:
        from conceptflowai.runtime.ai import AI_NODE_ENDPOINT, AI_NODE_POLICY

        root = Path(__file__).resolve().parents[1]
        sources = {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in (
                "runtime/ai.py",
                "planning/providers.py",
                "planning/provider_types.py",
                "planning/provider_wire.py",
            )
        }
        assets = {
            f"model:{AI_NODE_POLICY}": canonical_hash(
                {"model": ai_node_model, "endpoint": AI_NODE_ENDPOINT}
            )
        }
        entries["ai.analyze", "1.0.0"] = ExecutableNode(
            InstalledImplementation(canonical_hash({"sources": sources, "assets": assets}), assets),
            _ai_handler,
        )
    return entries


def _ai_handler(*_args: object) -> dict[str, object]:
    raise KernelError("AI_NODE_EXECUTOR_REQUIRED")


def _connector_handler(*_args: object) -> dict[str, object]:
    raise KernelError("CONNECTOR_BROKER_REQUIRED")


def verify_current_installation(
    kernel: ExecutionKernel,
    python_image_digest: str | None = None,
    include_reports: bool = True,
    connector_broker_digest: str | None = None,
    python_policy_version: str = "python-function-v1",
    ai_node_model: str | None = None,
) -> None:
    current = {
        key: entry.implementation
        for key, entry in _configured_entries(
            python_image_digest,
            include_reports,
            connector_broker_digest,
            python_policy_version,
            ai_node_model,
        ).items()
    }
    cached = kernel.installed_implementations()
    if current != cached:
        raise KernelError("NODE_IMPLEMENTATION_CHANGED")


def installed_kernel(
    max_inline_bytes: int = 262_144,
    *,
    python_image_digest: str | None = None,
    include_reports: bool = True,
    connector_broker_digest: str | None = None,
    python_policy_version: str = "python-function-v1",
    ai_node_model: str | None = None,
) -> ExecutionKernel:
    return ExecutionKernel(
        _configured_entries(
            python_image_digest,
            include_reports,
            connector_broker_digest,
            python_policy_version,
            ai_node_model,
        ),
        max_inline_bytes=max_inline_bytes,
        registry_verifier=partial(
            verify_current_installation,
            python_image_digest=python_image_digest,
            include_reports=include_reports,
            connector_broker_digest=connector_broker_digest,
            python_policy_version=python_policy_version,
            ai_node_model=ai_node_model,
        ),
    )
