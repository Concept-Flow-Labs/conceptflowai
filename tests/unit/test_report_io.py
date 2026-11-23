"""Scoped artifact broker, safe RPC boundaries and installed-code verification."""

from __future__ import annotations

import base64
import copy
import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from botocore.stub import Stubber
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.artifacts.generated import PDF_MEDIA_TYPE, TABLE_MEDIA_TYPE, GeneratedArtifacts
from conceptflowai.artifacts.repository import ArtifactRecord
from conceptflowai.artifacts.storage import (
    ObjectStorage,
    StorageError,
    StorageMissing,
    StoredObject,
)
from conceptflowai.nodes import registry
from conceptflowai.nodes.pdf import renderer_assets
from conceptflowai.nodes.tables import parse_csv, serialize_table
from conceptflowai.runtime.artifact_io import ArtifactBroker, handle_artifact_request
from conceptflowai.runtime.context import ArtifactIO
from conceptflowai.runtime.kernel import KernelError
from conceptflowai.runtime.repository import Claim
from conceptflowai.runtime.worker import ProcessExecutor
from tests.unit.test_artifact_storage import BUCKET, KEY, storage
from tests.unit.test_artifact_storage import client as client
from tests.unit.test_runtime_worker import claim as fixture_claim
from tests.unit.test_runtime_worker import context, definition

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

DATA = b"private-file-content"


def claimed(kind: str = "artifact.output", identifier: UUID | None = None) -> Claim:
    item = fixture_claim()
    document = copy.deepcopy(item.run.definition)
    node = document["nodes"][0]
    node["type"] = kind
    node["inputs"] = {"artifact_id": {"source": "literal", "value": str(identifier or uuid4())}}
    return replace(item, run=replace(item.run, definition=document))


def record(
    identifier: UUID, *, version: str | None = "v1", digest: str | None = None
) -> ArtifactRecord:
    return cast(
        ArtifactRecord,
        SimpleNamespace(
            id=identifier,
            media_type="text/csv",
            profile="csv-upload-v1",
            file_name="private.csv",
            object_key=f"artifacts/{uuid4()}/{identifier}",
            object_version_id=version,
            verified_sha256=digest or hashlib.sha256(DATA).hexdigest(),
            expected_size_bytes=len(DATA),
        ),
    )


def broker(item: Claim) -> tuple[ArtifactBroker, Mock, Mock]:
    generated = Mock(spec=GeneratedArtifacts)
    objects = Mock(spec=ObjectStorage)
    objects.read.return_value = DATA
    return (
        ArtifactBroker(item, cast(GeneratedArtifacts, generated), cast(ObjectStorage, objects)),
        generated,
        objects,
    )


def test_same_run_but_unbound_identifier_is_denied_before_metadata_or_storage_lookup() -> None:
    capability, generated, objects = broker(claimed())
    with pytest.raises(KernelError) as caught:
        capability.read(str(uuid4()))
    assert caught.value.code == "ARTIFACT_UNAVAILABLE"
    generated.read_authorized.assert_not_called()
    objects.read.assert_not_called()


def test_bound_read_selects_exact_version_checks_integrity_and_refences_after_network() -> None:
    identifier = uuid4()
    item = claimed(identifier=identifier)
    capability, generated, objects = broker(item)
    source = record(identifier)
    generated.read_authorized.return_value = source
    result = capability.read(str(identifier))
    assert result.data == DATA and result.artifact_id == str(identifier)
    objects.read.assert_called_once_with(source.object_key, "v1", len(DATA))
    assert generated.read_authorized.call_count == 2
    for call in generated.read_authorized.call_args_list:
        assert call.args == (item.step.id, item.lease_token, identifier)


@pytest.mark.parametrize(
    "failure,expected",
    [
        (StorageMissing(), "ARTIFACT_UNAVAILABLE"),
        (StorageError(), "STORAGE_UNAVAILABLE"),
        (b"tampered-private-file", "ARTIFACT_INTEGRITY_INVALID"),
    ],
)
def test_read_failures_preserve_safe_classification(failure: Any, expected: str) -> None:
    identifier = uuid4()
    capability, generated, objects = broker(claimed(identifier=identifier))
    generated.read_authorized.return_value = record(identifier)
    if isinstance(failure, Exception):
        objects.read.side_effect = failure
    else:
        objects.read.return_value = failure
    with pytest.raises(KernelError) as caught:
        capability.read(str(identifier))
    assert caught.value.code == expected
    assert caught.value.retryable is (expected == "STORAGE_UNAVAILABLE")
    assert "private-file" not in str(caught.value)


def test_missing_version_never_falls_back_to_current_object() -> None:
    identifier = uuid4()
    capability, generated, objects = broker(claimed(identifier=identifier))
    generated.read_authorized.return_value = record(identifier, version=None)
    with pytest.raises(KernelError) as caught:
        capability.read(str(identifier))
    assert caught.value.code == "ARTIFACT_UNAVAILABLE"
    objects.read.assert_not_called()


@pytest.mark.parametrize(
    "kind,name,media,file_name",
    [
        ("artifact.output", "report", PDF_MEDIA_TYPE, "workflow-report.pdf"),
        ("report.render_pdf", "other", PDF_MEDIA_TYPE, "workflow-report.pdf"),
        ("report.render_pdf", "report", "text/html", "workflow-report.pdf"),
        ("report.render_pdf", "report", PDF_MEDIA_TYPE, "../../private.pdf"),
    ],
)
def test_write_capability_binds_node_output_media_type_and_file_name(
    kind: str,
    name: str,
    media: str,
    file_name: str,
) -> None:
    capability, generated, objects = broker(claimed(kind))
    with pytest.raises(KernelError) as caught:
        capability.write(name, media, file_name, b"%PDF-1.4\n%%EOF", {})
    assert caught.value.code == "ARTIFACT_WRITE_FORBIDDEN"
    generated.stage.assert_not_called()
    objects.put_generated.assert_not_called()


def test_generated_write_reuses_bound_version_and_deduplicates_promotion_ids() -> None:
    item = claimed("report.render_pdf")
    capability, generated, objects = broker(item)
    identifier = uuid4()
    staged, existing = record(identifier, version=None), record(identifier)
    generated.stage.side_effect = [staged, existing]
    generated.bind_version.return_value = True
    objects.put_generated.return_value = StoredObject(
        staged.object_key, "v1", 16, PDF_MEDIA_TYPE, datetime.now(UTC)
    )
    data = b"%PDF-1.4\n%%EOF"
    for _ in range(2):
        assert capability.write(
            "report", PDF_MEDIA_TYPE, "workflow-report.pdf", data, {"kind": "pdf"}
        ) == str(identifier)
    assert capability.generated_artifact_ids == [identifier]
    objects.put_generated.assert_called_once_with(staged.object_key, data, PDF_MEDIA_TYPE)
    generated.bind_version.assert_called_once_with(identifier, item.step.id, item.lease_token, "v1")
    assert generated.stage.call_args.args[4] == "workflow-report.pdf"
    assert generated.stage.call_args.args[6] == hashlib.sha256(data).hexdigest()


def test_generated_upload_cannot_be_published_after_lease_is_lost() -> None:
    capability, generated, objects = broker(claimed("report.render_pdf"))
    staged = record(uuid4(), version=None)
    generated.stage.return_value = staged
    generated.bind_version.return_value = False
    objects.put_generated.return_value = StoredObject(
        staged.object_key, "v1", 16, PDF_MEDIA_TYPE, datetime.now(UTC)
    )
    with pytest.raises(KernelError) as caught:
        capability.write("report", PDF_MEDIA_TYPE, "workflow-report.pdf", b"%PDF-1.4\n%%EOF", {})
    assert caught.value.code == "LEASE_LOST"
    assert capability.generated_artifact_ids == []


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"rpc": "delete"},
        {"rpc": "read", "artifact_id": str(uuid4()), "bucket": "private"},
        {"rpc": "read", "artifact_id": "not-a-uuid"},
        {
            "rpc": "write",
            "output_name": "report",
            "media_type": PDF_MEDIA_TYPE,
            "file_name": "report.pdf",
            "data": "not-base64!",
            "preview": {},
        },
    ],
)
def test_rpc_rejects_malformed_commands_without_exposing_original_values(payload: Any) -> None:
    io = Mock(spec=ArtifactIO)
    response = handle_artifact_request(cast(ArtifactIO, io), payload)
    assert response["rpc_result"] is False and response["retryable"] is False
    io.read.assert_not_called()
    io.write.assert_not_called()
    assert "private" not in str(response)


def test_rpc_size_bounds_and_database_retry_are_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    io = Mock(spec=ArtifactIO)
    monkeypatch.setattr("conceptflowai.runtime.artifact_io.MAX_ARTIFACT_BYTES", 3)
    response = handle_artifact_request(
        cast(ArtifactIO, io),
        {
            "rpc": "write",
            "output_name": "report",
            "media_type": PDF_MEDIA_TYPE,
            "file_name": "report.pdf",
            "data": base64.b64encode(b"1234").decode(),
            "preview": {},
        },
    )
    assert response["code"] == "ARTIFACT_LIMIT_EXCEEDED"
    io.write.assert_not_called()
    io.read.side_effect = SQLAlchemyError("private database credential")
    response = handle_artifact_request(
        cast(ArtifactIO, io), {"rpc": "read", "artifact_id": str(uuid4())}
    )
    assert response == {"rpc_result": False, "code": "DEPENDENCY_UNAVAILABLE", "retryable": True}
    assert "private" not in str(response)


def test_actual_installed_registry_pins_report_nodes_and_conditional_control() -> None:
    entries = registry.installed_kernel().installed_implementations()
    assert {key[0] for key in entries} == {
        "file.read_csv",
        "file.read_xlsx",
        "table.aggregate",
        "table.filter",
        "report.render_pdf",
        "artifact.output",
        "logic.if",
        "logic.match",
        "logic.merge",
    }
    assert {key[1] for key in entries if key[0] == "table.aggregate"} == {"1.0.0", "1.1.0"}
    assert {key[1] for key in entries if key[0] == "table.filter"} == {"1.0.0"}
    assert len({entry.implementation_digest for entry in entries.values()}) == 10
    for entry in entries.values():
        assert len(entry.implementation_digest) == 64 and int(entry.implementation_digest, 16) >= 0
    pdf = entries["report.render_pdf", "1.0.0"]
    assert {
        "template:sales_digest_v1",
        "font:vera-regular",
        "font:vera-bold",
        "schema:workflow",
        "schema:node_contracts",
    } <= set(pdf.asset_digests)


def change_installation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, component: str) -> None:
    if component == "code":
        monkeypatch.setattr(registry, "_SOURCE_MODULES", ())
    elif component == "font":
        original_assets = renderer_assets

        def changed_assets() -> dict[str, str]:
            result = original_assets()
            result["font:vera-regular"] = "0" * 64
            return result

        monkeypatch.setattr(registry, "renderer_assets", changed_assets)
    else:
        changed = tmp_path / "schema.json"
        changed.write_text('{"modified":"installed-schema"}')
        monkeypatch.setattr(registry, "_contract_path", lambda name: changed)


@pytest.mark.parametrize("component", ["code", "font", "schema"])
def test_cached_registry_rechecks_code_font_and_schema_pins(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    component: str,
) -> None:
    installed = registry.installed_kernel()
    change_installation(monkeypatch, tmp_path, component)
    with pytest.raises(KernelError) as caught:
        registry.verify_current_installation(installed)
    assert caught.value.code == "NODE_IMPLEMENTATION_CHANGED"


@pytest.mark.parametrize("component", ["code", "font", "schema"])
def test_fresh_spawned_child_checks_current_installation_instead_of_parent_cached_pins(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    component: str,
) -> None:
    change_installation(monkeypatch, tmp_path, component)
    incompatible = registry.installed_kernel()
    # The parent's explicit monkeypatch produces a different installation pin.
    # A new interpreter loads the actual code/assets and rejects it before IO.
    with pytest.raises(KernelError) as caught:
        ProcessExecutor().run(
            incompatible,
            definition(),
            "output",
            {"artifact_id": str(uuid4())},
            context(),
            timeout_seconds=15,
            heartbeat=lambda: True,
            heartbeat_seconds=0.1,
            shutdown_grace_seconds=0.1,
        )
    assert caught.value.code == "NODE_IMPLEMENTATION_CHANGED"


def test_s3_generated_put_binds_exact_native_checksum_and_requires_real_version(
    client: S3Client,
) -> None:
    data = b"%PDF-1.4\n%%EOF"
    expected = {
        "Bucket": BUCKET,
        "Key": KEY,
        "Body": data,
        "ContentLength": len(data),
        "ContentType": PDF_MEDIA_TYPE,
        "ChecksumSHA256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
    }
    with Stubber(client) as stub:
        stub.add_response("put_object", {"VersionId": "v1"}, expected)
        result = storage(client).put_generated(KEY, data, PDF_MEDIA_TYPE)
        assert result.version_id == "v1" and result.size_bytes == len(data)
        stub.add_response("put_object", {}, expected)
        with pytest.raises(StorageError):
            storage(client).put_generated(KEY, data, PDF_MEDIA_TYPE)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "data,media", [(b"", PDF_MEDIA_TYPE), (b"x", "text/csv"), (bytearray(b"x"), PDF_MEDIA_TYPE)]
)
def test_s3_generated_put_rejects_empty_untrusted_type_or_nonbytes_payload(
    client: S3Client,
    data: Any,
    media: str,
) -> None:
    with Stubber(client), pytest.raises(StorageError):
        storage(client).put_generated(KEY, data, media)


@pytest.mark.parametrize("preview_rows", [0, 1])
def test_aggregate_preview_obeys_configured_limit_without_truncating_stored_table(
    preview_rows: int,
) -> None:
    item = claimed("table.aggregate")
    item.run.definition["nodes"][0]["config"] = {"preview_rows": preview_rows}
    capability, generated, objects = broker(item)
    generated.stage.return_value = record(uuid4())
    table = parse_csv(b"region,revenue\nNorth,1\nSouth,2\nWest,3\n", ["region", "revenue"], 10)
    data = serialize_table(table)
    capability.write("table", TABLE_MEDIA_TYPE, "aggregate-table.json", data, {"rows": ["spoofed"]})
    arguments = generated.stage.call_args.args
    preview = arguments[7]
    assert preview["rows"] == table["rows"][:preview_rows]
    assert preview["row_count"] == 3 and preview["source_row_count"] == 3
    assert preview["truncated"] is True
    assert arguments[5] == len(data)
    assert arguments[6] == hashlib.sha256(data).hexdigest()
    objects.put_generated.assert_not_called()


@pytest.mark.parametrize("spelling", ["uppercase", "braces"])
def test_bound_uuid_aliases_match_the_canonical_id_used_by_rpc(spelling: str) -> None:
    identifier = uuid4()
    item = claimed(identifier=identifier)
    alias = str(identifier).upper() if spelling == "uppercase" else "{" + str(identifier) + "}"
    item.run.definition["nodes"][0]["inputs"]["artifact_id"]["value"] = alias
    capability, generated, objects = broker(item)
    generated.read_authorized.return_value = record(identifier)
    response = handle_artifact_request(capability, {"rpc": "read", "artifact_id": alias})
    assert response["rpc_result"] is True
    assert response["result"]["artifact_id"] == str(identifier)
    objects.read.assert_called_once()
