"""Untrusted portable packages create fresh, sanitized drafts without authority."""

import copy
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.workflows.documents import (
    WorkflowDocumentError,
    admit_draft,
    canonical_hash,
    export_package,
)
from conceptflowai.workflows.portability import (
    MAX_IMPORT_BYTES,
    ImportPreviewRequest,
    ImportWorkflowRequest,
    prepare_import,
    report_editor_ready,
)
from conceptflowai.workflows.validation import validate_workflow

FIXTURES = Path(__file__).parents[2] / "packages/workflow-schema/fixtures"


@pytest.fixture
def document() -> dict[str, Any]:
    return admit_draft(json.loads((FIXTURES / "sales-report.valid.json").read_text()), uuid4())


@pytest.fixture
def package(document: dict[str, Any]) -> dict[str, Any]:
    return export_package(document)


def encoded(package: dict[str, Any]) -> str:
    result = copy.deepcopy(package)
    result.pop("document_hash", None)
    result["document_hash"] = canonical_hash(result)
    return json.dumps(result, ensure_ascii=False)


def set_path(value: dict[str, Any], path: tuple[str | int, ...], replacement: Any) -> None:
    current: Any = value
    for key in path[:-1]:
        current = current[key]
    current[path[-1]] = replacement


@pytest.mark.parametrize("source", ["csv", "xlsx"])
@pytest.mark.parametrize("version", ["1.0.0", "1.1.0"])
def test_valid_portable_reports_preserve_settings_versions_order_and_fresh_preview_identity(
    document: dict[str, Any], source: str, version: str
) -> None:
    document["nodes"][1]["type_version"] = version
    if version == "1.1.0":
        document["nodes"][1]["config"].update(
            group_by=[],
            metrics=[{"column": "revenue", "operation": "count_nonempty", "output": "count"}],
        )
    if source == "xlsx":
        document["nodes"][0]["type"] = "file.read_xlsx"
        document["nodes"][0]["config"].update(sheet_name="Sales data", header_row=3)
    portable = export_package(document)
    raw = json.dumps(portable)
    prepared = prepare_import(raw)
    assert prepared.package_hash == portable["document_hash"]
    assert prepared.name == document["name"] and prepared.description == document["description"]
    assert prepared.definition["nodes"] == document["nodes"]
    assert prepared.definition["edges"] == document["edges"]
    assert prepared.definition["policy"] == document["policy"]
    assert prepared.definition["outputs"] == document["outputs"]
    assert prepared.definition["workflow_id"] != document["workflow_id"]
    assert prepared.definition["workflow_id"] != "wf_import"
    UUID(prepared.definition["workflow_id"][3:])
    assert prepared.definition["revision"] == 0 and "ui" not in prepared.definition
    assert prepared.required_inputs == ["sales_file"]
    assert report_editor_ready(prepared.definition) and validate_workflow(prepared.definition).valid
    assert asdict(prepared) == asdict(prepare_import(raw))
    prepared.definition["nodes"].clear()
    assert prepare_import(raw).definition["nodes"] == document["nodes"]


def test_checksum_is_original_package_checksum_not_raw_text_or_sanitized_definition_hash(
    package: dict[str, Any],
) -> None:
    compact = json.dumps(package, separators=(",", ":"))
    expanded = json.dumps(package, indent=4)
    first, second = prepare_import(compact), prepare_import(expanded)
    assert first.package_hash == second.package_hash == package["document_hash"]
    assert first.package_hash != canonical_hash(first.definition)


@pytest.mark.parametrize("raw", ["", "not json", "[]", "null", "true", "{", 1, None])
def test_malformed_or_non_object_packages_are_rejected_without_values(raw: Any) -> None:
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(raw)
    assert error.value.code == "IMPORT_PACKAGE_INVALID" and error.value.status == 422
    assert "not json" not in str(error.value)


@pytest.mark.parametrize("location", ["root", "nested"])
def test_duplicate_json_keys_reject_before_checksum(
    package: dict[str, Any], location: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if location == "root":
        raw = json.dumps(package).replace(
            '"export_schema_version": "1.0"',
            '"export_schema_version": "1.0", "export_schema_version": "1.0"',
        )
    else:
        raw = json.dumps(package).replace(
            '"activation_allowed": false',
            '"activation_allowed": false, "activation_allowed": false',
        )
    monkeypatch.setattr(
        "conceptflowai.workflows.portability.canonical_hash",
        lambda _: pytest.fail("hash dispatched"),
    )
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(raw)
    assert error.value.code == "IMPORT_PACKAGE_INVALID"


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e9999"])
def test_nonfinite_values_reject_before_checksum(
    number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "conceptflowai.workflows.portability.canonical_hash",
        lambda _: pytest.fail("hash dispatched"),
    )
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import('{"private_value":' + number + "}")
    assert error.value.code == "IMPORT_PACKAGE_INVALID"


@pytest.mark.parametrize("value", ["\x00", "\ud800", "\udfff"])
@pytest.mark.parametrize("escaped", [False, True])
def test_invalid_unicode_or_nul_never_reaches_checksum(
    value: str, escaped: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = json.dumps({"private_value": value}) if escaped else '{"private_value":"' + value + '"}'
    monkeypatch.setattr(
        "conceptflowai.workflows.portability.canonical_hash",
        lambda _: pytest.fail("hash dispatched"),
    )
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(raw)
    assert error.value.code == "IMPORT_PACKAGE_INVALID"


@pytest.mark.parametrize("raw", [" " * (MAX_IMPORT_BYTES + 1), "é" * (MAX_IMPORT_BYTES // 2 + 1)])
def test_raw_limit_counts_utf8_bytes_before_parsing_or_hashing(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = ImportPreviewRequest(package_json=raw)
    monkeypatch.setattr(
        "conceptflowai.workflows.portability.canonical_hash",
        lambda _: pytest.fail("hash dispatched"),
    )
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(request.package_json)
    assert error.value.code == "IMPORT_PACKAGE_TOO_LARGE" and error.value.status == 413


def test_depth_rejects_before_checksum(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = '{"value":' + "[" * 40 + "0" + "]" * 40 + "}"
    monkeypatch.setattr(
        "conceptflowai.workflows.portability.canonical_hash",
        lambda _: pytest.fail("hash dispatched"),
    )
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(raw)
    assert error.value.code == "IMPORT_PACKAGE_INVALID"


@pytest.mark.parametrize("digest", ["0" * 64, "BAD", "A" * 64, "1" * 65, 123, None])
def test_invalid_or_mismatched_checksum_fails_closed(package: dict[str, Any], digest: Any) -> None:
    package["document_hash"] = digest
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(json.dumps(package))
    assert error.value.code == "IMPORT_HASH_INVALID"


@pytest.mark.parametrize(
    "path,value",
    [
        (("export_schema_version",), "2.0"),
        (("compatibility", "activation_allowed"), True),
        (("compatibility", "activation_allowed"), 0),
        (("compatibility", "activation_allowed"), "false"),
        (("compatibility", "profile"), "arbitrary_runtime"),
        (("compatibility", "required_connection_aliases"), [123]),
        (("compatibility", "node_dependencies", 0, "contract_digest"), "not-a-digest"),
        (("compatibility", "runtime_credentials"), "private"),
        (("runtime_history",), []),
    ],
)
def test_exact_package_and_compatibility_shape_is_enforced(
    package: dict[str, Any], path: tuple[str | int, ...], value: Any
) -> None:
    set_path(package, path, value)
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(encoded(package))
    assert error.value.code == "IMPORT_PACKAGE_INVALID"


@pytest.mark.parametrize(
    "key", ["export_schema_version", "definition", "compatibility", "document_hash"]
)
def test_missing_package_fields_are_rejected(package: dict[str, Any], key: str) -> None:
    package.pop(key)
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(json.dumps(package))
    assert error.value.code == "IMPORT_PACKAGE_INVALID"


def test_independent_sanitization_removes_private_data_even_with_attacker_recomputed_checksum(
    package: dict[str, Any],
) -> None:
    imported = package["definition"]
    imported["nodes"][0]["inputs"]["artifact_id"] = {
        "source": "literal",
        "value": "PRIVATE-ARTIFACT",
    }
    imported["outputs"]["private_result"] = {"source": "literal", "value": "PRIVATE-OUTPUT"}
    imported["connection_bindings"] = {"mail": "PRIVATE-CONNECTION"}
    imported["ui"] = {"arbitrary_note": "PRIVATE-DISPLAY"}
    imported["input_schema"]["properties"]["sales_file"].update(
        const="PRIVATE-CONST", enum=["PRIVATE-ENUM"], description="PRIVATE-SCHEMA-DESCRIPTION"
    )
    package["compatibility"]["required_connection_aliases"] = ["UNTRUSTED-HINT"]
    package["compatibility"]["unresolved_literal_bindings"] = ["UNTRUSTED-LITERAL"]
    package["compatibility"]["unresolved_default_bindings"] = ["UNTRUSTED-DEFAULT"]
    package["compatibility"]["node_dependencies"] = []
    prepared = prepare_import(encoded(package))
    result = json.dumps(asdict(prepared))
    for private in (
        "PRIVATE-ARTIFACT",
        "PRIVATE-OUTPUT",
        "PRIVATE-CONNECTION",
        "PRIVATE-DISPLAY",
        "PRIVATE-CONST",
        "PRIVATE-ENUM",
        "PRIVATE-SCHEMA-DESCRIPTION",
        "UNTRUSTED-HINT",
        "UNTRUSTED-LITERAL",
        "UNTRUSTED-DEFAULT",
    ):
        assert private not in result
    assert prepared.definition["connection_bindings"] == {}
    assert len(prepared.required_inputs) == 3 and "sales_file" in prepared.required_inputs
    assert any("replacement" in warning for warning in prepared.warnings)
    assert any("Connection" in warning for warning in prepared.warnings)
    assert any("default" in warning for warning in prepared.warnings)
    assert not report_editor_ready(prepared.definition)


def test_exported_redaction_hints_and_required_names_survive_without_private_values(
    document: dict[str, Any],
) -> None:
    document["nodes"][0]["inputs"]["artifact_id"] = {"source": "literal", "value": "PRIVATE-INPUT"}
    document["connection_bindings"] = {"mail": "PRIVATE-ACCOUNT"}
    portable = export_package(document)
    prepared = prepare_import(json.dumps(portable))
    assert portable["compatibility"]["unresolved_literal_bindings"]
    assert prepared.required_inputs == prepared.definition["input_schema"]["required"]
    assert any(name.startswith("unresolved_") for name in prepared.required_inputs)
    assert any("required inputs" in warning for warning in prepared.warnings)
    assert any("Connection" in warning for warning in prepared.warnings)
    assert "PRIVATE-" not in json.dumps(asdict(prepared))


@pytest.mark.parametrize("kind", ["credential", "signed_url", "bearer"])
def test_credential_fields_and_signed_urls_are_rejected_not_imported(
    package: dict[str, Any], kind: str
) -> None:
    if kind == "credential":
        package["definition"]["nodes"][0]["config"]["api_key"] = "PRIVATE-KEY"
    else:
        package["definition"]["description"] = (
            "https://example.test/?X-Amz-Signature=PRIVATE-SIGNATURE"
            if kind == "signed_url"
            else "Bearer PRIVATE-TOKEN"
        )
    with pytest.raises(WorkflowDocumentError) as error:
        prepare_import(encoded(package))
    assert error.value.code == "CREDENTIALS_NOT_ALLOWED" and "PRIVATE-" not in str(error.value)


def test_unknown_versions_keep_their_identity_and_remain_incomplete(
    package: dict[str, Any],
) -> None:
    package["definition"]["nodes"][1]["type_version"] = "9.9.9"
    prepared = prepare_import(encoded(package))
    assert prepared.definition["nodes"][1]["type_version"] == "9.9.9"
    assert prepared.definition["nodes"][1]["config"] == {}
    assert not validate_workflow(prepared.definition).valid
    assert any("settings" in warning for warning in prepared.warnings)


def test_unsupported_graph_claim_cannot_enable_report_editor_or_remove_branches() -> None:
    document = admit_draft(json.loads((FIXTURES / "branch-report.valid.json").read_text()), uuid4())
    portable = export_package(document)
    portable["compatibility"]["profile"] = "linear_report_contract_v1"
    portable["compatibility"]["node_dependencies"] = []
    prepared = prepare_import(encoded(portable))
    assert [node["id"] for node in prepared.definition["nodes"]] == [
        node["id"] for node in document["nodes"]
    ]
    assert any(node["type"] == "logic.if" for node in prepared.definition["nodes"])
    assert not report_editor_ready(prepared.definition)


@pytest.mark.parametrize(
    "field,value",
    [
        ("package_json", 1),
        ("reviewed_hash", "A" * 64),
        ("name", ""),
        ("name", "x" * 201),
        ("name", "bad\x00name"),
        ("name", "bad\ud800name"),
        ("workspace_id", "foreign"),
    ],
)
def test_import_request_is_strict_and_cannot_change_authority(field: str, value: Any) -> None:
    request = {
        "package_json": "{}",
        "reviewed_hash": "1" * 64,
        "name": "Imported report",
        field: value,
    }
    with pytest.raises(ValidationError):
        ImportWorkflowRequest.model_validate(request)


def test_private_request_and_prepared_definition_are_hidden_from_repr(
    package: dict[str, Any],
) -> None:
    request = ImportWorkflowRequest(
        package_json="PRIVATE-FILE-TEXT", reviewed_hash="1" * 64, name="PRIVATE-NAME"
    )
    assert "PRIVATE-" not in repr(request)
    package["definition"]["name"] = "PRIVATE-NAME"
    package["definition"]["description"] = "PRIVATE-DESCRIPTION"
    assert "PRIVATE-" not in repr(prepare_import(encoded(package)))


def test_report_editor_follows_edges_instead_of_array_creation_order(
    document: dict[str, Any],
) -> None:
    document["nodes"] = list(reversed(document["nodes"]))
    document["edges"] = list(reversed(document["edges"]))
    assert report_editor_ready(document)


def test_report_editor_recognizes_new_file_input_only_with_its_own_binding(
    document: dict[str, Any],
) -> None:
    schema = document["input_schema"]
    schema["properties"]["source_file"] = schema["properties"].pop("sales_file")
    schema["required"] = ["source_file"]
    assert not report_editor_ready(document)
    document["nodes"][0]["inputs"]["artifact_id"]["pointer"] = "/source_file"
    assert report_editor_ready(document)


def test_report_editor_accepts_chained_aggregates(document: dict[str, Any]) -> None:
    second = copy.deepcopy(document["nodes"][1])
    second["id"] = "second_aggregate"
    second["inputs"]["table_artifact"]["node_id"] = "aggregate"
    document["nodes"].insert(2, second)
    document["nodes"][3]["inputs"]["metrics"]["node_id"] = "second_aggregate"
    document["edges"][1]["to"] = "second_aggregate"
    document["edges"].insert(2, {"from": "second_aggregate", "port": "success", "to": "pdf"})
    assert report_editor_ready(document)


@pytest.mark.parametrize(
    "constraints,expected,contract_valid",
    [
        ({"minLength": 1000, "maxLength": 2000}, False, False),
        ({"maxLength": 35}, False, True),
        ({"minLength": 36, "maxLength": 36}, True, True),
        ({"const": "00000000-0000-4000-8000-000000000001"}, False, True),
        ({"enum": ["00000000-0000-4000-8000-000000000001"]}, False, True),
    ],
)
def test_report_editor_requires_schema_to_accept_fresh_uploaded_artifact_ids(
    document: dict[str, Any], constraints: dict[str, Any], expected: bool, contract_valid: bool
) -> None:
    document["input_schema"]["properties"]["sales_file"].update(constraints)
    assert validate_workflow(document).valid is contract_valid
    assert report_editor_ready(document) is expected


@pytest.mark.parametrize("nested", [False, True])
def test_report_editor_rejects_schema_references_before_instance_validation(
    document: dict[str, Any], nested: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = document["input_schema"]
    if nested:
        schema = schema["properties"]["sales_file"]
    schema["$ref"] = "https://untrusted.invalid/schema.json"
    monkeypatch.setattr(
        "conceptflowai.workflows.portability.Draft202012Validator.is_valid",
        lambda *_: pytest.fail("Unsupported input schemas must not resolve references."),
    )
    assert not report_editor_ready(document)


@pytest.mark.parametrize(
    "path,value",
    [
        (("input_schema", "properties", "extra"), {"type": "string"}),
        (("input_schema", "required"), []),
        (("input_schema", "properties", "sales_file"), {"type": "integer"}),
        (("input_schema", "properties", "sales_file"), True),
        (("input_schema", "properties"), []),
        (("nodes", 0, "inputs", "artifact_id"), {"source": "input", "pointer": "/unresolved_file"}),
        (("nodes", 0, "inputs", "artifact_id"), {"source": "literal", "value": "private-id"}),
        (("nodes", 1, "inputs", "table_artifact", "node_id"), "download"),
        (("nodes", 2, "inputs", "metrics", "pointer"), "/table_artifact"),
        (("nodes", 3, "inputs", "artifact_id", "node_id"), "aggregate"),
        (("nodes", 1, "type"), "file.read_csv"),
        (("edges", 0, "port"), "failure"),
        (("edges", 0, "to"), "missing"),
        (("entry_node_id",), "download"),
        (
            ("outputs", "other"),
            {"source": "node", "node_id": "download", "pointer": "/artifact_id"},
        ),
        (("outputs", "report", "node_id"), "pdf"),
        (("connection_bindings", "mail"), "account"),
    ],
)
def test_report_editor_rejects_incompatible_input_graph_binding_and_output_shapes(
    document: dict[str, Any], path: tuple[str | int, ...], value: Any
) -> None:
    set_path(document, path, value)
    assert not report_editor_ready(document)


def test_report_shape_never_replaces_installed_version_validation(document: dict[str, Any]) -> None:
    document["nodes"][1]["type_version"] = "9.9.9"
    assert report_editor_ready(document)
    assert not validate_workflow(document).valid
