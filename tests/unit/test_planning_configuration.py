"""Operator policy selection, disclosure gates and synthetic credential redaction."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.planning.configuration import (
    ModelPolicy,
    PlanningConfiguration,
    ProviderPolicy,
)
from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.planning.service import PlanningRequest


def planning_configuration(**overrides: Any) -> PlanningConfiguration:
    # Explicit synthetic overrides prevent these tests from inspecting real keys.
    values = {"planning_enabled": True, "planning_providers": (), "openai_api_key": None}
    return PlanningConfiguration(_env_file=None, **{**values, **overrides})


def synthetic_policy(**overrides: Any) -> ProviderPolicy:
    values: dict[str, Any] = {
        "id": "openai",
        "label": "Synthetic policy",
        "profile": ProviderProfile.OPENAI_RESPONSES,
        "endpoint": "https://api.openai.com/v1/responses",
        "allowed_origins": ("https://api.openai.com",),
        "models": (ModelPolicy(id="exact-synthetic-model", label="Pinned test model"),),
        "api_key": SecretStr("synthetic-private-key"),
    }
    return ProviderPolicy(**{**values, **overrides})


def test_provider_configuration_is_disabled_without_operator_enablement() -> None:
    settings = planning_configuration(
        planning_enabled=False, openai_api_key=SecretStr("synthetic-private-key")
    )
    assert settings.provider_policies() == ()
    assert planning_configuration().provider_policies() == ()


def test_default_openai_policy_has_an_exact_model_and_reviewed_endpoint() -> None:
    settings = planning_configuration(openai_api_key=SecretStr("synthetic-private-key"))
    policies = settings.provider_policies()
    assert len(policies) == 1
    policy = policies[0]
    assert policy.id == "openai"
    assert policy.profile == ProviderProfile.OPENAI_RESPONSES
    assert policy.endpoint == "https://api.openai.com/v1/responses"
    assert policy.allowed_origins == ("https://api.openai.com",)
    assert policy.reasoning_effort == "none"
    assert [model.id for model in policy.models] == ["gpt-6-luna"]
    assert policy.external_processing


def test_explicit_operator_policy_replaces_implicit_defaults_without_model_fallback() -> None:
    selected = synthetic_policy()
    settings = planning_configuration(
        planning_providers=(selected,), openai_api_key=SecretStr("synthetic-unused-default")
    )
    assert settings.provider_policies() == (selected,)
    assert [model.id for model in settings.provider_policies()[0].models] == [
        "exact-synthetic-model"
    ]


def test_global_external_processing_denial_keeps_only_explicit_local_policy() -> None:
    local = synthetic_policy(
        id="local",
        profile=ProviderProfile.OLLAMA_CHAT,
        endpoint="http://localhost:11434/api/chat",
        allowed_origins=("http://localhost:11434",),
        allow_local_http=True,
        api_key=None,
    )
    settings = planning_configuration(
        planning_providers=(synthetic_policy(), local),
        openai_api_key=SecretStr("synthetic-private-key"),
        planning_external_processing_allowed=False,
    )
    assert settings.provider_policies() == (local,)
    assert not local.external_processing


def test_policy_and_settings_never_serialize_plain_credentials() -> None:
    policy = synthetic_policy()
    settings = planning_configuration(
        planning_providers=(policy,), openai_api_key=SecretStr("synthetic-default-key")
    )
    for value in (
        repr(policy),
        policy.model_dump_json(),
        repr(settings),
        settings.model_dump_json(),
    ):
        assert "synthetic-private-key" not in value
        assert "synthetic-default-key" not in value


@pytest.mark.parametrize(
    "overrides",
    [
        {"endpoint": "https://api.openai.com/v1/responses?key=synthetic-private-key"},
        {"allowed_origins": ("https://unapproved.example",)},
        {"endpoint": "https://unapproved.example/v1/responses"},
        {"api_key": SecretStr("synthetic-private-key\ninvalid")},
        {"models": (ModelPolicy(id="same", label="One"), ModelPolicy(id="same", label="Two"))},
    ],
)
def test_invalid_operator_policy_fails_closed_without_secret_errors(
    overrides: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError) as caught:
        synthetic_policy(**overrides)
    assert "synthetic-private-key" not in str(caught.value)


def test_unpriced_models_explicitly_use_token_only_accounting() -> None:
    model = ModelPolicy(id="local-model", label="Local model")
    assert model.input_microusd_per_million is None
    assert model.output_microusd_per_million is None
    assert model.cached_input_microusd_per_million is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"input_microusd_per_million": 10},
        {"output_microusd_per_million": 10},
        {"input_microusd_per_million": -1, "output_microusd_per_million": 10},
        {"input_microusd_per_million": 10, "output_microusd_per_million": 1_000_000_001},
    ],
)
def test_partial_negative_or_unbounded_prices_are_rejected(overrides: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        ModelPolicy(id="synthetic-model", label="Test", **overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        {"planning_daily_tokens": 0},
        {"planning_daily_tokens": 10_000_001},
        {"planning_attempt_tokens": 39_999},
        {"planning_max_attempts": 4},
        {"planning_max_output_tokens": 4097},
        {"planning_timeout_seconds": 61},
        {"planning_retention_days": 31},
    ],
)
def test_planning_limits_are_bounded(overrides: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        planning_configuration(**overrides)


def test_duplicate_operator_policy_ids_are_rejected() -> None:
    with pytest.raises(ValidationError):
        planning_configuration(planning_providers=(synthetic_policy(), synthetic_policy()))


@pytest.mark.parametrize("field", ["endpoint", "allowed_origins", "api_key", "profile"])
def test_planning_command_cannot_override_operator_provider_authority(field: str) -> None:
    with pytest.raises(ValidationError):
        PlanningRequest.model_validate(
            {
                "provider": "openai",
                "model": "exact-synthetic-model",
                "prompt": "A report",
                field: "synthetic-private-key",
            }
        )
