"""Conservative cache accounting uses normalized input without double charging."""

from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.planning.configuration import ModelPolicy
from conceptflowai.planning.provider_types import ProviderError, ProviderProfile, Usage
from conceptflowai.planning.provider_wire import response_usage
from conceptflowai.planning.service import PlanningServiceError, policy_hash
from conceptflowai.planning.worker import priced_usage
from conceptflowai.workflows.documents import canonical_hash
from tests.unit.test_planning_configuration import planning_configuration, synthetic_policy
from tests.unit.test_planning_providers import envelope
from tests.unit.test_planning_xlsx_service import harness, request


def model(**changes: Any) -> ModelPolicy:
    values = dict(
        id="exact-synthetic-model",
        label="Synthetic model",
        input_microusd_per_million=100_000,
        output_microusd_per_million=500_000,
        cached_input_microusd_per_million=10_000,
        cache_write_microusd_per_million=250_000,
    )
    return ModelPolicy(**{**values, **changes})


def test_actual_completed_counter_regression_uses_ceiling_without_double_billing_writes() -> None:
    counters = Usage(5110, 741, 5851, cached_input_tokens=0, cache_write_tokens=5107)
    result = priced_usage(counters, model())
    # 3 ordinary +5107 write +741 output tokens; one final microUSD rounding.
    assert result.cost_microusd == 1648 and result.usage_final
    assert result.usage is counters


def test_mixed_reads_writes_and_ordinary_input_are_disjoint() -> None:
    counters = Usage(100, 10, 110, cached_input_tokens=30, cache_write_tokens=20)
    assert priced_usage(counters, model()).cost_microusd == 16


def test_positive_writes_without_price_remain_unknown_not_zero() -> None:
    result = priced_usage(
        Usage(100, 10, 110, cache_write_tokens=50), model(cache_write_microusd_per_million=None)
    )
    assert result.cost_microusd is None and result.usage_final


def test_missing_core_counter_and_nonfinal_receipt_cannot_be_priced() -> None:
    assert priced_usage(Usage(None, 10, None, cache_write_tokens=50), model()).cost_microusd is None
    result = priced_usage(Usage(100, 10, 110, cache_write_tokens=50), model(), final=False)
    assert result.cost_microusd is None and not result.usage_final


def test_missing_optional_write_detail_is_preserved_and_unattributed_input_is_bounded() -> None:
    counters = Usage(100, 0, 100, cached_input_tokens=20)
    assert priced_usage(counters, model()).cost_microusd == 21
    assert counters.cache_write_tokens is None
    explicit_zero = Usage(100, 0, 100, cached_input_tokens=20, cache_write_tokens=0)
    assert priced_usage(explicit_zero, model()).cost_microusd == 9


@pytest.mark.parametrize(
    "counters",
    [
        Usage(100, 10, 110, cached_input_tokens=80, cache_write_tokens=21),
        Usage(100, 10, 110, cache_write_tokens=101),
        Usage(100, 10, 109, cache_write_tokens=1),
        Usage(-1, 10, 9),
        Usage(True, 10, 11),
    ],
)
def test_invalid_counters_are_not_clamped_or_marked_final(counters: Usage) -> None:
    result = priced_usage(counters, model())
    assert not counters.valid and result.cost_microusd is None and not result.usage_final
    assert result.usage is counters


@pytest.mark.parametrize("profile", list(ProviderProfile))
def test_every_provider_profile_uses_normalized_cache_accounting(profile: ProviderProfile) -> None:
    counters = response_usage(profile, envelope(profile))
    assert counters.valid and counters.complete
    assert priced_usage(counters, model()).cost_microusd is not None
    if profile == ProviderProfile.ANTHROPIC_MESSAGES:
        assert counters.input_tokens == 7 and counters.cache_write_tokens == 4
        assert priced_usage(counters, model()).cost_microusd == 3


@pytest.mark.parametrize(
    "profile",
    [
        ProviderProfile.OPENAI_RESPONSES,
        ProviderProfile.AZURE_OPENAI_V1,
        ProviderProfile.OPENAI_COMPATIBLE_RESPONSES,
        ProviderProfile.OPENAI_COMPATIBLE_CHAT,
    ],
)
def test_wire_rejects_cached_plus_written_above_total_input(profile: ProviderProfile) -> None:
    value = envelope(profile)
    key = (
        "prompt_tokens_details"
        if profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT
        else "input_tokens_details"
    )
    value["usage"][key] = {"cached_tokens": 1, "cache_write_tokens": 2}
    with pytest.raises(ProviderError):
        response_usage(profile, value)


def test_ollama_rejects_cached_count_above_known_input() -> None:
    value = envelope(ProviderProfile.OLLAMA_CHAT)
    value["prompt_eval_cached_count"] = 3
    with pytest.raises(ProviderError):
        response_usage(ProviderProfile.OLLAMA_CHAT, value)


def test_missing_anthropic_cache_counter_does_not_invent_normalized_input_zero() -> None:
    value = envelope(ProviderProfile.ANTHROPIC_MESSAGES)
    del value["usage"]["cache_creation_input_tokens"]
    counters = response_usage(ProviderProfile.ANTHROPIC_MESSAGES, value)
    assert counters.input_tokens is None and counters.cache_write_tokens is None
    assert priced_usage(counters, model()).cost_microusd is None


def test_unset_ceiling_preserves_legacy_reviewed_policy_hash() -> None:
    legacy = model(cache_write_microusd_per_million=None)
    provider = synthetic_policy(models=(legacy,))
    old_model_fields = legacy.model_dump(mode="json", exclude={"cache_write_microusd_per_million"})
    expected = canonical_hash(
        {
            "provider": provider.model_dump(mode="json", exclude={"api_key", "models"}),
            "model": old_model_fields,
        }
    )
    assert policy_hash(provider, legacy) == expected
    assert policy_hash(provider, model()) != expected


def test_default_luna_ceiling_is_explicit_and_unpriced_custom_model_stays_unset() -> None:
    default = planning_configuration(openai_api_key=SecretStr("synthetic-private-key"))
    selected = default.provider_policies()[0].models[0]
    assert selected.cache_write_microusd_per_million == 250_000
    assert ModelPolicy(id="local", label="Local").cache_write_microusd_per_million is None


@pytest.mark.parametrize("rate", [-1, 1_000_000_001])
def test_cache_write_ceiling_has_operator_price_bounds(rate: int) -> None:
    with pytest.raises(ValidationError):
        model(cache_write_microusd_per_million=rate)


@pytest.mark.parametrize(
    "field", ["cached_input_microusd_per_million", "cache_write_microusd_per_million"]
)
def test_service_reservation_checks_the_highest_cache_rate_before_admission(field: str) -> None:
    state = harness()
    policy = synthetic_policy(models=(model(**{field: 2_000_000}),))
    state.service.settings.provider_policies = lambda: (policy,)  # type: ignore[method-assign]
    with pytest.raises(PlanningServiceError) as caught:
        state.service.accept(state.user_id, state.workspace_id, request(state), "price-test")
    assert caught.value.code == "PLANNING_PRICE_LIMIT_INVALID"
    state.repository.accept.assert_not_called()
