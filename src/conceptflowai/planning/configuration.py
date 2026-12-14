"""Operator-owned model policies; clients choose IDs, never endpoints or secrets."""

from __future__ import annotations

from typing import Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from conceptflowai.planning.environment import PreserveGeminiCredential
from conceptflowai.planning.provider_presets import PRESET_KEY_FIELDS, configured_provider_presets
from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.planning.providers import HttpPlanningProvider

MODEL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$"


class ModelPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    id: str = Field(min_length=1, max_length=200, pattern=MODEL_ID_PATTERN)
    label: str = Field(min_length=1, max_length=200)
    input_microusd_per_million: int | None = Field(default=None, ge=0, le=1_000_000_000)
    output_microusd_per_million: int | None = Field(default=None, ge=0, le=1_000_000_000)
    cached_input_microusd_per_million: int | None = Field(default=None, ge=0, le=1_000_000_000)
    # A total cache-write rate ceiling, not a surcharge or an invoice quote.
    cache_write_microusd_per_million: int | None = Field(default=None, ge=0, le=1_000_000_000)

    @model_validator(mode="after")
    def complete_prices(self) -> ModelPolicy:
        if (self.input_microusd_per_million is None) != (self.output_microusd_per_million is None):
            raise ValueError("Configure both input and output prices, or use token-only accounting")
        return self


class ProviderDestination(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    profile: ProviderProfile
    endpoint: str = Field(repr=False)
    allowed_origins: tuple[str, ...]
    allow_local_http: bool = False
    reasoning_effort: str | None = None

    @property
    def external_processing(self) -> bool:
        return urlsplit(self.endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}

    def adapter(self, api_key: str | None) -> HttpPlanningProvider:
        return HttpPlanningProvider(
            self.profile,
            endpoint=self.endpoint,
            allowed_origins=self.allowed_origins,
            api_key=api_key,
            allow_local_http=self.allow_local_http,
            reasoning_effort=self.reasoning_effort,
        )


class ProviderPolicy(ProviderDestination):
    label: str = Field(min_length=1, max_length=100)
    models: tuple[ModelPolicy, ...] = Field(min_length=1, max_length=20)
    api_key: SecretStr | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def valid_policy(self) -> ProviderPolicy:
        if len({model.id for model in self.models}) != len(self.models):
            raise ValueError("Model policy IDs must be unique")
        self.adapter(self.api_key.get_secret_value() if self.api_key else None)
        return self


class PlanningConfiguration(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    planning_external_processing_allowed: bool = True
    planning_external_workspace_denylist: tuple[UUID, ...] = ()
    planning_providers: tuple[ProviderPolicy, ...] = ()
    openai_api_key: SecretStr | None = Field(default=None, repr=False)
    anthropic_api_key: SecretStr | None = Field(default=None, repr=False)
    gemini_api_key: SecretStr | None = Field(default=None, repr=False)
    google_api_key: SecretStr | None = Field(default=None, repr=False)
    azure_openai_api_key: SecretStr | None = Field(default=None, repr=False)
    azure_openai_endpoint: str | None = Field(default=None, repr=False)
    azure_openai_deployment: str | None = None
    aws_bearer_token_bedrock: SecretStr | None = Field(default=None, repr=False)
    cohere_api_key: SecretStr | None = Field(default=None, repr=False)
    deepseek_api_key: SecretStr | None = Field(default=None, repr=False)
    mistral_api_key: SecretStr | None = Field(default=None, repr=False)
    groq_api_key: SecretStr | None = Field(default=None, repr=False)
    xai_api_key: SecretStr | None = Field(default=None, repr=False)
    openrouter_api_key: SecretStr | None = Field(default=None, repr=False)
    together_api_key: SecretStr | None = Field(default=None, repr=False)
    fireworks_api_key: SecretStr | None = Field(default=None, repr=False)
    planning_enabled: bool = False
    planning_policy_version: str = Field(default="local-planning-v1", min_length=1, max_length=100)
    planning_daily_tokens: int = Field(default=500_000, ge=1, le=10_000_000)
    planning_daily_cost_microusd: int = Field(default=1_000_000, ge=1, le=100_000_000)
    planning_attempt_tokens: int = Field(default=40_000, ge=40_000, le=100_000)
    planning_attempt_cost_microusd: int = Field(default=20_000, ge=1, le=10_000_000)
    planning_max_attempts: int = Field(default=3, ge=1, le=3)
    planning_max_output_tokens: int = Field(default=4096, ge=512, le=4096)
    planning_timeout_seconds: int = Field(default=60, ge=1, le=60)
    planning_retention_days: int = Field(default=7, ge=1, le=30)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        guard = PreserveGeminiCredential(settings_cls, {})
        return (
            init_settings,
            guard,
            env_settings,
            guard,
            dotenv_settings,
            guard,
            file_secret_settings,
            guard,
        )

    @field_validator(*PRESET_KEY_FIELDS)
    @classmethod
    def ignore_blank_keys(cls, value: SecretStr | None) -> SecretStr | None:
        return value if value and value.get_secret_value().strip() else None

    @model_validator(mode="after")
    def resolve_planning(self) -> Self:
        if "planning_enabled" not in self.model_fields_set:
            enabled = any(getattr(self, name) for name in PRESET_KEY_FIELDS)
            object.__setattr__(self, "planning_enabled", enabled)
        # Reject invalid provider settings at startup, before a job can be admitted.
        self.provider_policies()
        return self

    @field_validator("planning_providers")
    @classmethod
    def unique_policies(cls, value: tuple[ProviderPolicy, ...]) -> tuple[ProviderPolicy, ...]:
        if len({provider.id for provider in value}) != len(value) or len(value) > 20:
            raise ValueError("Use at most 20 distinct provider policy IDs")
        return value

    def provider_policies(self) -> tuple[ProviderPolicy, ...]:
        if not self.planning_enabled:
            return ()
        if not self.planning_external_processing_allowed:
            return tuple(
                policy for policy in self.planning_providers if not policy.external_processing
            )
        policies = (*self.planning_providers, *configured_provider_presets(self))
        if len(policies) > 20:
            raise ValueError("Use at most 20 distinct provider policy IDs")
        return policies
