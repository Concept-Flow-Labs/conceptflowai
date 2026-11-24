"""Immutable installation examples remain distinct from current execution authority."""

import copy
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.workflows import templates
from conceptflowai.workflows.documents import (
    InstalledImplementation,
    WorkflowDocumentError,
    canonical_hash,
)
from conceptflowai.workflows.portability import MAX_IMPORT_BYTES
from conceptflowai.workflows.templates import InstantiateTemplateRequest, TemplateCatalog
from conceptflowai.workflows.validation import node_manifests, validate_workflow

CSV_LEGACY = UUID("e89ebdf8-e061-5e8b-821e-12e24553c988")
CSV_CURRENT = UUID("d15938c1-06c3-527b-8bb4-733ba0ab9950")
XLSX = UUID("5f58d61d-7a6e-5af3-93d1-8a84941b98b9")
TOTALS = UUID("4e9e88f0-62d2-5d39-9260-fc675b31d31c")


@pytest.fixture
def implementations() -> dict[tuple[str, str], InstalledImplementation]:
    return {
        key: InstalledImplementation(
            "1" * 64,
            {"template:sales_digest_v1": "2" * 64} if key[0] == "report.render_pdf" else {},
        )
        for key in node_manifests()
    }


@pytest.fixture
def catalog(
    template_catalog_assets: None,
    implementations: dict[tuple[str, str], InstalledImplementation],
) -> TemplateCatalog:
    return TemplateCatalog(implementations)


@pytest.mark.usefixtures("listed_catalog")
def test_catalog_keeps_four_stable_versions_and_current_per_template(
    catalog: TemplateCatalog,
) -> None:
    versions = catalog.list_versions()
    assert [item.template_version_id for item in versions] == [
        CSV_LEGACY,
        CSV_CURRENT,
        XLSX,
        TOTALS,
    ]
    assert [(item.template_id, item.version, item.is_latest) for item in versions] == [
        ("csv-regional-revenue", "1.0.0", False),
        ("csv-regional-revenue", "1.1.0", True),
        ("xlsx-regional-revenue", "1.0.0", True),
        ("csv-sales-totals", "1.0.0", True),
    ]
    assert {item.publisher for item in versions} == {"ConceptFlow"}
    assert {item.visibility for item in versions} == {"installation"}
    assert {item.compatibility for item in versions} == {"ready"}
    assert all(item.ready_for_report_editor and not item.issues for item in versions)
    assert all(item.required_inputs == ["sales_file"] for item in versions)
    assert all(not item.required_services for item in versions)
    assert all("package_asset" not in item.model_dump() for item in versions)
    assert all("definition" not in item.model_dump() for item in versions)


@pytest.mark.parametrize("version_id", [CSV_LEGACY, CSV_CURRENT, XLSX, TOTALS])
@pytest.mark.usefixtures("listed_catalog")
def test_list_and_detail_are_identical_typed_safe_metadata(
    catalog: TemplateCatalog, version_id: UUID
) -> None:
    listed = next(
        item for item in catalog.list_versions() if item.template_version_id == version_id
    )
    assert catalog.version(version_id) == listed
    requirement = listed.data_requirements[0]
    assert requirement.input_name == "sales_file"
    assert requirement.required_columns == ["region", "product", "revenue"]
    assert requirement.max_rows == 10_000
    assert requirement.format == ("xlsx" if version_id == XLSX else "csv")
    assert (requirement.sheet_name, requirement.header_row) == (
        ("Sales data", 1) if version_id == XLSX else (None, None)
    )
    assert all(len(item.contract_digest) == 64 for item in listed.node_dependencies)
    assert {item.type for item in listed.node_dependencies} == {
        "file.read_xlsx" if version_id == XLSX else "file.read_csv",
        "table.aggregate",
        "report.render_pdf",
        "artifact.output",
    }
    assert "fresh" in " ".join(listed.warnings).lower()


@pytest.mark.parametrize("version_id", [CSV_LEGACY, CSV_CURRENT, XLSX, TOTALS])
def test_prepared_versions_retain_exact_recipe_settings_and_safe_placeholder(
    catalog: TemplateCatalog, version_id: UUID
) -> None:
    metadata = catalog.version(version_id)
    prepared = catalog.prepare(version_id, metadata.document_hash)
    definition = prepared.definition
    assert validate_workflow(definition).valid
    assert prepared.package_hash == metadata.document_hash
    assert definition["revision"] == 0 and definition["workflow_id"] != "wf_import"
    assert "ui" not in definition and not definition["connection_bindings"]
    assert [node["id"] for node in definition["nodes"]] == ["parse", "aggregate", "pdf", "download"]
    assert definition["nodes"][0]["inputs"] == {
        "artifact_id": {"source": "input", "pointer": "/sales_file"}
    }
    aggregate = definition["nodes"][1]
    assert aggregate["type_version"] == ("1.0.0" if version_id == CSV_LEGACY else "1.1.0")
    assert aggregate["config"]["group_by"] == ([] if version_id == TOTALS else ["region"])
    assert aggregate["config"]["metrics"][0] == {
        "column": "revenue",
        "operation": "sum",
        "output": "revenue_total",
    }
    if version_id == TOTALS:
        assert aggregate["config"]["metrics"][1] == {
            "column": "product",
            "operation": "count_nonempty",
            "output": "product_count",
        }
    assert definition["policy"]["max_ai_tokens"] == 0
    assert definition["policy"]["max_external_actions"] == 0


@pytest.mark.usefixtures("listed_catalog")
def test_mutable_views_and_prepared_definitions_are_detached(catalog: TemplateCatalog) -> None:
    original = catalog.version(CSV_CURRENT)
    mutated = catalog.list_versions()[1]
    mutated.data_requirements[0].required_columns.clear()
    mutated.node_dependencies.clear()
    mutated.required_inputs.clear()
    mutated.warnings.clear()
    assert catalog.version(CSV_CURRENT) == original
    prepared = catalog.prepare(CSV_CURRENT, original.document_hash)
    prepared.definition["nodes"].clear()
    prepared.required_inputs.clear()
    assert len(catalog.prepare(CSV_CURRENT, original.document_hash).definition["nodes"]) == 4
    assert catalog.prepare(CSV_CURRENT, original.document_hash).required_inputs == ["sales_file"]


@pytest.mark.usefixtures("listed_catalog")
def test_empty_registry_never_advertises_readiness_but_allows_a_setup_copy() -> None:
    catalog = TemplateCatalog()
    for version in catalog.list_versions():
        assert version.compatibility == "incompatible" and not version.ready_for_report_editor
        assert {issue.code for issue in version.issues} == {"NODE_IMPLEMENTATION_UNAVAILABLE"}
        assert (
            len(
                catalog.prepare(version.template_version_id, version.document_hash).definition[
                    "nodes"
                ]
            )
            == 4
        )


@pytest.mark.parametrize("missing", [("file.read_xlsx", "1.0.0"), ("table.aggregate", "1.1.0")])
@pytest.mark.usefixtures("listed_catalog")
def test_current_compatibility_depends_on_exact_installed_versions(
    implementations: dict[tuple[str, str], InstalledImplementation], missing: tuple[str, str]
) -> None:
    implementations.pop(missing)
    versions = TemplateCatalog(implementations).list_versions()
    expected_ready = (
        {CSV_LEGACY, CSV_CURRENT, TOTALS} if missing[0] == "file.read_xlsx" else {CSV_LEGACY}
    )
    assert {item.template_version_id for item in versions if item.compatibility == "ready"} == (
        expected_ready
    )


@pytest.mark.usefixtures("listed_catalog")
def test_bad_implementation_or_missing_pdf_asset_is_not_ready(
    implementations: dict[tuple[str, str], InstalledImplementation],
) -> None:
    implementations["report.render_pdf", "1.0.0"] = InstalledImplementation("f" * 64)
    assert all(
        not item.ready_for_report_editor
        and any(issue.code == "NODE_ASSET_UNAVAILABLE" for issue in item.issues)
        for item in TemplateCatalog(implementations).list_versions()
    )
    implementations["file.read_csv", "1.0.0"] = InstalledImplementation("not a digest")
    assert any(
        issue.code == "NODE_IMPLEMENTATION_UNAVAILABLE"
        for issue in TemplateCatalog(implementations).version(CSV_CURRENT).issues
    )


def test_published_contract_changes_do_not_relabel_immutable_version_ready(
    catalog: TemplateCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifests = copy.deepcopy(node_manifests())
    manifests["table.aggregate", "1.1.0"]["label"] = "Changed same-version contract"
    monkeypatch.setattr(templates, "node_manifests", lambda: manifests)
    changed = catalog.version(CSV_CURRENT)
    assert changed.compatibility == "incompatible" and not changed.ready_for_report_editor
    assert "TEMPLATE_CONTRACT_CHANGED" in {issue.code for issue in changed.issues}
    assert catalog.version(CSV_LEGACY).compatibility == "ready"
    assert catalog.prepare(CSV_CURRENT, changed.document_hash).package_hash == changed.document_hash


@pytest.mark.usefixtures("template_catalog_assets")
def test_metadata_does_not_store_current_code_digest_as_version_authority(
    implementations: dict[tuple[str, str], InstalledImplementation],
) -> None:
    before = TemplateCatalog(implementations).version(CSV_CURRENT)
    implementations["table.aggregate", "1.1.0"] = InstalledImplementation("b" * 64)
    after = TemplateCatalog(implementations).version(CSV_CURRENT)
    assert before == after and before.compatibility == "ready"
    assert all("implementation_digest" not in item.model_dump() for item in after.node_dependencies)


@pytest.mark.parametrize("operation", ["version", "prepare"])
def test_unknown_uuid_is_not_found(catalog: TemplateCatalog, operation: str) -> None:
    with pytest.raises(WorkflowDocumentError) as error:
        if operation == "version":
            catalog.version(uuid4())
        else:
            catalog.prepare(uuid4(), "a" * 64)
    assert (error.value.code, error.value.status) == ("TEMPLATE_NOT_FOUND", 404)


def test_wrong_review_hash_does_not_change_or_upgrade_selected_version(
    catalog: TemplateCatalog,
) -> None:
    with pytest.raises(WorkflowDocumentError) as error:
        catalog.prepare(CSV_LEGACY, catalog.version(CSV_CURRENT).document_hash)
    assert (error.value.code, error.value.status) == ("TEMPLATE_REVIEW_CHANGED", 409)
    assert catalog.version(CSV_LEGACY).version == "1.0.0"


@pytest.mark.parametrize("name", ["", " ", "\t\n", "a" * 201, "\x00name", "\ud800"])
def test_request_rejects_invalid_or_blank_names(name: str) -> None:
    with pytest.raises((ValidationError, WorkflowDocumentError)):
        InstantiateTemplateRequest.model_validate(
            {"workspace_id": str(uuid4()), "reviewed_hash": "a" * 64, "name": name}
        )


def test_request_accepts_json_uuid_and_trims_name_without_exposing_it_in_repr() -> None:
    workspace = uuid4()
    request = InstantiateTemplateRequest.model_validate(
        {"workspace_id": str(workspace), "reviewed_hash": "a" * 64, "name": "  My draft  "}
    )
    assert request.workspace_id == workspace and request.name == "My draft"
    assert "My draft" not in repr(request)


@pytest.mark.parametrize("workspace", [True, False, None, 1, {}, [], "invalid", ""])
def test_request_rejects_non_uuid_json_types(workspace: Any) -> None:
    with pytest.raises(ValidationError):
        InstantiateTemplateRequest.model_validate(
            {"workspace_id": workspace, "reviewed_hash": "a" * 64, "name": "Draft"}
        )


@pytest.mark.parametrize("hash_value", ["", "A" * 64, "a" * 63, "a" * 65, None, 1])
def test_request_requires_canonical_review_hash(hash_value: Any) -> None:
    with pytest.raises(ValidationError):
        InstantiateTemplateRequest.model_validate(
            {"workspace_id": str(uuid4()), "reviewed_hash": hash_value, "name": "Draft"}
        )


def test_request_rejects_unexpected_creation_authority() -> None:
    with pytest.raises(ValidationError):
        InstantiateTemplateRequest.model_validate(
            {
                "workspace_id": str(uuid4()),
                "reviewed_hash": "a" * 64,
                "name": "Draft",
                "definition": {},
                "publish": True,
                "activation_allowed": True,
            }
        )


@pytest.mark.parametrize("asset", list(templates._ASSET_DIGESTS))
def test_packaged_catalog_bytes_match_frozen_pins(asset: str) -> None:
    raw = templates._read_asset(asset)
    assert hashlib.sha256(raw.encode()).hexdigest() == templates._ASSET_DIGESTS[asset]


@pytest.mark.parametrize("failure", ["missing", "changed", "invalid_utf8", "oversized"])
def test_missing_or_modified_asset_fails_closed_without_path_or_contents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    directory = tmp_path / "assets/templates"
    directory.mkdir(parents=True)
    if failure != "missing":
        data = {
            "changed": b"PRIVATE CONTENT",
            "invalid_utf8": b"\xff",
            "oversized": b"x" * (MAX_IMPORT_BYTES + 1),
        }[failure]
        (directory / "catalog.v1.json").write_bytes(data)
    monkeypatch.setattr(templates, "files", lambda _: tmp_path)
    with pytest.raises(WorkflowDocumentError) as error:
        TemplateCatalog().list_versions()
    assert (error.value.code, error.value.status) == ("TEMPLATE_CATALOG_UNAVAILABLE", 503)
    assert str(tmp_path) not in str(error.value) and "PRIVATE CONTENT" not in str(error.value)


def changed_index(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    original = templates._read_asset
    value = json.loads(original("catalog.v1.json"))
    change(value)
    monkeypatch.setattr(
        templates,
        "_read_asset",
        lambda name: json.dumps(value) if name == "catalog.v1.json" else original(name),
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda x: x["versions"][1].update(
            template_version_id=x["versions"][0]["template_version_id"]
        ),
        lambda x: x["versions"][1].update(version=x["versions"][0]["version"]),
        lambda x: x["versions"][0].update(is_latest=True),
        lambda x: x["versions"][1].update(is_latest=False),
        lambda x: x["versions"][0].update(version="01.0.0"),
        lambda x: x["versions"][0].update(package_asset="../../private.json"),
        lambda x: x["versions"][0].update(name="Different promised recipe"),
        lambda x: x["versions"][0].update(document_hash="a" * 64),
        lambda x: x["versions"][0]["data_requirements"][0].update(required_columns=["wrong"]),
        lambda x: x["versions"][0]["data_requirements"][0].update(max_rows=100),
        lambda x: x["versions"][0]["data_requirements"][0].update(input_name="other_file"),
        lambda x: x["versions"][0]["node_dependencies"][0].update(contract_digest="a" * 64),
    ],
)
@pytest.mark.usefixtures("listed_catalog")
def test_inconsistent_installed_catalog_records_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    change: Any,
) -> None:
    changed_index(monkeypatch, change)
    with pytest.raises(WorkflowDocumentError) as error:
        TemplateCatalog().list_versions()
    assert (error.value.code, error.value.status) == ("TEMPLATE_CATALOG_UNAVAILABLE", 503)


def test_connection_requirement_never_claims_an_account_or_report_readiness(
    catalog: TemplateCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed_index(
        monkeypatch, lambda x: x["versions"][0].update(required_services=["mail-account"])
    )
    view = catalog.version(CSV_LEGACY)
    assert view.compatibility == "connection_required" and not view.ready_for_report_editor
    assert view.required_services == ["mail-account"]
    assert not view.issues


@pytest.mark.usefixtures("template_catalog_assets")
def test_independent_sanitization_cannot_silently_rewrite_an_installed_recipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = templates._read_asset
    package = json.loads(original("csv-regional-revenue.v1.0.0.json"))
    package["definition"]["ui"] = {"positions": {"parse": {"x": 0, "y": 0}}}
    package.pop("document_hash")
    package["document_hash"] = canonical_hash(package)
    index = json.loads(original("catalog.v1.json"))
    index["versions"][0]["document_hash"] = package["document_hash"]
    altered = {
        "catalog.v1.json": json.dumps(index),
        "csv-regional-revenue.v1.0.0.json": json.dumps(package),
    }
    monkeypatch.setattr(templates, "_read_asset", lambda name: altered.get(name) or original(name))
    with pytest.raises(WorkflowDocumentError) as error:
        TemplateCatalog().version(CSV_LEGACY)
    assert error.value.code == "TEMPLATE_CATALOG_UNAVAILABLE"


def test_curated_catalog_omits_unlisted_versions_but_honors_saved_references(
    catalog: TemplateCatalog,
) -> None:
    assert catalog.list_versions() == []
    selected = catalog.version(CSV_CURRENT)
    assert (
        catalog.prepare(CSV_CURRENT, selected.document_hash).package_hash == selected.document_hash
    )


def test_discovery_only_returns_listed_versions(
    catalog: TemplateCatalog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed_index(monkeypatch, lambda index: index["versions"][1].update(listed=True))
    assert [item.template_version_id for item in catalog.list_versions()] == [CSV_CURRENT]


def test_default_catalog_is_available_and_empty() -> None:
    assert TemplateCatalog().list_versions() == []
    assert set(templates._ASSET_DIGESTS) == {"catalog.v1.json"}


@pytest.mark.parametrize("version_id", [CSV_LEGACY, CSV_CURRENT, XLSX, TOTALS])
def test_retired_template_versions_are_unavailable_by_id(version_id: UUID) -> None:
    catalog = TemplateCatalog()
    with pytest.raises(WorkflowDocumentError) as detail:
        catalog.version(version_id)
    with pytest.raises(WorkflowDocumentError) as copy:
        catalog.prepare(version_id, "a" * 64)
    assert (detail.value.code, detail.value.status) == ("TEMPLATE_NOT_FOUND", 404)
    assert (copy.value.code, copy.value.status) == ("TEMPLATE_NOT_FOUND", 404)


def test_catalog_never_dispatches_newer_recipes_for_legacy_ids(catalog: TemplateCatalog) -> None:
    before = catalog.version(CSV_LEGACY)
    legacy = catalog.prepare(CSV_LEGACY, before.document_hash)
    current = catalog.prepare(CSV_CURRENT, catalog.version(CSV_CURRENT).document_hash)
    assert legacy.definition["nodes"][1]["type_version"] == "1.0.0"
    assert current.definition["nodes"][1]["type_version"] == "1.1.0"
    assert legacy.package_hash != current.package_hash
    assert catalog.version(CSV_LEGACY) == before
