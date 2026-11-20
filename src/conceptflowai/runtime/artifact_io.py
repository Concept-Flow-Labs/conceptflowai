"""Fenced parent-side artifact capabilities and bounded JSON RPC for trusted nodes."""

import base64
import hashlib
from multiprocessing.connection import Connection
from typing import Any, cast
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.artifacts.generated import (
    PDF_MEDIA_TYPE,
    TABLE_MEDIA_TYPE,
    GeneratedArtifacts,
)
from conceptflowai.artifacts.repository import ArtifactRecord
from conceptflowai.artifacts.storage import (
    ObjectStorage,
    StorageError,
    StorageLimitExceeded,
    StorageMissing,
)
from conceptflowai.nodes.selection import validated_selection
from conceptflowai.runtime.context import ArtifactData, ArtifactIO
from conceptflowai.runtime.kernel import KernelError, resolve_pointer
from conceptflowai.runtime.repository import Claim
from conceptflowai.workflows.documents import _storage_json_size, canonical_hash, canonical_json

MAX_ARTIFACT_BYTES = 26_214_400
MAX_ARTIFACT_IPC_BYTES = 40 * 1_048_576
_ALLOWED_OUTPUTS = {
    "file.read_csv": ("table", TABLE_MEDIA_TYPE, "parsed-table.json"),
    "file.read_xlsx": ("table", TABLE_MEDIA_TYPE, "parsed-table.json"),
    "table.aggregate": ("table", TABLE_MEDIA_TYPE, "aggregate-table.json"),
    "table.filter": ("table", TABLE_MEDIA_TYPE, "filtered-table.json"),
    "report.render_pdf": ("report", PDF_MEDIA_TYPE, "workflow-report.pdf"),
}


def _bytes(value: Any) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((MAX_ARTIFACT_BYTES + 2) // 3):
        raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
    try:
        result = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise KernelError("ARTIFACT_DATA_INVALID") from None
    if not 0 < len(result) <= MAX_ARTIFACT_BYTES:
        raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
    return result


class ChildArtifactIO:
    """Only file content and safe metadata cross IPC; no service clients or keys."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def _request(self, request: dict[str, Any]) -> dict[str, Any]:
        encoded = canonical_json(request)
        if len(encoded) > MAX_ARTIFACT_IPC_BYTES:
            raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
        try:
            self.connection.send_bytes(encoded)
            import json

            reply = json.loads(self.connection.recv_bytes(MAX_ARTIFACT_IPC_BYTES))
        except (OSError, ValueError, TypeError, EOFError, RecursionError):
            raise KernelError("ARTIFACT_IO_UNAVAILABLE", retryable=True) from None
        if not isinstance(reply, dict) or type(reply.get("rpc_result")) is not bool:
            raise KernelError("ARTIFACT_IO_INVALID")
        if not reply["rpc_result"]:
            raise KernelError(
                reply.get("code", "ARTIFACT_IO_UNAVAILABLE"),
                retryable=reply.get("retryable") is True,
                details=reply.get("details") if isinstance(reply.get("details"), dict) else None,
            )
        result = reply.get("result")
        if not isinstance(result, dict):
            raise KernelError("ARTIFACT_IO_INVALID")
        return result

    def read(self, artifact_id: str) -> ArtifactData:
        result = self._request({"rpc": "read", "artifact_id": artifact_id})
        try:
            return ArtifactData(
                artifact_id=str(UUID(result["artifact_id"])),
                media_type=result["media_type"],
                profile=result["profile"],
                file_name=result["file_name"],
                data=_bytes(result["data"]),
            )
        except (ValueError, TypeError, KeyError):
            raise KernelError("ARTIFACT_IO_INVALID") from None

    def write(
        self,
        output_name: str,
        media_type: str,
        file_name: str,
        data: bytes,
        preview: dict[str, Any],
    ) -> str:
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_ARTIFACT_BYTES:
            raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
        result = self._request(
            {
                "rpc": "write",
                "output_name": output_name,
                "media_type": media_type,
                "file_name": file_name,
                "data": base64.b64encode(data).decode(),
                "preview": preview,
            }
        )
        try:
            return str(UUID(result["artifact_id"]))
        except (KeyError, ValueError, TypeError):
            raise KernelError("ARTIFACT_IO_INVALID") from None

    def metadata(self) -> dict[str, Any]:
        return self._request({"rpc": "metadata"})


def handle_artifact_request(io: ArtifactIO, request: Any) -> dict[str, Any]:
    try:
        if not isinstance(request, dict):
            raise KernelError("ARTIFACT_IO_INVALID")
        if request.get("rpc") == "read" and set(request) == {"rpc", "artifact_id"}:
            payload = io.read(str(UUID(request["artifact_id"])))
            result = {
                "artifact_id": payload.artifact_id,
                "media_type": payload.media_type,
                "profile": payload.profile,
                "file_name": payload.file_name,
                "data": base64.b64encode(payload.data).decode(),
            }
        elif request.get("rpc") == "write" and set(request) == {
            "rpc",
            "output_name",
            "media_type",
            "file_name",
            "data",
            "preview",
        }:
            identifier = io.write(
                request["output_name"],
                request["media_type"],
                request["file_name"],
                _bytes(request["data"]),
                request["preview"],
            )
            result = {"artifact_id": identifier}
        elif request == {"rpc": "metadata"}:
            result = io.metadata()
        else:
            raise KernelError("ARTIFACT_IO_INVALID")
        reply = {"rpc_result": True, "result": result}
        if len(canonical_json(reply)) > MAX_ARTIFACT_IPC_BYTES:
            raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
        return reply
    except KernelError as error:
        return {
            "rpc_result": False,
            "code": error.code,
            "retryable": error.retryable,
            "details": error.details,
        }
    except SQLAlchemyError:
        return {"rpc_result": False, "code": "DEPENDENCY_UNAVAILABLE", "retryable": True}
    except Exception:
        return {"rpc_result": False, "code": "ARTIFACT_IO_INVALID", "retryable": False}


class ArtifactBroker:
    """One active attempt's capability; every operation rechecks its database fence."""

    def __init__(self, claim: Claim, generated: GeneratedArtifacts, storage: ObjectStorage) -> None:
        self.claim, self.generated, self.storage = claim, generated, storage
        self.generated_artifact_ids: list[UUID] = []
        self.node = next(
            node for node in claim.run.definition["nodes"] if node["id"] == claim.step.node_id
        )
        self.filtered_run = any(
            node["type"] == "table.filter" for node in claim.run.definition["nodes"]
        )
        self.read_producers: dict[str, str] = {}
        self.allowed_reads: set[str] = set()
        for name, binding in self.node["inputs"].items():
            if name not in {"artifact_id", "table_artifact"}:
                continue
            if binding["source"] == "literal":
                value = binding["value"]
            elif binding["source"] == "input":
                value = resolve_pointer(claim.run.inputs, binding["pointer"])
            elif binding["source"] == "node":
                value = resolve_pointer(
                    claim.prior_outputs.get(binding["node_id"], {}), binding["pointer"]
                )
            else:
                continue
            if isinstance(value, str):
                try:
                    self.allowed_reads.add(str(UUID(value)))
                    if binding["source"] == "node":
                        self.read_producers[str(UUID(value))] = binding["node_id"]
                except ValueError:
                    continue

    def read(self, artifact_id: str) -> ArtifactData:
        try:
            identifier = UUID(artifact_id)
        except (ValueError, TypeError, AttributeError):
            raise KernelError("ARTIFACT_UNAVAILABLE") from None
        if str(identifier) not in self.allowed_reads:
            raise KernelError("ARTIFACT_UNAVAILABLE")
        producer = self.read_producers.get(str(identifier)) if self.filtered_run else None
        return self._read_payload(identifier, producer)[0]

    def _authorized(self, identifier: UUID, producer: str | None = None) -> ArtifactRecord:
        if producer is None:
            return self.generated.read_authorized(
                self.claim.step.id, self.claim.lease_token, identifier
            )
        return self.generated.read_authorized(
            self.claim.step.id, self.claim.lease_token, identifier, producer_node_id=producer
        )

    def _read_payload(
        self, identifier: UUID, producer: str | None = None
    ) -> tuple[ArtifactData, ArtifactRecord]:
        record = self._authorized(identifier, producer)
        if record.object_version_id is None or record.verified_sha256 is None:
            raise KernelError("ARTIFACT_UNAVAILABLE")
        try:
            data = self.storage.read(
                record.object_key, record.object_version_id, record.expected_size_bytes
            )
        except StorageMissing:
            raise KernelError("ARTIFACT_UNAVAILABLE") from None
        except StorageLimitExceeded:
            raise KernelError("ARTIFACT_INTEGRITY_INVALID") from None
        except StorageError:
            raise KernelError("STORAGE_UNAVAILABLE", retryable=True) from None
        if (
            len(data) != record.expected_size_bytes
            or hashlib.sha256(data).hexdigest() != record.verified_sha256
        ):
            raise KernelError("ARTIFACT_INTEGRITY_INVALID")
        confirmed = self._authorized(identifier, producer)
        if (
            confirmed.object_version_id != record.object_version_id
            or confirmed.verified_sha256 != record.verified_sha256
            or confirmed.expected_size_bytes != record.expected_size_bytes
        ):
            raise KernelError("ARTIFACT_INTEGRITY_INVALID")
        return (
            ArtifactData(str(record.id), record.media_type, record.profile, record.file_name, data),
            record,
        )

    def _definition_node(self, identifier: str) -> dict[str, Any]:
        for node in self.claim.run.definition["nodes"]:
            if node["id"] == identifier:
                return cast(dict[str, Any], node)
        raise KernelError("FILTER_PROVENANCE_INVALID")

    def _reference(self, node: dict[str, Any], name: str) -> tuple[UUID, str | None]:
        binding = node["inputs"].get(name, {})
        try:
            producer = None
            if binding.get("source") == "node":
                producer = binding["node_id"]
                value = resolve_pointer(
                    self.claim.prior_outputs.get(producer, {}), binding["pointer"]
                )
            elif binding.get("source") == "input":
                value = resolve_pointer(self.claim.run.inputs, binding["pointer"])
            elif binding.get("source") == "literal":
                value = binding["value"]
            else:
                raise ValueError
            return UUID(value), producer
        except (ValueError, TypeError, KeyError, AttributeError):
            raise KernelError("FILTER_PROVENANCE_INVALID") from None

    def _input_table(self, node: dict[str, Any]) -> tuple[dict[str, Any], ArtifactRecord, str]:
        from conceptflowai.nodes.tables import deserialize_table

        identifier, producer = self._reference(node, "table_artifact")
        if producer is None:
            raise KernelError("FILTER_PROVENANCE_INVALID")
        payload, record = self._read_payload(identifier, producer)
        if payload.media_type != TABLE_MEDIA_TYPE or payload.profile != "table-json-v1":
            raise KernelError("TYPED_TABLE_REQUIRED")
        return deserialize_table(payload.data), record, producer

    def _reader_metadata(self, table: dict[str, Any]) -> None:
        identifier, producer = self._reference(self.node, "artifact_id")
        if producer is not None:
            raise KernelError("FILTER_PROVENANCE_INVALID")
        source = self._authorized(identifier)
        snapshot = next(
            (
                item
                for item in self.claim.run.artifact_snapshots
                if item["artifact_id"] == str(identifier)
            ),
            None,
        )
        if (
            snapshot is None
            or source.object_version_id is None
            or source.verified_sha256 is None
            or snapshot["object_version_id"] != source.object_version_id
            or snapshot["sha256"] != source.verified_sha256
            or snapshot["size_bytes"] != source.expected_size_bytes
        ):
            raise KernelError("FILTER_PROVENANCE_INVALID")
        metadata = table["metadata"]
        if metadata.get("data_period") != "all_rows" or any(
            key in metadata for key in ("selection", "filter_provenance")
        ):
            raise KernelError("FILTER_PROVENANCE_INVALID")
        metadata.update(
            source_artifact_id=str(identifier),
            source_file_name=source.file_name,
            source_sha256=source.verified_sha256,
            source_size_bytes=source.expected_size_bytes,
            source_row_count=table["row_count"],
            source_provenance={
                "schema_version": "1.0",
                "artifact_id": str(identifier),
                "object_version_id": source.object_version_id,
                "sha256": source.verified_sha256,
            },
        )

    def _filter_output(self, table: dict[str, Any]) -> None:
        from conceptflowai.nodes.filtering import filter_table

        source, record, producer = self._input_table(self.node)
        if self._definition_node(producer)["type"] not in {"file.read_csv", "file.read_xlsx"}:
            raise KernelError("FILTER_PROVENANCE_INVALID")
        expected = filter_table(source, self.node["config"])
        if canonical_json(table) != canonical_json(expected.table):
            raise KernelError("FILTER_OUTPUT_INVALID")
        table["metadata"]["selection"] = {
            "schema_version": "1.0",
            "input_row_count": expected.input_row_count,
            "matched_row_count": expected.matched_row_count,
            "excluded_row_count": expected.excluded_row_count,
        }
        table["metadata"]["filter_provenance"] = {
            "schema_version": "1.0",
            "run_id": str(self.claim.run.id),
            "filter_node_id": self.node["id"],
            "config_sha256": canonical_hash(self.node["config"]),
            "input_artifact_id": str(record.id),
            "input_object_version_id": record.object_version_id,
            "input_sha256": record.verified_sha256,
            "input_producer_node_id": producer,
            "retained_row_ordinals": list(expected.retained_row_ordinals),
        }
        self._validated_lineage(table, None)

    def _validated_lineage(
        self, table: dict[str, Any], record: ArtifactRecord | None
    ) -> dict[str, Any]:
        try:
            metadata = table["metadata"]
            selection = validated_selection(
                metadata.get("selection"), metadata.get("source_row_count")
            )
            if record is not None:
                preview = record.preview or {}
                preview_selection = validated_selection(
                    preview.get("selection"), preview.get("source_row_count")
                )
                if (
                    preview_selection != selection
                    or preview.get("data_period") != "filtered_rows"
                    or type(preview.get("row_count")) is not int
                    or preview["row_count"] != table["row_count"]
                ):
                    raise ValueError
            provenance = metadata["filter_provenance"]
            if (
                metadata.get("data_period") != "filtered_rows"
                or not isinstance(provenance, dict)
                or set(provenance)
                != {
                    "schema_version",
                    "run_id",
                    "filter_node_id",
                    "config_sha256",
                    "input_artifact_id",
                    "input_object_version_id",
                    "input_sha256",
                    "input_producer_node_id",
                    "retained_row_ordinals",
                }
                or provenance["schema_version"] != "1.0"
                or provenance["run_id"] != str(self.claim.run.id)
                or metadata["source_row_count"] != selection["input_row_count"]
                or table["row_count"] > selection["matched_row_count"]
            ):
                raise ValueError
            filter_node = self._definition_node(provenance["filter_node_id"])
            if (
                filter_node["type"] != "table.filter"
                or canonical_hash(filter_node["config"]) != provenance["config_sha256"]
            ):
                raise ValueError
            identifier, producer = self._reference(filter_node, "table_artifact")
            if producer is None or self._definition_node(producer)["type"] not in {
                "file.read_csv",
                "file.read_xlsx",
            }:
                raise ValueError
            parent = self._authorized(identifier, producer)
            parent_preview = parent.preview or {}
            if (
                parent.object_version_id is None
                or parent.verified_sha256 is None
                or provenance["input_artifact_id"] != str(identifier)
                or provenance["input_producer_node_id"] != producer
                or provenance["input_object_version_id"] != parent.object_version_id
                or provenance["input_sha256"] != parent.verified_sha256
                or parent_preview.get("data_period") != "all_rows"
                or type(parent_preview.get("row_count")) is not int
                or parent_preview["row_count"] != selection["input_row_count"]
                or type(parent_preview.get("source_row_count")) is not int
                or parent_preview["source_row_count"] != selection["input_row_count"]
            ):
                raise ValueError
            ordinals = provenance["retained_row_ordinals"]
            if (
                not isinstance(ordinals, list)
                or len(ordinals) != selection["matched_row_count"]
                or any(
                    type(value) is not int or not 1 <= value <= selection["input_row_count"]
                    for value in ordinals
                )
                or any(left >= right for left, right in zip(ordinals, ordinals[1:], strict=False))
            ):
                raise ValueError
            source_id, _ = self._reference(self._definition_node(producer), "artifact_id")
            source = self._authorized(source_id)
            snapshot = next(
                item
                for item in self.claim.run.artifact_snapshots
                if item["artifact_id"] == str(source_id)
            )
            if (
                source.object_version_id is None
                or source.verified_sha256 is None
                or source.object_version_id != snapshot["object_version_id"]
                or source.verified_sha256 != snapshot["sha256"]
                or source.expected_size_bytes != snapshot["size_bytes"]
            ):
                raise ValueError
            if metadata.get("source_provenance") != {
                "schema_version": "1.0",
                "artifact_id": str(source_id),
                "object_version_id": snapshot["object_version_id"],
                "sha256": snapshot["sha256"],
            } or any(
                metadata.get(key) != value
                for key, value in {
                    "source_artifact_id": str(source_id),
                    "source_file_name": source.file_name,
                    "source_sha256": source.verified_sha256,
                    "source_size_bytes": source.expected_size_bytes,
                }.items()
            ):
                raise ValueError
            return selection
        except (ValueError, KeyError, TypeError, StopIteration):
            raise KernelError("FILTER_PROVENANCE_INVALID") from None

    def _aggregate_output(self, table: dict[str, Any]) -> None:
        from conceptflowai.nodes.tables import aggregate_table, aggregate_table_v1_1

        source, record, producer = self._input_table(self.node)
        if source["metadata"].get("data_period") != "filtered_rows":
            if (
                table["metadata"].get("data_period") != "all_rows"
                or "selection" in table["metadata"]
            ):
                raise KernelError("FILTER_PROVENANCE_INVALID")
            return
        self._validated_lineage(source, record)
        if self._definition_node(producer)["type"] not in {"table.filter", "table.aggregate"}:
            raise KernelError("FILTER_PROVENANCE_INVALID")
        calculate = (
            aggregate_table_v1_1 if self.node["type_version"] == "1.1.0" else aggregate_table
        )
        expected, _ = calculate(source, self.node["config"])
        if canonical_json(table) != canonical_json(expected):
            raise KernelError("FILTER_OUTPUT_INVALID")

    def write(
        self,
        output_name: str,
        media_type: str,
        file_name: str,
        data: bytes,
        preview: dict[str, Any],
    ) -> str:
        if _ALLOWED_OUTPUTS.get(self.node["type"]) != (output_name, media_type, file_name):
            raise KernelError("ARTIFACT_WRITE_FORBIDDEN")
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_ARTIFACT_BYTES:
            raise KernelError("ARTIFACT_LIMIT_EXCEEDED")
        if media_type == TABLE_MEDIA_TYPE:
            from conceptflowai.nodes.tables import deserialize_table, serialize_table, table_preview

            table = deserialize_table(data)
            if self.filtered_run:
                if self.node["type"] in {"file.read_csv", "file.read_xlsx"}:
                    self._reader_metadata(table)
                elif self.node["type"] == "table.filter":
                    self._filter_output(table)
                elif self.node["type"] == "table.aggregate":
                    self._aggregate_output(table)
                data = serialize_table(table)
            preview_rows = (
                self.node["config"]["preview_rows"]
                if self.node["type"] == "table.aggregate"
                else 20
            )
            preview = table_preview(table, preview_rows)
            if "source_file_name" in table["metadata"]:
                preview["source_file_name"] = table["metadata"]["source_file_name"]
            preview["source_row_count"] = table["metadata"].get(
                "source_row_count", table["row_count"]
            )
            preview["currency"] = table["metadata"].get("currency")
            preview["data_period"] = table["metadata"].get("data_period", "all_rows")
            if preview["data_period"] == "filtered_rows":
                try:
                    preview["selection"] = validated_selection(
                        table["metadata"].get("selection"), preview["source_row_count"]
                    )
                except ValueError:
                    raise KernelError("FILTER_PROVENANCE_INVALID") from None
            while _storage_json_size(preview) > 65_536:
                if not preview["rows"]:
                    raise KernelError("GENERATED_PREVIEW_INVALID")
                preview["rows"].pop()
                preview["truncated"] = True
        else:
            if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
                raise KernelError("GENERATED_PDF_INVALID")
            if self.filtered_run:
                info = self.metadata()
                binding = self.node["inputs"].get("metrics", {})
                metrics = resolve_pointer(
                    self.claim.prior_outputs.get(binding.get("node_id"), {}),
                    binding.get("pointer", "/metrics"),
                )
                if not isinstance(metrics, list) or not metrics:
                    raise KernelError("FILTER_PROVENANCE_INVALID")
                preview = {
                    "kind": "pdf",
                    "template_id": self.node["config"]["template_id"],
                    "data_period": "filtered_rows",
                    "selection": info["selection"],
                    "source_row_count": info["source_row_count"],
                    "metric_rows": len(metrics),
                }
        digest = hashlib.sha256(data).hexdigest()
        staged = self.generated.stage(
            self.claim.step.id,
            self.claim.lease_token,
            output_name,
            media_type,
            file_name,
            len(data),
            digest,
            preview,
        )
        if staged.object_version_id is None:
            try:
                self.storage.check_ready()
                stored = self.storage.put_generated(staged.object_key, data, media_type)
            except StorageError:
                raise KernelError("STORAGE_UNAVAILABLE", retryable=True) from None
            if not self.generated.bind_version(
                staged.id, self.claim.step.id, self.claim.lease_token, stored.version_id
            ):
                raise KernelError("LEASE_LOST")
        if staged.id not in self.generated_artifact_ids:
            self.generated_artifact_ids.append(staged.id)
        return str(staged.id)

    def metadata(self) -> dict[str, Any]:
        info = self.generated.report_metadata(self.claim.step.id, self.claim.lease_token)
        result: dict[str, Any] = {
            "source_file_name": "; ".join(info["source_file_names"]),
            "workflow_revision": info["workflow_revision"],
            "run_id": info["run_id"],
            "run_started_at": info["run_started_at"],
            "data_period": info.get("data_period", "all_rows"),
            "columns": info["columns"],
        }
        if "selection" in info:
            result["selection"] = info["selection"]
            result["source_row_count"] = info["source_row_count"]
        binding = self.node["inputs"].get("metrics", {})
        if binding.get("source") == "node":
            producer_id = binding["node_id"]
            output = self.claim.prior_outputs.get(producer_id, {})
            producer = next(
                (node for node in self.claim.run.definition["nodes"] if node["id"] == producer_id),
                None,
            )
            if producer and producer["type"] == "table.aggregate":
                result["columns"] = list(producer["config"]["group_by"]) + [
                    metric["output"] for metric in producer["config"]["metrics"]
                ]
            if reference := output.get("table_artifact"):
                record = self.generated.read_authorized(
                    self.claim.step.id, self.claim.lease_token, UUID(reference)
                )
                preview = record.preview or {}
                if "source_file_name" in preview:
                    result["source_file_name"] = preview["source_file_name"]
                if "source_row_count" in preview:
                    result["source_row_count"] = preview["source_row_count"]
                if preview.get("currency") is not None:
                    result["currency"] = preview["currency"]
                if self.filtered_run:
                    from conceptflowai.nodes.tables import deserialize_table

                    payload, record = self._read_payload(UUID(reference), producer_id)
                    table = deserialize_table(payload.data)
                    result["selection"] = self._validated_lineage(table, record)
                    records = [
                        dict(zip((column["name"] for column in table["columns"]), row, strict=True))
                        for row in table["rows"]
                    ]
                    if canonical_json(
                        resolve_pointer(output, binding["pointer"])
                    ) != canonical_json(records):
                        raise KernelError("FILTER_OUTPUT_INVALID")
                    result["data_period"] = "filtered_rows"
                    result["source_file_name"] = table["metadata"]["source_file_name"]
                    result["source_row_count"] = table["metadata"]["source_row_count"]
        if self.filtered_run and (
            result.get("data_period") != "filtered_rows" or "selection" not in result
        ):
            raise KernelError("FILTER_PROVENANCE_INVALID")
        return result
