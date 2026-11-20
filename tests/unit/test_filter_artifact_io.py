"""Filter handlers use fenced, immutable artifacts and parent-derived provenance."""

from __future__ import annotations

import copy
import hashlib
import io
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from pypdf import PdfReader

from conceptflowai.artifacts.generated import TABLE_MEDIA_TYPE, GeneratedArtifacts
from conceptflowai.artifacts.repository import ArtifactRecord
from conceptflowai.artifacts.storage import ObjectStorage, StoredObject
from conceptflowai.nodes import handlers
from conceptflowai.nodes.filtering import filter_table
from conceptflowai.nodes.tables import (
    aggregate_table,
    deserialize_table,
    parse_csv,
    serialize_table,
    table_preview,
)
from conceptflowai.runtime.artifact_io import ArtifactBroker
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.runtime.repository import Claim
from conceptflowai.workflows.documents import _storage_json_size, canonical_hash, canonical_json
from tests.unit.test_runtime_worker import claim as fixture_claim

JsonObject = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
DATA = (
    b"region,product,revenue\nNorth,A,0.10\nNorth,B,0.20\nSouth,C,-0.10\n"
    b"West,Huge,9007199254740993.01\nWest,Small,0.09\n"
)


def filtered_definition() -> JsonObject:
    document: JsonObject = json.loads(
        (ROOT / "packages/workflow-schema/fixtures/filtered-sales-report.valid.json").read_text()
    )
    return document


class Fixture:
    """In-memory exact-version storage with a strict mocked authorization fence."""

    def __init__(self, data: bytes = DATA, file_name: str = "exact-sales.csv") -> None:
        self.base = fixture_claim()
        self.document = filtered_definition()
        self.source_id = uuid4()
        self.records: dict[UUID, ArtifactRecord] = {}
        self.producers: dict[UUID, str | None] = {self.source_id: None}
        self.payloads: dict[tuple[str, str], bytes] = {}
        self.prior: dict[str, JsonObject] = {}
        self.staged: dict[tuple[UUID, str], UUID] = {}
        self.generated = Mock(spec=GeneratedArtifacts)
        self.storage = Mock(spec=ObjectStorage)
        self.generated.read_authorized.side_effect = self.authorized
        self.generated.stage.side_effect = self.stage
        self.generated.bind_version.side_effect = self.bind
        self.storage.read.side_effect = lambda key, version, _size: self.payloads[key, version]
        self.storage.put_generated.side_effect = self.put
        self.generated.report_metadata.return_value = {
            "source_file_names": ["unrelated-source.csv"],
            "workflow_revision": 1,
            "run_id": str(self.base.run.id),
            "run_started_at": "2026-11-19T02:00:00+01:00",
            "data_period": "all_rows",
            "columns": ["unrelated"],
        }
        source = self.record(self.source_id, data, "source-v1", file_name, "text/csv")
        self.records[self.source_id] = source
        self.payloads[source.object_key, "source-v1"] = data
        self.snapshot = {
            "artifact_id": str(self.source_id),
            "object_version_id": "source-v1",
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }

    def record(
        self,
        identifier: UUID,
        data: bytes,
        version: str | None,
        file_name: str,
        media_type: str,
        preview: JsonObject | None = None,
    ) -> ArtifactRecord:
        return cast(
            ArtifactRecord,
            SimpleNamespace(
                id=identifier,
                object_key=f"fixture/{self.base.run.id}/{identifier}",
                object_version_id=version,
                media_type=media_type,
                profile="table-json-v1" if media_type == TABLE_MEDIA_TYPE else "csv-upload-v1",
                file_name=file_name,
                verified_sha256=hashlib.sha256(data).hexdigest(),
                expected_size_bytes=len(data),
                preview=copy.deepcopy(preview),
            ),
        )

    def claimed(self, node_id: str) -> Claim:
        nodes = self.document["nodes"]
        ordinal = next(index for index, item in enumerate(nodes) if item["id"] == node_id)
        return replace(
            self.base,
            run=replace(
                self.base.run,
                definition=copy.deepcopy(self.document),
                inputs={"sales_file": str(self.source_id)},
                artifact_snapshots=[copy.deepcopy(self.snapshot)],
            ),
            step=replace(self.base.step, node_id=node_id, ordinal=ordinal),
            prior_outputs=copy.deepcopy(self.prior),
        )

    def broker(self, node_id: str) -> ArtifactBroker:
        return ArtifactBroker(
            self.claimed(node_id),
            cast(GeneratedArtifacts, self.generated),
            cast(ObjectStorage, self.storage),
        )

    def authorized(
        self,
        step_id: UUID,
        token: UUID,
        identifier: UUID,
        *,
        producer_node_id: str | None = None,
    ) -> ArtifactRecord:
        assert step_id == self.base.step.id and token == self.base.lease_token
        if identifier not in self.records or (
            producer_node_id is not None and self.producers[identifier] != producer_node_id
        ):
            raise KernelError("ARTIFACT_UNAVAILABLE")
        return self.records[identifier]

    def stage(
        self,
        step_id: UUID,
        token: UUID,
        output_name: str,
        media_type: str,
        file_name: str,
        size: int,
        digest: str,
        preview: JsonObject,
    ) -> ArtifactRecord:
        assert step_id == self.base.step.id and token == self.base.lease_token
        assert _storage_json_size(preview) <= 65_536
        key = (step_id, file_name)
        if key in self.staged:
            return self.records[self.staged[key]]
        identifier = uuid4()
        self.staged[key] = identifier
        self.records[identifier] = cast(
            ArtifactRecord,
            SimpleNamespace(
                id=identifier,
                object_key=f"fixture/{self.base.run.id}/{identifier}",
                object_version_id=None,
                media_type=media_type,
                profile="table-json-v1" if media_type == TABLE_MEDIA_TYPE else "pdf-report-v1",
                file_name=file_name,
                verified_sha256=digest,
                expected_size_bytes=size,
                preview=copy.deepcopy(preview),
            ),
        )
        return self.records[identifier]

    def put(self, key: str, data: bytes, media_type: str) -> StoredObject:
        version = "generated-v1"
        self.payloads[key, version] = data
        return StoredObject(key, version, len(data), media_type, datetime.now(UTC))

    def bind(self, identifier: UUID, step_id: UUID, token: UUID, version: str) -> bool:
        assert step_id == self.base.step.id and token == self.base.lease_token
        source = self.records[identifier]
        changed = copy.copy(source)
        object.__setattr__(changed, "object_version_id", version)
        self.records[identifier] = changed
        return True

    def execute(self, node_id: str) -> tuple[JsonObject, ArtifactBroker]:
        capability = self.broker(node_id)
        node = capability.node
        context = NodeContext(
            self.base.run.id,
            self.base.run.workspace_id,
            self.base.step.id,
            self.base.attempt_id,
            artifacts=capability,
        )
        if node_id == "parse":
            output = handlers.read_csv(
                {"artifact_id": str(self.source_id)}, node["config"], context
            )
        elif node_id == "filter":
            output = handlers.filter_rows(
                {"table_artifact": self.prior["parse"]["table_artifact"]}, node["config"], context
            )
        elif node_id == "aggregate":
            output = handlers.aggregate(
                {"table_artifact": self.prior["filter"]["table_artifact"]}, node["config"], context
            )
        else:
            output = handlers.render_pdf(
                {"metrics": self.prior["aggregate"]["metrics"]}, node["config"], context
            )
        self.prior[node_id] = copy.deepcopy(output)
        identifier = UUID(output.get("table_artifact", output.get("artifact_id")))
        self.producers[identifier] = node_id
        return output, capability

    def table(self, node_id: str) -> JsonObject:
        identifier = UUID(self.prior[node_id]["table_artifact"])
        record = self.records[identifier]
        assert record.object_version_id is not None
        return deserialize_table(self.payloads[record.object_key, record.object_version_id])


def test_reader_parent_stamps_exact_source_snapshot_and_overrides_child_source_metadata() -> None:
    fixture = Fixture()
    capability = fixture.broker("parse")
    table = parse_csv(DATA, ["region", "product", "revenue"], 10_000)
    table["metadata"].update(
        source_file_name="private-spoof.csv",
        source_artifact_id=str(uuid4()),
        source_row_count=999,
        source_provenance={"artifact_id": "private-forgery"},
    )
    output = capability.write(
        "table", TABLE_MEDIA_TYPE, "parsed-table.json", serialize_table(table), {}
    )
    record = fixture.records[UUID(output)]
    assert record.object_version_id is not None
    written = deserialize_table(fixture.payloads[record.object_key, record.object_version_id])
    assert written["metadata"]["source_file_name"] == "exact-sales.csv"
    assert written["metadata"]["source_artifact_id"] == str(fixture.source_id)
    assert written["metadata"]["source_row_count"] == 5
    assert written["metadata"]["source_provenance"] == {
        "schema_version": "1.0",
        "artifact_id": str(fixture.source_id),
        "object_version_id": fixture.snapshot["object_version_id"],
        "sha256": fixture.snapshot["sha256"],
    }
    assert "private-spoof" not in json.dumps(record.preview)


@pytest.mark.parametrize("field", ["object_version_id", "sha256", "size_bytes"])
def test_reader_snapshot_mismatch_is_rejected_before_staging(field: str) -> None:
    fixture = Fixture()
    fixture.snapshot[field] = 999 if field == "size_bytes" else "private-wrong-version"
    capability = fixture.broker("parse")
    with pytest.raises(KernelError) as caught:
        capability.write(
            "table",
            TABLE_MEDIA_TYPE,
            "parsed-table.json",
            serialize_table(parse_csv(DATA, ["region", "product", "revenue"], 10_000)),
            {},
        )
    assert caught.value.code == "FILTER_PROVENANCE_INVALID"
    fixture.generated.stage.assert_not_called()


def test_filter_parent_recomputes_rows_and_stores_private_lineage_outside_preview() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    output, capability = fixture.execute("filter")
    assert {key: value for key, value in output.items() if key != "table_artifact"} == {
        "input_row_count": 5,
        "matched_row_count": 2,
        "excluded_row_count": 3,
    }
    filtered = fixture.table("filter")
    assert filtered["rows"] == [["North", "A", "0.10"], ["North", "B", "0.20"]]
    provenance = filtered["metadata"]["filter_provenance"]
    assert provenance["retained_row_ordinals"] == [1, 2]
    assert provenance["run_id"] == str(fixture.base.run.id)
    assert provenance["config_sha256"] == canonical_hash(capability.node["config"])
    assert provenance["input_artifact_id"] == fixture.prior["parse"]["table_artifact"]
    record = fixture.records[UUID(output["table_artifact"])]
    assert record.preview is not None
    assert record.preview["selection"] == filtered["metadata"]["selection"]
    assert record.preview["data_period"] == "filtered_rows"
    for field in [
        "filter_provenance",
        "retained_row_ordinals",
        "config_sha256",
        "source_provenance",
    ]:
        assert field not in json.dumps(record.preview)
    assert capability.generated_artifact_ids == [record.id]


@pytest.mark.parametrize("mutation", ["cell", "scope", "selection", "provenance", "source"])
def test_filter_parent_rejects_tampered_child_table_or_metadata(mutation: str) -> None:
    fixture = Fixture()
    fixture.execute("parse")
    capability = fixture.broker("filter")
    candidate = filter_table(fixture.table("parse"), capability.node["config"]).table
    if mutation == "cell":
        candidate["rows"][0][2] = "999.00"
    elif mutation == "scope":
        candidate["metadata"]["data_period"] = "all_rows"
    elif mutation == "selection":
        candidate["metadata"]["selection"] = {"matched_row_count": 999}
    elif mutation == "provenance":
        candidate["metadata"]["filter_provenance"] = {"config_sha256": "private-forgery"}
    else:
        candidate["metadata"]["source_file_name"] = "private-forgery.csv"
    staged_before = fixture.generated.stage.call_count
    with pytest.raises(KernelError) as caught:
        capability.write(
            "table", TABLE_MEDIA_TYPE, "filtered-table.json", serialize_table(candidate), {}
        )
    assert caught.value.code == "FILTER_OUTPUT_INVALID"
    assert fixture.generated.stage.call_count == staged_before
    assert "private-forgery" not in str(caught.value)


def test_filtered_aggregate_and_pdf_use_exact_bound_producer_scope() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    aggregate_output, _ = fixture.execute("aggregate")
    assert aggregate_output["metrics"] == [{"region": "North", "revenue_total": "0.30"}]
    aggregated = fixture.table("aggregate")
    assert aggregated["metadata"]["selection"] == fixture.table("filter")["metadata"]["selection"]
    capability = fixture.broker("pdf")
    metadata = capability.metadata()
    assert metadata["source_file_name"] == "exact-sales.csv"
    assert metadata["columns"] == ["region", "revenue_total"]
    assert metadata["source_row_count"] == 5
    assert metadata["selection"] == {
        "schema_version": "1.0",
        "input_row_count": 5,
        "matched_row_count": 2,
        "excluded_row_count": 3,
    }
    assert "provenance" not in json.dumps(metadata) and "config_sha256" not in json.dumps(metadata)
    output, _ = fixture.execute("pdf")
    record = fixture.records[UUID(output["artifact_id"])]
    assert record.object_version_id is not None
    assert record.file_name == "workflow-report.pdf"
    data = fixture.payloads[record.object_key, record.object_version_id]
    content = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)
    assert "Workflow report" in content
    assert "Filtered rows: 2 of 5; no temporal filter" in content
    assert "0.30" in content and "all rows" not in content
    assert any(
        call.kwargs.get("producer_node_id") == "aggregate"
        for call in fixture.generated.read_authorized.call_args_list
    )


def test_pdf_cannot_substitute_another_successful_producers_table() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    fixture.execute("aggregate")
    fixture.prior["aggregate"]["table_artifact"] = fixture.prior["parse"]["table_artifact"]
    with pytest.raises(KernelError) as caught:
        fixture.broker("pdf").metadata()
    assert caught.value.code == "ARTIFACT_UNAVAILABLE"


def test_pdf_rejects_inline_metrics_that_differ_from_the_bound_aggregate_artifact() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    fixture.execute("aggregate")
    assert fixture.table("aggregate")["rows"] == [["North", "0.30"]]
    fixture.prior["aggregate"]["metrics"][0]["revenue_total"] = "private-inline-forgery"
    before = fixture.generated.stage.call_count
    with pytest.raises(KernelError) as caught:
        fixture.broker("pdf").metadata()
    assert caught.value.code == "FILTER_OUTPUT_INVALID"
    assert fixture.generated.stage.call_count == before
    assert "private-inline-forgery" not in str(caught.value)
    assert fixture.table("aggregate")["rows"] == [["North", "0.30"]]


@pytest.mark.parametrize("missing", ["binding", "reference", "preview_selection"])
def test_filtered_pdf_cannot_fall_back_to_all_rows_when_bound_scope_is_missing(
    missing: str,
) -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    fixture.execute("aggregate")
    if missing == "binding":
        next(node for node in fixture.document["nodes"] if node["id"] == "pdf")["inputs"] = {}
    elif missing == "reference":
        del fixture.prior["aggregate"]["table_artifact"]
    else:
        identifier = UUID(fixture.prior["aggregate"]["table_artifact"])
        changed = copy.copy(fixture.records[identifier])
        preview = copy.deepcopy(changed.preview)
        assert preview is not None
        del preview["selection"]
        object.__setattr__(changed, "preview", preview)
        fixture.records[identifier] = changed
    with pytest.raises(KernelError) as caught:
        fixture.broker("pdf").metadata()
    assert caught.value.code == "FILTER_PROVENANCE_INVALID"


def test_aggregate_parent_recomputes_metric_table_before_staging() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    capability = fixture.broker("aggregate")
    candidate, _ = aggregate_table(fixture.table("filter"), capability.node["config"])
    candidate["rows"][0][1] = "999.00"
    before = fixture.generated.stage.call_count
    with pytest.raises(KernelError) as caught:
        capability.write(
            "table", TABLE_MEDIA_TYPE, "aggregate-table.json", serialize_table(candidate), {}
        )
    assert caught.value.code == "FILTER_OUTPUT_INVALID"
    assert fixture.generated.stage.call_count == before


@pytest.mark.parametrize(
    "field", ["run_id", "config_sha256", "input_object_version_id", "retained_row_ordinals"]
)
def test_aggregate_rejects_invalid_filter_lineage_before_staging(field: str) -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    identifier = UUID(fixture.prior["filter"]["table_artifact"])
    record = fixture.records[identifier]
    table = fixture.table("filter")
    table["metadata"]["filter_provenance"][field] = (
        [2, 1] if field == "retained_row_ordinals" else "private-forgery"
    )
    changed_data = serialize_table(table)
    changed = copy.copy(record)
    object.__setattr__(changed, "verified_sha256", hashlib.sha256(changed_data).hexdigest())
    object.__setattr__(changed, "expected_size_bytes", len(changed_data))
    fixture.records[identifier] = changed
    assert record.object_version_id is not None
    fixture.payloads[record.object_key, record.object_version_id] = changed_data
    capability = fixture.broker("aggregate")
    candidate, _ = aggregate_table(table, capability.node["config"])
    before = fixture.generated.stage.call_count
    with pytest.raises(KernelError) as caught:
        capability.write(
            "table", TABLE_MEDIA_TYPE, "aggregate-table.json", serialize_table(candidate), {}
        )
    assert caught.value.code == "FILTER_PROVENANCE_INVALID"
    assert fixture.generated.stage.call_count == before


@pytest.mark.parametrize(
    "mutation",
    [
        "filter_selection_bool",
        "filter_row_count_bool",
        "filter_scope_missing",
        "reader_row_count_mismatch",
        "reader_source_count_mismatch",
        "reader_row_count_bool",
        "reader_source_count_bool",
    ],
)
def test_filter_lineage_rejects_preview_type_scope_and_original_input_count_tampering(
    mutation: str,
) -> None:
    fixture = Fixture(b"region,product,revenue\nNorth,A,0.10\n")
    fixture.execute("parse")
    fixture.execute("filter")
    producer = "filter" if mutation.startswith("filter") else "parse"
    identifier = UUID(fixture.prior[producer]["table_artifact"])
    changed = copy.copy(fixture.records[identifier])
    preview = copy.deepcopy(changed.preview)
    assert preview is not None
    if mutation == "filter_selection_bool":
        # True compares equal to the valid numeric count 1 under plain dict equality.
        preview["selection"]["matched_row_count"] = True
    elif mutation == "filter_scope_missing":
        del preview["data_period"]
    elif mutation == "filter_row_count_bool" or mutation == "reader_row_count_bool":
        preview["row_count"] = True
    elif mutation == "reader_source_count_bool":
        preview["source_row_count"] = True
    elif mutation == "reader_row_count_mismatch":
        preview["row_count"] = 2
    else:
        preview["source_row_count"] = 2
    object.__setattr__(changed, "preview", preview)
    fixture.records[identifier] = changed
    capability = fixture.broker("aggregate")
    candidate, _ = aggregate_table(fixture.table("filter"), capability.node["config"])
    before = fixture.generated.stage.call_count
    with pytest.raises(KernelError) as caught:
        capability.write(
            "table", TABLE_MEDIA_TYPE, "aggregate-table.json", serialize_table(candidate), {}
        )
    assert caught.value.code == "FILTER_PROVENANCE_INVALID"
    assert fixture.generated.stage.call_count == before


def test_filter_read_fences_exact_producer_and_rechecks_version_after_storage() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    identifier = UUID(fixture.prior["parse"]["table_artifact"])
    record = fixture.records[identifier]
    changed = copy.copy(record)
    object.__setattr__(changed, "object_version_id", "other-version")
    fixture.generated.read_authorized.side_effect = [record, changed]
    capability = fixture.broker("filter")
    with pytest.raises(KernelError) as caught:
        capability.read(str(identifier))
    assert caught.value.code == "ARTIFACT_INTEGRITY_INVALID"
    for call in fixture.generated.read_authorized.call_args_list[-2:]:
        assert call.kwargs == {"producer_node_id": "parse"}


@pytest.mark.parametrize("code", ["ARTIFACT_UNAVAILABLE", "LEASE_LOST"])
def test_denied_or_expired_filter_read_never_reaches_storage(code: str) -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.storage.read.reset_mock()
    fixture.generated.read_authorized.side_effect = KernelError(code)
    with pytest.raises(KernelError) as caught:
        fixture.broker("filter").read(fixture.prior["parse"]["table_artifact"])
    assert caught.value.code == code
    fixture.storage.read.assert_not_called()


def test_filter_read_rejects_a_table_owned_by_another_producer_before_storage() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    identifier = UUID(fixture.prior["parse"]["table_artifact"])
    fixture.producers[identifier] = "aggregate"
    fixture.storage.read.reset_mock()
    with pytest.raises(KernelError) as caught:
        fixture.broker("filter").read(str(identifier))
    assert caught.value.code == "ARTIFACT_UNAVAILABLE"
    fixture.storage.read.assert_not_called()


def test_filter_handler_rejects_a_non_table_profile() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    identifier = UUID(fixture.prior["parse"]["table_artifact"])
    wrong = copy.copy(fixture.records[identifier])
    object.__setattr__(wrong, "profile", "csv-upload-v1")
    fixture.records[identifier] = wrong
    before = fixture.generated.stage.call_count
    with pytest.raises(KernelError) as caught:
        fixture.execute("filter")
    assert caught.value.code == "TYPED_TABLE_REQUIRED"
    assert fixture.generated.stage.call_count == before


def test_filter_retry_reuses_staged_version_and_records_artifact_once() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.storage.put_generated.reset_mock()
    output, capability = fixture.execute("filter")
    source = fixture.table("parse")
    candidate = filter_table(source, capability.node["config"]).table
    repeated = capability.write(
        "table", TABLE_MEDIA_TYPE, "filtered-table.json", serialize_table(candidate), {}
    )
    assert repeated == output["table_artifact"]
    assert fixture.storage.put_generated.call_count == 1
    assert capability.generated_artifact_ids == [UUID(repeated)]


def test_filter_stage_budget_failure_never_uploads_or_exposes_generated_output() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.storage.put_generated.reset_mock()
    fixture.generated.stage.side_effect = KernelError("ARTIFACT_BUDGET_EXCEEDED")
    with pytest.raises(KernelError) as caught:
        fixture.execute("filter")
    assert caught.value.code == "ARTIFACT_BUDGET_EXCEEDED"
    fixture.storage.put_generated.assert_not_called()
    assert "filter" not in fixture.prior


def test_filter_upload_losing_lease_cannot_be_returned_or_promoted() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    capability = fixture.broker("filter")
    fixture.generated.bind_version.side_effect = None
    fixture.generated.bind_version.return_value = False
    context = NodeContext(
        fixture.base.run.id,
        fixture.base.run.workspace_id,
        fixture.base.step.id,
        fixture.base.attempt_id,
        artifacts=capability,
    )
    with pytest.raises(KernelError) as caught:
        handlers.filter_rows(
            {"table_artifact": fixture.prior["parse"]["table_artifact"]},
            capability.node["config"],
            context,
        )
    assert caught.value.code == "LEASE_LOST"
    assert capability.generated_artifact_ids == []


def test_cancelled_filter_handler_stops_before_reading_private_artifact() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    capability = fixture.broker("filter")
    fixture.generated.read_authorized.reset_mock()
    context = NodeContext(
        fixture.base.run.id,
        fixture.base.run.workspace_id,
        fixture.base.step.id,
        fixture.base.attempt_id,
        artifacts=capability,
        cancelled=lambda: True,
    )
    with pytest.raises(KernelError) as caught:
        handlers.filter_rows(
            {"table_artifact": fixture.prior["parse"]["table_artifact"]},
            capability.node["config"],
            context,
        )
    assert caught.value.code == "EXECUTION_CANCELLED"
    fixture.generated.read_authorized.assert_not_called()


def test_filter_preview_and_stage_digest_cover_parent_stamped_bytes() -> None:
    fixture = Fixture()
    fixture.execute("parse")
    fixture.execute("filter")
    args = fixture.generated.stage.call_args.args
    identifier = UUID(fixture.prior["filter"]["table_artifact"])
    record = fixture.records[identifier]
    assert record.object_version_id is not None
    stored = fixture.payloads[record.object_key, record.object_version_id]
    assert args[5] == len(stored)
    assert args[6] == hashlib.sha256(stored).hexdigest()
    assert _storage_json_size(args[7]) <= 65_536
    assert len(canonical_json(args[7])) <= 65_536
    assert table_preview(deserialize_table(stored))["row_count"] == 2


def test_filter_preview_reserves_jsonb_spacing_and_added_source_selection_fields() -> None:
    names = ["region", "product", "revenue"] + [f"extra{index}" for index in range(8)]
    row = ["North", "A", "1"] + ["x" * 396] * 8
    data = (",".join(names) + "\n" + (",".join(row) + "\n") * 20).encode()
    fixture = Fixture(data, file_name="s" * 196 + ".csv")
    fixture.execute("parse")
    fixture.execute("filter")
    stored = fixture.table("filter")
    raw_preview = table_preview(stored)
    assert len(raw_preview["rows"]) == 20
    augmented = {
        **raw_preview,
        "source_file_name": "s" * 196 + ".csv",
        "source_row_count": 20,
        "currency": None,
        "data_period": "filtered_rows",
        "selection": stored["metadata"]["selection"],
    }
    assert len(canonical_json(raw_preview)) < 65_536
    assert _storage_json_size(augmented) > 65_536
    record = fixture.records[UUID(fixture.prior["filter"]["table_artifact"])]
    assert record.preview is not None
    assert _storage_json_size(record.preview) <= 65_536
    assert len(record.preview["rows"]) < 20
    assert record.preview["row_count"] == stored["row_count"] == 20
    assert record.preview["truncated"] is True
