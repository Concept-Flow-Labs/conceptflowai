"""Versioned connector operation contracts, independent of network clients and secrets."""

from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from importlib.resources import files
from typing import Any, Literal
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from conceptflowai.connectors.configuration import PROVIDERS
from conceptflowai.connectors.contracts import ConnectorError
from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.schema_compatibility import is_schema_assignable
from conceptflowai.workflows.validation import _input_schema_issues


class OperationLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    timeout_seconds: int = Field(default=30, strict=True, ge=1, le=30)
    max_response_bytes: int = Field(default=262_144, strict=True, ge=1, le=262_144)
    max_binary_bytes: int = Field(default=98_304, strict=True, ge=1, le=98_304)
    max_requests: int = Field(default=1, strict=True, ge=1, le=3)
    max_page_items: int = Field(default=100, strict=True, ge=1, le=1000)


class ProviderDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    label: str
    description: str
    docs_url: str
    default_base_url: str
    auth_modes: tuple[str, ...]
    setup_notes: str


class OperationDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    operation_id: str = Field(validation_alias=AliasChoices("operation_id", "id"))
    provider: str
    version: Literal[1] = 1
    label: str
    description: str = ""
    effect: Literal["read", "write"]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    result_pointer: str = ""
    auth_modes: tuple[str, ...]
    oauth_scopes: tuple[str, ...] = ()
    scope_alternatives: tuple[tuple[str, ...], ...] = ()
    token_kinds: tuple[str, ...] = ()
    resource_fields: tuple[str, ...] = ()
    docs_url: str
    pagination_notes: str
    replay_notes: str
    limits: OperationLimits = Field(default_factory=OperationLimits)
    implementation_state: Literal["contract", "implemented"] = "contract"

    @model_validator(mode="after")
    def explicit_contract(self) -> OperationDefinition:
        if (
            self.provider not in PROVIDERS
            or not self.operation_id.startswith(self.provider + ".")
            or re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", self.operation_id) is None
            or len(self.operation_id) > 150
        ):
            raise ValueError("Use a versioned operation belonging to a known connector")
        if (
            self.input_schema.get("type") != "object"
            or self.input_schema.get("additionalProperties") is not False
        ):
            raise ValueError("Connector arguments require a closed outer object")
        Draft202012Validator.check_schema(self.input_schema)
        if not is_schema_assignable(self.input_schema, self.input_schema):
            raise ValueError("Connector input contracts must use the supported containment dialect")
        if _input_schema_issues(self.output_schema):
            raise ValueError("Default connector outputs must be explicit closed form schemas")
        if re.fullmatch(r"(?:/(?:[^~/]|~[01])*)*", self.result_pointer) is None:
            raise ValueError("Use an explicit JSON result pointer")
        parsed = urlsplit(self.docs_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Connector documentation must name an HTTPS source")
        if not self.auth_modes or any(
            mode not in {"oauth2", "bearer", "api_key", "basic", "database", "none"}
            for mode in self.auth_modes
        ):
            raise ValueError("Use explicit supported connector authentication modes")
        return self

    @property
    def id(self) -> str:
        return self.operation_id

    @property
    def requires_approval(self) -> bool:
        return self.effect == "write"

    @property
    def default_output_schema(self) -> dict[str, Any]:
        return copy.deepcopy(self.output_schema)

    @property
    def default_input_schema(self) -> dict[str, Any]:
        """Narrow generic catalog maps into editable closed forms, never broaden them."""

        def narrow(schema: dict[str, Any]) -> dict[str, Any]:
            if "type" not in schema:
                return {
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                }
            result = copy.deepcopy(schema)
            if schema["type"] == "object":
                result["properties"] = {
                    name: narrow(child) for name, child in schema.get("properties", {}).items()
                }
                result["additionalProperties"] = False
            elif schema["type"] == "array":
                result["items"] = narrow(schema["items"])
            return result

        return narrow(self.input_schema)

    def definition_hash(self) -> str:
        return canonical_hash(self.model_dump(mode="json"))


class CatalogDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    format: Literal["conceptflowai-connector-catalog-v1"] = "conceptflowai-connector-catalog-v1"
    version: Literal[1] = 1
    providers: tuple[ProviderDefinition, ...]
    operations: tuple[OperationDefinition, ...]

    @model_validator(mode="after")
    def distinct(self) -> CatalogDefinition:
        providers = [item.id for item in self.providers]
        keys = [(item.operation_id, item.version) for item in self.operations]
        if len(set(providers)) != len(providers) or set(providers) != PROVIDERS:
            raise ValueError("The catalog must describe each configured provider exactly once")
        if len(set(keys)) != len(keys):
            raise ValueError("Connector operation versions must be unique")
        return self


@lru_cache(maxsize=1)
def _catalog() -> CatalogDefinition:
    document = json.loads(
        files("conceptflowai.connectors").joinpath("assets/catalog.v1.json").read_text()
    )
    return CatalogDefinition.model_validate(document)


def catalog_document() -> dict[str, Any]:
    return _catalog().model_dump(mode="json")


def catalog_hash() -> str:
    return canonical_hash(catalog_document())


def operations() -> tuple[OperationDefinition, ...]:
    return tuple(item.model_copy(deep=True) for item in _catalog().operations)


def providers() -> tuple[ProviderDefinition, ...]:
    return tuple(item.model_copy(deep=True) for item in _catalog().providers)


def get_operation(
    operation_id: str, version: int = 1, *, require_implemented: bool = False
) -> OperationDefinition:
    for item in _catalog().operations:
        if item.operation_id == operation_id and type(version) is int and item.version == version:
            if require_implemented and item.implementation_state != "implemented":
                raise ConnectorError("CONNECTOR_NOT_IMPLEMENTED")
            return item.model_copy(deep=True)
    raise ConnectorError("CONNECTOR_OPERATION_UNKNOWN")


def get_provider(provider_id: str) -> ProviderDefinition:
    for item in _catalog().providers:
        if item.id == provider_id:
            return item.model_copy(deep=True)
    raise ConnectorError("CONNECTOR_PROVIDER_UNKNOWN")
