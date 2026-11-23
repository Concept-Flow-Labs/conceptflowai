"""Pure edit, publication identity and portable export security regressions."""

import copy
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.workflows.documents import (
    CreateWorkflowRequest,
    InstalledImplementation,
    PatchRequest,
    WorkflowDocumentError,
    admit_draft,
    apply_operations,
    canonical_hash,
    empty_definition,
    export_package,
    publication_issues,
    publication_snapshot,
)
from conceptflowai.workflows.validation import node_manifests, validate_workflow

FIXTURE = Path(__file__).parents[2] / "packages/workflow-schema/fixtures/sales-report.valid.json"


@pytest.fixture
def identity() -> UUID:
    return uuid4()


@pytest.fixture
def document(identity: UUID) -> dict[str, Any]:
    return admit_draft(json.loads(FIXTURE.read_text()), identity)


@pytest.fixture
def installed() -> dict[tuple[str, str], InstalledImplementation]:
    return {
        key: InstalledImplementation(
            "1" * 64,
            {"template:sales_digest_v1": "2" * 64} if key[0] == "report.render_pdf" else {},
        )
        for key in node_manifests()
    }


def patch(document: dict[str, Any], *operations: dict[str, Any]) -> dict[str, Any]:
    request = PatchRequest.model_validate({"operations": list(operations)})
    return apply_operations(document, request.operations)[0]


def test_empty_and_incomplete_drafts_save_without_becoming_valid(identity: UUID) -> None:
    document = admit_draft(empty_definition(identity, "New workflow"), identity)
    assert document["workflow_id"] == "wf_" + identity.hex
    assert document["revision"] == 0
    assert not validate_workflow(document).valid
    assert not publication_issues(document).valid


def test_template_gets_fresh_identity_and_a_detached_copy(
    document: dict[str, Any], identity: UUID
) -> None:
    source = copy.deepcopy(document)
    source["workflow_id"], source["revision"] = "wf_old", 99
    admitted = admit_draft(source, identity)
    assert admitted["workflow_id"] == "wf_" + identity.hex
    assert admitted["revision"] == 0
    admitted["nodes"][0]["config"]["required_columns"].append("country")
    assert source["nodes"][0]["config"]["required_columns"] == ["region", "product", "revenue"]


@pytest.mark.parametrize("payload", [{"name": ""}, {"name": "ok", "workspace_id": "secret"}])
def test_create_request_rejects_invalid_or_immutable_fields(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CreateWorkflowRequest.model_validate(payload)


@pytest.mark.parametrize(
    "operation",
    [
        {"op": "replace_definition", "definition": {}},
        {"op": "set_metadata", "workflow_id": "foreign"},
        {"op": "update_node_config", "node_id": "parse", "path": "/../../owner", "changes": {}},
        {"op": "update_node_config", "node_id": "../parse", "changes": {}},
        {"op": "propose_trigger_binding", "configuration": {}},
    ],
)
def test_patch_allowlist_rejects_identity_paths_and_unsupported_ops(
    operation: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        PatchRequest.model_validate({"operations": [operation]})


def test_patch_batch_is_bounded() -> None:
    for operations in [[], [{"op": "set_metadata", "name": "x"}] * 101]:
        with pytest.raises(ValidationError):
            PatchRequest.model_validate({"operations": operations})


def test_merge_route_binding_can_be_removed_and_restored_in_the_draft(identity: UUID) -> None:
    document = admit_draft(
        json.loads(FIXTURE.with_name("multi-merge.valid.json").read_text()), identity
    )
    removed = patch(
        document, {"op": "remove_binding", "node_id": "merge", "input_name": "default_value"}
    )
    assert "default_value" not in removed["nodes"][5]["inputs"]
    assert "INVALID_NODE_INPUTS" in {issue.code for issue in validate_workflow(removed).issues}
    restored = patch(
        removed,
        {
            "op": "set_binding",
            "node_id": "merge",
            "input_name": "default_value",
            "binding": document["nodes"][5]["inputs"]["default_value"],
        },
    )
    assert restored == document


def test_patch_is_atomic_and_uses_shallow_config_changes(document: dict[str, Any]) -> None:
    original = copy.deepcopy(document)
    request = PatchRequest.model_validate(
        {
            "operations": [
                {
                    "op": "update_node_config",
                    "node_id": "aggregate",
                    "changes": {"group_by": ["product"]},
                },
                {"op": "remove_node", "node_id": "missing"},
            ]
        }
    )
    with pytest.raises(WorkflowDocumentError):
        apply_operations(document, request.operations)
    assert document == original
    edited = patch(
        document,
        {"op": "update_node_config", "node_id": "aggregate", "changes": {"group_by": ["product"]}},
    )
    assert edited["nodes"][1]["config"]["group_by"] == ["product"]
    assert edited["nodes"][1]["config"]["metrics"] == document["nodes"][1]["config"]["metrics"]


def test_config_semantic_errors_remain_saveable(document: dict[str, Any]) -> None:
    edited = patch(
        document,
        {"op": "update_node_config", "node_id": "parse", "changes": {"max_rows": "ask user"}},
    )
    assert not validate_workflow(edited).valid
    assert document["nodes"][0]["config"]["max_rows"] == 10_000


def test_add_remove_connect_disconnect_and_data_bindings(document: dict[str, Any]) -> None:
    edited = patch(
        document,
        {
            "op": "disconnect_control",
            "from_node_id": "pdf",
            "port": "success",
            "to_node_id": "download",
        },
        {
            "op": "connect_control",
            "from_node_id": "pdf",
            "port": "success",
            "to_node_id": "download",
        },
        {
            "op": "set_binding",
            "node_id": "parse",
            "input_name": "artifact_id",
            "binding": {"source": "literal", "value": str(uuid4())},
        },
    )
    assert validate_workflow(edited).valid
    extra = copy.deepcopy(document["nodes"][-1])
    extra["id"] = "extra"
    edited = patch(
        edited,
        {"op": "add_node", "node": extra},
        {
            "op": "connect_control",
            "from_node_id": "download",
            "port": "success",
            "to_node_id": "extra",
        },
        {"op": "remove_node", "node_id": "download"},
    )
    assert [node["id"] for node in edited["nodes"]] == ["parse", "aggregate", "pdf", "extra"]
    assert all("download" not in (edge["from"], edge["to"]) for edge in edited["edges"])
    assert not validate_workflow(edited).valid  # References are never silently repaired.


def test_metadata_schema_policy_layout_and_entry_operations(document: dict[str, Any]) -> None:
    edited = patch(
        document,
        {"op": "set_metadata", "name": "Renamed", "description": "Changed"},
        {"op": "set_input_schema", "schema": document["input_schema"]},
        {"op": "set_outputs", "outputs": document["outputs"]},
        {"op": "set_policy", "policy": {**document["policy"], "max_attempts": 1}},
        {"op": "set_layout", "ui": {"positions": {}}},
        {"op": "set_entry_node", "node_id": "parse"},
    )
    assert edited["name"] == "Renamed" and edited["description"] == "Changed"
    assert edited["policy"]["max_attempts"] == 1
    assert edited["ui"] == {"positions": {}}
    assert validate_workflow(edited).valid


@pytest.mark.parametrize(
    "field",
    ["api_key", "Access-Token", "accessToken", "apiKey", "token", "credentials", "workspace_id"],
)
def test_nested_credential_and_authority_fields_are_rejected(
    document: dict[str, Any], identity: UUID, field: str
) -> None:
    document["ui"] = {"notes": [{field: "must-never-appear"}]}
    with pytest.raises(WorkflowDocumentError, match="outside graphs") as error:
        admit_draft(document, identity)
    assert error.value.code == "CREDENTIALS_NOT_ALLOWED"
    assert "must-never-appear" not in str(error.value)


@pytest.mark.parametrize("value", ["https://example.com/?X-Amz-Signature=secret", "Bearer secret"])
def test_signed_urls_and_bearer_tokens_are_rejected(
    document: dict[str, Any], identity: UUID, value: str
) -> None:
    document["description"] = value
    with pytest.raises(WorkflowDocumentError) as error:
        admit_draft(document, identity)
    assert error.value.code == "CREDENTIALS_NOT_ALLOWED"


@pytest.mark.parametrize("kind", ["size", "depth", "nan", "type"])
def test_finite_size_depth_and_type_limits(
    document: dict[str, Any], identity: UUID, kind: str
) -> None:
    if kind == "size":
        document["ui"] = {"note": "x" * 1_048_576}
    elif kind == "depth":
        nested: Any = 1
        for _ in range(33):
            nested = [nested]
        document["ui"] = {"note": nested}
    elif kind == "nan":
        document["ui"] = {"x": float("nan")}
    else:
        document["ui"] = {"x": object()}
    with pytest.raises(WorkflowDocumentError) as error:
        admit_draft(document, identity)
    assert error.value.code == "DOCUMENT_LIMIT_EXCEEDED"


def test_contract_only_nodes_cannot_publish(document: dict[str, Any]) -> None:
    issues = publication_issues(document)
    assert len(issues.issues) == 4
    assert {issue.code for issue in issues.issues} == {"NODE_IMPLEMENTATION_UNAVAILABLE"}
    with pytest.raises(WorkflowDocumentError) as error:
        publication_snapshot(document, 1)
    assert error.value.code == "WORKFLOW_NOT_PUBLISHABLE"


def test_template_assets_must_be_pinned(
    document: dict[str, Any], installed: dict[tuple[str, str], InstalledImplementation]
) -> None:
    installed["report.render_pdf", "1.0.0"] = InstalledImplementation("1" * 64)
    assert {issue.code for issue in publication_issues(document, installed).issues} == {
        "NODE_ASSET_UNAVAILABLE"
    }


def test_bad_registry_digests_fail_closed(
    document: dict[str, Any], installed: dict[tuple[str, str], InstalledImplementation]
) -> None:
    installed["file.read_csv", "1.0.0"] = InstalledImplementation("fake-digest")
    installed["report.render_pdf", "1.0.0"] = InstalledImplementation(
        "1" * 64, {"template:sales_digest_v1": "bad"}
    )
    assert {issue.code for issue in publication_issues(document, installed).issues} == {
        "NODE_IMPLEMENTATION_UNAVAILABLE",
        "NODE_ASSET_UNAVAILABLE",
    }


def test_publication_pins_code_manifest_and_assets_and_detaches_snapshot(
    document: dict[str, Any], installed: dict[tuple[str, str], InstalledImplementation]
) -> None:
    snapshot = publication_snapshot(document, 3, installed)
    assert snapshot.definition["revision"] == 3
    assert len(snapshot.pinned_dependencies) == 4
    assert all(len(pin["implementation_digest"]) == 64 for pin in snapshot.pinned_dependencies)
    assert all(len(pin["manifest_digest"]) == 64 for pin in snapshot.pinned_dependencies)
    assert document["revision"] == 0
    snapshot.definition["nodes"][0]["config"]["max_rows"] = 1
    assert document["nodes"][0]["config"]["max_rows"] == 10_000


def test_execution_hash_ignores_display_identity_and_revision_but_binds_policy_code_and_assets(
    document: dict[str, Any], installed: dict[tuple[str, str], InstalledImplementation]
) -> None:
    baseline = publication_snapshot(document, 1, installed)
    changed = copy.deepcopy(document)
    changed.update(workflow_id="wf_new", name="New", description="New", ui={"x": 10})
    changed["nodes"][0]["label"] = "Moved"
    assert publication_snapshot(changed, 99, installed).execution_hash == baseline.execution_hash
    changed["policy"]["max_attempts"] = 2
    assert publication_snapshot(changed, 2, installed).execution_hash != baseline.execution_hash
    installed["file.read_csv", "1.0.0"] = InstalledImplementation("3" * 64)
    assert publication_snapshot(document, 2, installed).execution_hash != baseline.execution_hash
    installed["file.read_csv", "1.0.0"] = InstalledImplementation("1" * 64)
    installed["report.render_pdf", "1.0.0"] = InstalledImplementation(
        "1" * 64, {"template:sales_digest_v1": "4" * 64}
    )
    assert publication_snapshot(document, 2, installed).execution_hash != baseline.execution_hash


def test_export_omits_private_samples_ids_layout_and_connection_values(
    document: dict[str, Any], identity: UUID
) -> None:
    private = "PRIVATE-ARTIFACT-SAMPLE"
    document["nodes"][0]["inputs"]["artifact_id"] = {"source": "literal", "value": private}
    document["connection_bindings"] = {"mail": "PRIVATE-ACCOUNT-ID"}
    document["input_schema"]["properties"]["sales_file"].update(
        enum=["PRIVATE-INPUT-ENUM"], const="PRIVATE-INPUT-CONST", description="PRIVATE-DESCRIPTION"
    )
    document["ui"] = {"arbitrary_data": "PRIVATE-UI-SAMPLE"}
    package = export_package(document)
    encoded = json.dumps(package)
    for value in [
        private,
        "PRIVATE-ACCOUNT-ID",
        "PRIVATE-INPUT-ENUM",
        "PRIVATE-INPUT-CONST",
        "PRIVATE-DESCRIPTION",
        "PRIVATE-UI-SAMPLE",
        identity.hex,
    ]:
        assert value not in encoded
    assert package["definition"]["workflow_id"] == "wf_import"
    assert package["definition"]["revision"] == 0
    assert package["compatibility"]["required_connection_aliases"] == ["mail"]
    assert package["compatibility"]["unresolved_literal_bindings"] == ["node:parse:artifact_id"]
    assert package["compatibility"]["activation_allowed"] is False
    expected = copy.deepcopy(package)
    digest = expected.pop("document_hash")
    assert digest == canonical_hash(expected)
    assert package == export_package(document)
    assert document["nodes"][0]["inputs"]["artifact_id"]["value"] == private


def test_export_keeps_schema_property_names_that_match_annotation_keywords(
    document: dict[str, Any],
) -> None:
    document["input_schema"]["properties"]["description"] = {"type": "string"}
    package = export_package(document)
    assert "description" in package["definition"]["input_schema"]["properties"]


def test_export_drops_invalid_nested_config_values_instead_of_copying_private_data(
    document: dict[str, Any],
) -> None:
    document["nodes"][0]["config"]["required_columns"] = {"sample_rows": ["private-data"]}
    package = export_package(document)
    assert "private-data" not in json.dumps(package)


@pytest.mark.parametrize("value", ["before\x00after", "before\ud800after", "before\udfffafter"])
@pytest.mark.parametrize("location", ["name", "key", "nested"])
def test_postgres_incompatible_text_is_rejected_before_storage(
    document: dict[str, Any], identity: UUID, value: str, location: str
) -> None:
    if location == "name":
        document["name"] = value
    elif location == "key":
        document["ui"] = {value: "display-only"}
    else:
        document["ui"] = {"nested": [{"label": value}]}
    with pytest.raises(WorkflowDocumentError) as error:
        admit_draft(document, identity)
    assert error.value.code == "UNSUPPORTED_TEXT"
    assert error.value.status == 422


@pytest.mark.parametrize("location", ["name", "description", "definition"])
def test_create_request_rejects_invalid_text_before_command_hash(location: str) -> None:
    payload: dict[str, Any] = {"name": "Safe"}
    if location == "definition":
        payload[location] = {"ui": {"sample": "\ud800"}}
    else:
        payload[location] = "before\x00after"
    with pytest.raises(ValidationError):
        CreateWorkflowRequest.model_validate(payload)


def test_real_non_bmp_unicode_remains_supported(document: dict[str, Any], identity: UUID) -> None:
    document["name"] = "Report 📊"
    admitted = admit_draft(document, identity)
    assert admitted["name"] == "Report 📊"


def test_storage_bound_accounts_for_jsonb_spaces(document: dict[str, Any], identity: UUID) -> None:
    document["ui"] = {"labels": ["x"] * 225_000}
    assert len(json.dumps(document, separators=(",", ":")).encode()) < 1_048_576
    assert len(json.dumps(document).encode()) > 1_048_576
    with pytest.raises(WorkflowDocumentError) as error:
        admit_draft(document, identity)
    assert error.value.code == "DOCUMENT_LIMIT_EXCEEDED" and error.value.status == 413


def test_storage_bound_accounts_for_postgres_expanded_floats(
    document: dict[str, Any], identity: UUID
) -> None:
    document["ui"] = {"positions": [1e308] * 3500}
    assert len(json.dumps(document).encode()) < 100_000
    with pytest.raises(WorkflowDocumentError) as error:
        admit_draft(document, identity)
    assert error.value.code == "DOCUMENT_LIMIT_EXCEEDED"


def test_storage_bound_is_rechecked_after_server_identity_normalization(
    document: dict[str, Any], identity: UUID
) -> None:
    document["workflow_id"] = "wf_x"
    document["ui"] = {"note": ""}
    size = len(json.dumps(document, ensure_ascii=False).encode())
    document["ui"]["note"] = "x" * (1_048_576 - size - 10)
    assert len(json.dumps(document, ensure_ascii=False).encode()) < 1_048_576
    with pytest.raises(WorkflowDocumentError) as error:
        admit_draft(document, identity)
    assert error.value.code == "DOCUMENT_LIMIT_EXCEEDED"


def test_publication_rechecks_storage_bound_after_assigning_revision(
    document: dict[str, Any],
    identity: UUID,
    installed: dict[tuple[str, str], InstalledImplementation],
) -> None:
    document["ui"] = {"note": ""}
    size = len(json.dumps(document, ensure_ascii=False).encode())
    document["ui"]["note"] = "x" * (1_048_576 - size - 2)
    document = admit_draft(document, identity)
    with pytest.raises(WorkflowDocumentError) as error:
        publication_snapshot(document, 9999, installed)
    assert error.value.code == "DOCUMENT_LIMIT_EXCEEDED"


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}},
        {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": {
                "type": "string",
                "default": "PRIVATE-SAMPLE",
                "description": "PRIVATE-NOTE",
            },
        },
        {
            "type": "object",
            "properties": {
                "nested": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "string",
                        "x-private": "PRIVATE-NESTED-SAMPLE",
                    },
                }
            },
            "additionalProperties": False,
        },
        {"type": "object", "properties": {"boolean_schema": False}, "additionalProperties": False},
    ],
)
def test_export_rejects_unsupported_schema_shapes_without_leaking_data(
    document: dict[str, Any], schema: dict[str, Any]
) -> None:
    document["input_schema"] = schema
    with pytest.raises(WorkflowDocumentError) as error:
        export_package(document)
    assert error.value.code == "EXPORT_SCHEMA_INVALID"
    assert "PRIVATE" not in str(error.value)
