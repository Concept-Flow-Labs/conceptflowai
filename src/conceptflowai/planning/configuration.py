"""Operator-owned model policies; clients choose IDs, never endpoints or secrets."""

from __future__ import annotations

from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings

from conceptflowai.planning.provider_types import ProviderProfile


class ModelPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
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


class ProviderPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    label: str = Field(min_length=1, max_length=100)
    profile: ProviderProfile
    endpoint: str = Field(repr=False)
    allowed_origins: tuple[str, ...]
    models: tuple[ModelPolicy, ...] = Field(min_length=1, max_length=20)
    api_key: SecretStr | None = Field(default=None, repr=False)
    allow_local_http: bool = False
    reasoning_effort: str | None = None

    @property
    def external_processing(self) -> bool:
        return urlsplit(self.endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}

    @model_validator(mode="after")
    def valid_policy(self) -> ProviderPolicy:
        if len({model.id for model in self.models}) != len(self.models):
            raise ValueError("Model policy IDs must be unique")
        # The adapter performs official path/origin validation before any dispatch.
        # Apply it at startup too, so a malformed operator policy fails closed.
        from conceptflowai.planning.providers import HttpPlanningProvider

        HttpPlanningProvider(
            self.profile,
            endpoint=self.endpoint,
            allowed_origins=self.allowed_origins,
            api_key=self.api_key.get_secret_value() if self.api_key else None,
            allow_local_http=self.allow_local_http,
            reasoning_effort=self.reasoning_effort,
        )
        return self


class PlanningConfiguration(BaseSettings):
    planning_enabled: bool = False
    planning_external_processing_allowed: bool = True
    planning_external_workspace_denylist: tuple[UUID, ...] = ()
    planning_providers: tuple[ProviderPolicy, ...] = ()
    openai_api_key: SecretStr | None = None
    planning_policy_version: str = Field(default="local-planning-v1", min_length=1, max_length=100)
    planning_daily_tokens: int = Field(default=500_000, ge=1, le=10_000_000)
    planning_daily_cost_microusd: int = Field(default=1_000_000, ge=1, le=100_000_000)
    planning_attempt_tokens: int = Field(default=40_000, ge=40_000, le=100_000)
    planning_attempt_cost_microusd: int = Field(default=20_000, ge=1, le=10_000_000)
    planning_max_attempts: int = Field(default=3, ge=1, le=3)
    planning_max_output_tokens: int = Field(default=4096, ge=512, le=4096)
    planning_timeout_seconds: int = Field(default=60, ge=1, le=60)
    planning_retention_days: int = Field(default=7, ge=1, le=30)

    @field_validator("planning_providers")
    @classmethod
    def unique_policies(cls, value: tuple[ProviderPolicy, ...]) -> tuple[ProviderPolicy, ...]:
        if len({provider.id for provider in value}) != len(value) or len(value) > 20:
            raise ValueError("Use at most 20 distinct provider policy IDs")
        return value

    def provider_policies(self) -> tuple[ProviderPolicy, ...]:
        if not self.planning_enabled:
            return ()
        policies = list(self.planning_providers)
        if self.openai_api_key and not any(policy.id == "openai" for policy in policies):
            policies.append(
                ProviderPolicy(
                    id="openai",
                    label="OpenAI",
                    profile=ProviderProfile.OPENAI_RESPONSES,
                    endpoint="https://api.openai.com/v1/responses",
                    allowed_origins=("https://api.openai.com",),
                    api_key=self.openai_api_key,
                    reasoning_effort="none",
                    models=(
                        ModelPolicy(
                            id="gpt-6-luna",
                            label="GPT-6 Luna",
                            input_microusd_per_million=100_000,
                            output_microusd_per_million=500_000,
                            cached_input_microusd_per_million=10_000,
                            cache_write_microusd_per_million=250_000,
                        ),
                    ),
                )
            )
        return tuple(
            policy
            for policy in policies
            if self.planning_external_processing_allowed or not policy.external_processing
        )
