"""Single installed-code registry shared by publication and worker processes."""

import hashlib
from functools import partial
from pathlib import Path

from conceptflowai.runtime.kernel import ExecutableNode, ExecutionKernel, KernelError
from conceptflowai.runtime.model_policy import AI_NODE_ENDPOINT, AI_NODE_POLICY, AiNodeRoute
from conceptflowai.workflows.control import CONTROL_TYPES
from conceptflowai.workflows.documents import InstalledImplementation, canonical_hash
from conceptflowai.workflows.field_mapping import FIELD_MAPPING_NODE

_SOURCE_MODULES = (
    "process_safety.py",
    "operations/lifecycle.py",
    "nodes/registry.py",
    "runtime/kernel.py",
    "runtime/worker.py",
    "workflows/documents.py",
    "workflows/validation.py",
    "workflows/schema_compatibility.py",
    "workflows/profiles.py",
    "workflows/control.py",
    "workflows/conditions.py",
)


def _python_handler(*_args: object) -> dict[str, object]:
    from conceptflowai.runtime.kernel import KernelError

    raise KernelError("PYTHON_SANDBOX_REQUIRED")


def _conditional_handler(
    inputs: dict[str, object], _config: object, _context: object
) -> dict[str, object]:
    return inputs


def _map_fields(
    inputs: dict[str, object], config: dict[str, object], _context: object
) -> dict[str, object]:
    value = inputs["value"]
    fields = config.get("fields")
    if not isinstance(fields, list) or not fields:
        return {"value": value}
    if not isinstance(value, dict):
        raise KernelError("NODE_INPUT_INVALID")
    return {
        "value": {
            field["target"]: value[field["source"]] for field in fields if field["source"] in value
        }
    }


def _configured_entries(
    python_image_digest: str | None,
    connector_broker_digest: str | None = None,
    python_policy_version: str = "python-function-v1",
    ai_node_model: str | None = None,
    ai_node_route: AiNodeRoute | None = None,
) -> dict[tuple[str, str], ExecutableNode]:
    entries: dict[tuple[str, str], ExecutableNode] = {}
    root = Path(__file__).resolve().parents[1]
    control_sources = {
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
    for kind in CONTROL_TYPES:
        entries[kind, "1.0.0"] = ExecutableNode(
            InstalledImplementation(canonical_hash({"type": kind, "sources": control_sources})),
            _conditional_handler,
        )
    entries[FIELD_MAPPING_NODE, "1.0.0"] = ExecutableNode(
        InstalledImplementation(
            canonical_hash(
                {
                    "type": FIELD_MAPPING_NODE,
                    "sources": control_sources,
                    "mapping": hashlib.sha256(
                        (root / "workflows/field_mapping.py").read_bytes()
                    ).hexdigest(),
                }
            )
        ),
        _map_fields,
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
        sources = {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in (
                "runtime/ai.py",
                "runtime/model_policy.py",
                "planning/configuration.py",
                "planning/providers.py",
                "planning/provider_types.py",
                "planning/provider_wire.py",
            )
        }
        if ai_node_route is None:
            assets = {
                f"model:{AI_NODE_POLICY}": canonical_hash(
                    {"model": ai_node_model, "endpoint": AI_NODE_ENDPOINT}
                )
            }
        else:
            assets = {
                f"model:{ai_node_route.id}": canonical_hash(
                    {"model": ai_node_model, "route": ai_node_route.model_dump(mode="json")}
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
    connector_broker_digest: str | None = None,
    python_policy_version: str = "python-function-v1",
    ai_node_model: str | None = None,
    ai_node_route: AiNodeRoute | None = None,
) -> None:
    current = {
        key: entry.implementation
        for key, entry in _configured_entries(
            python_image_digest,
            connector_broker_digest,
            python_policy_version,
            ai_node_model,
            ai_node_route,
        ).items()
    }
    cached = kernel.installed_implementations()
    if current != cached:
        raise KernelError("NODE_IMPLEMENTATION_CHANGED")


def installed_kernel(
    max_inline_bytes: int = 262_144,
    *,
    python_image_digest: str | None = None,
    connector_broker_digest: str | None = None,
    python_policy_version: str = "python-function-v1",
    ai_node_model: str | None = None,
    ai_node_route: AiNodeRoute | None = None,
) -> ExecutionKernel:
    return ExecutionKernel(
        _configured_entries(
            python_image_digest,
            connector_broker_digest,
            python_policy_version,
            ai_node_model,
            ai_node_route,
        ),
        max_inline_bytes=max_inline_bytes,
        registry_verifier=partial(
            verify_current_installation,
            python_image_digest=python_image_digest,
            connector_broker_digest=connector_broker_digest,
            python_policy_version=python_policy_version,
            ai_node_model=ai_node_model,
            ai_node_route=ai_node_route,
        ),
    )
