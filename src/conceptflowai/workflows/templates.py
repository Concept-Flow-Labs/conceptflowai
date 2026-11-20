"""Installation-curated template versions retain their original definitions.

The catalog ships with the application rather than accepting runtime publishers.
Every version retains a fixed portable export and separately pinned asset bytes.
Readiness is calculated against the current installation, while editable-copy
creation always reuses independent import sanitization and fresh draft identity.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
from collections.abc import Mapping
from importlib.resources import files
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, ValidationError, field_validator

from conceptflowai.workflows.documents import (
    InstalledImplementation,
    StrictModel,
    WorkflowDocumentError,
    _postgres_text,
    canonical_hash,
    publication_issues,
)
from conceptflowai.workflows.portability import (
    MAX_IMPORT_BYTES,
    PreparedImport,
    prepare_import,
    report_editor_ready,
)
from conceptflowai.workflows.validation import node_manifests

_ASSET_DIGESTS = {
    "catalog.v1.json": "77708aaed6a4b420036b6bd203942535b6f1ed5e76dc653417a3528672eee56e",
    "csv-regional-revenue.v1.0.0.json": (
        "3a348da2751c3faa602491e8e4a2cef1a2c341ba1b5a8e73f1b8fe03ddbfbbb3"
    ),
    "csv-regional-revenue.v1.1.0.json": (
        "c9eace9fd956aa870b2e01a9513fea87c6ed818a57a296e176eb73f784a8491d"
    ),
    "xlsx-regional-revenue.v1.0.0.json": (
        "e1e4a7b8672bdf2b14149bc5885d909d9fd013c4caf1c40261903beb16aad6a1"
    ),
    "csv-sales-totals.v1.0.0.json": (
        "cee5e5c2f30c01d1dd41b064cba52bff0b9bd5e5a2040229152b9ed6d755c112"
    ),
}


class InstantiateTemplateRequest(StrictModel):
    workspace_id: UUID
    reviewed_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=200, repr=False)

    @field_validator("workspace_id", mode="before")
    @classmethod
    def valid_workspace(cls, value: Any) -> UUID:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            return UUID(value)
        raise ValueError("Use a workspace UUID.")

    @field_validator("name")
    @classmethod
    def valid_text(cls, value: str) -> str:
        _postgres_text(value)
        if not value.strip():
            raise ValueError("Use a workflow name.")
        return value.strip()


class TemplateNodeDependency(StrictModel):
    type: str = Field(min_length=1, max_length=100)
    type_version: str = Field(min_length=1, max_length=50)
    contract_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class TemplateDataRequirement(StrictModel):
    input_name: str = Field(min_length=1, max_length=100)
    format: Literal["csv", "xlsx"]
    required_columns: list[str] = Field(min_length=1, max_length=100)
    max_rows: int = Field(ge=1, le=10_000)
    sheet_name: str | None = Field(default=None, min_length=1, max_length=31)
    header_row: int | None = Field(default=None, ge=1, le=100)
    notes: list[str] = Field(default_factory=list, max_length=20)


class TemplateIssue(StrictModel):
    code: str
    path: str
    message: str


class _TemplateMetadata(StrictModel):
    template_version_id: UUID
    template_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,99}$")
    version: str = Field(pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(max_length=2000)
    publisher: str = Field(min_length=1, max_length=200)
    visibility: Literal["installation"]
    is_latest: bool
    document_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    node_dependencies: list[TemplateNodeDependency] = Field(min_length=1, max_length=100)
    data_requirements: list[TemplateDataRequirement] = Field(min_length=1, max_length=100)
    required_services: list[str] = Field(max_length=20)


class TemplateVersionView(_TemplateMetadata):
    required_inputs: list[str]
    compatibility: Literal["ready", "connection_required", "incompatible"]
    ready_for_report_editor: bool
    warnings: list[str]
    issues: list[TemplateIssue]


class _TemplateRecord(_TemplateMetadata):
    listed: bool = True
    package_asset: str = Field(pattern=r"^[a-z][a-z0-9.-]{0,199}\.json$")


class _CatalogIndex(StrictModel):
    catalog_schema_version: Literal["1.0"]
    versions: list[_TemplateRecord] = Field(max_length=100)


def _unavailable() -> WorkflowDocumentError:
    return WorkflowDocumentError(
        "TEMPLATE_CATALOG_UNAVAILABLE", "The installed template catalog is unavailable.", 503
    )


def _read_asset(name: str) -> str:
    expected = _ASSET_DIGESTS.get(name)
    if expected is None:
        raise _unavailable()
    try:
        data = files("conceptflowai.workflows").joinpath("assets", "templates", name).read_bytes()
        if len(data) > MAX_IMPORT_BYTES or not hmac.compare_digest(
            hashlib.sha256(data).hexdigest(), expected
        ):
            raise _unavailable()
        return data.decode("utf-8")
    except (OSError, UnicodeError):
        raise _unavailable() from None


def _records() -> list[_TemplateRecord]:
    try:
        index = _CatalogIndex.model_validate_json(_read_asset("catalog.v1.json"))
        ids = {item.template_version_id for item in index.versions}
        versions = {(item.template_id, item.version) for item in index.versions}
        if len(ids) != len(index.versions) or len(versions) != len(index.versions):
            raise _unavailable()
        for template_id in {item.template_id for item in index.versions}:
            grouped = [item for item in index.versions if item.template_id == template_id]
            latest = [item for item in grouped if item.is_latest]
            newest = max(grouped, key=lambda item: tuple(map(int, item.version.split("."))))
            if len(latest) != 1 or latest[0].template_version_id != newest.template_version_id:
                raise _unavailable()
        return index.versions
    except (ValidationError, ValueError, TypeError):
        raise _unavailable() from None


def _prepared(record: _TemplateRecord) -> PreparedImport:
    try:
        raw = _read_asset(record.package_asset)
        result = prepare_import(raw)
        package = json.loads(raw)
        portable = copy.deepcopy(result.definition)
        portable["workflow_id"] = "wf_import"
        # A curated export must already be credential-free. Do not silently
        # change the promised immutable recipe when independent sanitization runs.
        if (
            result.package_hash != record.document_hash
            or result.name != record.name
            or result.description != record.description
            or package["definition"] != portable
            or package["compatibility"]["node_dependencies"]
            != [dependency.model_dump() for dependency in record.node_dependencies]
            or sorted(result.required_inputs)
            != sorted(requirement.input_name for requirement in record.data_requirements)
        ):
            raise _unavailable()
        by_input = {
            node["inputs"]["artifact_id"]["pointer"][1:]: node
            for node in result.definition["nodes"]
            if node["type"] in {"file.read_csv", "file.read_xlsx"}
            and node["inputs"].get("artifact_id", {}).get("source") == "input"
        }
        for requirement in record.data_requirements:
            parser = by_input.get(requirement.input_name)
            if parser is None or (
                parser["type"] != f"file.read_{requirement.format}"
                or parser["config"]["required_columns"] != requirement.required_columns
                or parser["config"]["max_rows"] != requirement.max_rows
                or parser["config"].get("sheet_name") != requirement.sheet_name
                or parser["config"].get("header_row") != requirement.header_row
            ):
                raise _unavailable()
        return result
    except (WorkflowDocumentError, ValueError, TypeError, KeyError):
        raise _unavailable() from None


class TemplateCatalog:
    def __init__(
        self,
        implementations: Mapping[tuple[str, str], InstalledImplementation] | None = None,
    ) -> None:
        self.implementations = copy.deepcopy(dict(implementations or {}))

    def list_versions(self) -> list[TemplateVersionView]:
        return [self._view(record) for record in _records() if record.listed]

    def version(self, template_version_id: UUID) -> TemplateVersionView:
        return self._view(self._record(template_version_id))

    def prepare(self, template_version_id: UUID, reviewed_hash: str) -> PreparedImport:
        record = self._record(template_version_id)
        result = _prepared(record)
        if not hmac.compare_digest(result.package_hash, reviewed_hash):
            raise WorkflowDocumentError(
                "TEMPLATE_REVIEW_CHANGED", "Review this template version again before copying.", 409
            )
        # An incompatible version may still become an explicit setup draft.
        # Publishing, inputs, connections and execution retain their own guards.
        return result

    @staticmethod
    def _record(template_version_id: UUID) -> _TemplateRecord:
        for record in _records():
            if record.template_version_id == template_version_id:
                return record
        raise WorkflowDocumentError(
            "TEMPLATE_NOT_FOUND", "The template version was not found.", 404
        )

    def _view(self, record: _TemplateRecord) -> TemplateVersionView:
        prepared = _prepared(record)
        checks = publication_issues(prepared.definition, self.implementations)
        issues = [
            TemplateIssue(code=issue.code, path=issue.path, message=issue.message)
            for issue in checks.issues
        ]
        manifests = node_manifests()
        for index, dependency in enumerate(record.node_dependencies):
            manifest = manifests.get((dependency.type, dependency.type_version))
            if manifest is None or canonical_hash(manifest) != dependency.contract_digest:
                issues.append(
                    TemplateIssue(
                        code="TEMPLATE_CONTRACT_CHANGED",
                        path=f"/node_dependencies/{index}",
                        message="This version requires its original supported node contract.",
                    )
                )
        editor_ready = report_editor_ready(prepared.definition)
        if not editor_ready and not issues and not record.required_services:
            issues.append(
                TemplateIssue(
                    code="TEMPLATE_REPORT_EDITOR_UNSUPPORTED",
                    path="/input_schema",
                    message="This template needs setup outside the current report editor.",
                )
            )
        compatibility: Literal["ready", "connection_required", "incompatible"] = "ready"
        if issues:
            compatibility = "incompatible"
        elif record.required_services:
            compatibility = "connection_required"
        warnings = list(prepared.warnings)
        if compatibility == "incompatible":
            warnings.append(
                "This version can be copied as a setup draft; resolve its blockers first."
            )
        elif compatibility == "connection_required":
            warnings.append(
                "Configure the required services before publishing or running this draft."
            )
        return TemplateVersionView(
            **record.model_dump(exclude={"package_asset", "listed"}),
            required_inputs=list(prepared.required_inputs),
            compatibility=compatibility,
            ready_for_report_editor=compatibility == "ready" and editor_ready,
            warnings=warnings,
            issues=issues[:100],
        )
