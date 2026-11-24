"""Versioned minimal context; file content and credentials are never retrieved."""

from __future__ import annotations

from typing import Any

from conceptflowai.workflows.documents import ImplementationRegistry, canonical_hash
from conceptflowai.workflows.validation import node_manifests


def catalog_snapshot(implementations: ImplementationRegistry) -> dict[str, Any]:
    available = {
        key: manifest
        for key, manifest in sorted(node_manifests().items())
        if key in implementations
        and manifest["execution_class"] != "control"
        and key[0] != "ai.analyze"
    }
    snapshot = {
        "nodes": list(available.values()),
        "implementation_pins": [
            {
                "type": key[0],
                "type_version": key[1],
                "implementation_digest": value.implementation_digest,
                "asset_digests": value.asset_digests,
            }
            for key, value in sorted(implementations.items())
            if key in available
        ],
    }
    return {**snapshot, "registry_hash": canonical_hash(snapshot)}
