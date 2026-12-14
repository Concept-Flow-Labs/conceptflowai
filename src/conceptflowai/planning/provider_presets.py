"""Fixed destinations and initial models for credential-based planning setup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pydantic import SecretStr
from pydantic_core import PydanticCustomError

from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.planning.provider_wire import (
    BEDROCK_LUNA_ENDPOINT,
    COHERE_CHAT_ENDPOINT,
    DEEPSEEK_RESPONSES_ENDPOINT,
    FIREWORKS_CHAT_ENDPOINT,
    GROQ_CHAT_ENDPOINT,
    OPENROUTER_CHAT_ENDPOINT,
    TOGETHER_CHAT_ENDPOINT,
    XAI_RESPONSES_ENDPOINT,
)

if TYPE_CHECKING:
    from conceptflowai.planning.configuration import PlanningConfiguration, ProviderPolicy


@dataclass(frozen=True)
class _Preset:
    id: str
    label: str
    key_fields: tuple[str, ...]
    profile: ProviderProfile
    endpoint: str
    model: str
    model_label: str
    reasoning_effort: str | None = None


_RESPONSES = ProviderProfile.OPENAI_COMPATIBLE_RESPONSES
_CHAT = ProviderProfile.OPENAI_COMPATIBLE_CHAT
_PRESETS = (
    _Preset(
        "openai",
        "OpenAI",
        ("openai_api_key",),
        ProviderProfile.OPENAI_RESPONSES,
        "https://api.openai.com/v1/responses",
        "gpt-6-luna",
        "GPT-6 Luna",
        "none",
    ),
    _Preset(
        "anthropic",
        "Anthropic",
        ("anthropic_api_key",),
        ProviderProfile.ANTHROPIC_MESSAGES,
        "https://api.anthropic.com/v1/messages",
        "claude-haiku-5-5",
        "Claude Haiku 5.5",
    ),
    _Preset(
        "gemini",
        "Google Gemini",
        ("google_api_key", "gemini_api_key"),
        ProviderProfile.GEMINI_INTERACTIONS,
        "https://generativelanguage.googleapis.com/v1/interactions",
        "gemini-3.8-flash",
        "Gemini 3.8 Flash",
    ),
    _Preset(
        "bedrock",
        "Amazon Bedrock",
        ("aws_bearer_token_bedrock",),
        _RESPONSES,
        BEDROCK_LUNA_ENDPOINT,
        "openai.gpt-6-luna",
        "GPT-6 Luna (US East)",
        "none",
    ),
    _Preset(
        "cohere",
        "Cohere",
        ("cohere_api_key",),
        _CHAT,
        COHERE_CHAT_ENDPOINT,
        "command-a-plus-05-2026",
        "Command A+",
    ),
    _Preset(
        "deepseek",
        "DeepSeek",
        ("deepseek_api_key",),
        _RESPONSES,
        DEEPSEEK_RESPONSES_ENDPOINT,
        "deepseek-flash",
        "DeepSeek Flash",
        "none",
    ),
    _Preset(
        "mistral",
        "Mistral",
        ("mistral_api_key",),
        _RESPONSES,
        "https://api.mistral.ai/v1/responses",
        "mistral-small-2603",
        "Mistral Small 4",
    ),
    _Preset(
        "groq",
        "Groq",
        ("groq_api_key",),
        _CHAT,
        GROQ_CHAT_ENDPOINT,
        "openai/gpt-oss-20b",
        "GPT-OSS 20B",
    ),
    _Preset(
        "xai",
        "xAI",
        ("xai_api_key",),
        _RESPONSES,
        XAI_RESPONSES_ENDPOINT,
        "grok-4.3",
        "Grok 4.3",
        "none",
    ),
    _Preset(
        "openrouter",
        "OpenRouter",
        ("openrouter_api_key",),
        _CHAT,
        OPENROUTER_CHAT_ENDPOINT,
        "openai/gpt-6-luna",
        "GPT-6 Luna",
    ),
    _Preset(
        "together",
        "Together AI",
        ("together_api_key",),
        _CHAT,
        TOGETHER_CHAT_ENDPOINT,
        "Qwen/Qwen3.5-9B",
        "Qwen3.5 9B",
    ),
    _Preset(
        "fireworks",
        "Fireworks AI",
        ("fireworks_api_key",),
        _CHAT,
        FIREWORKS_CHAT_ENDPOINT,
        "accounts/fireworks/models/kimi-k2p5",
        "Kimi K2.5",
    ),
)

PRESET_KEY_FIELDS = (
    *(name for preset in _PRESETS for name in preset.key_fields),
    "azure_openai_api_key",
)
AZURE_CONFIG_FIELDS = ("azure_openai_endpoint", "azure_openai_deployment")


def _configured_key(config: PlanningConfiguration, fields: tuple[str, ...]) -> SecretStr | None:
    for field in fields:
        key = getattr(config, field)
        if isinstance(key, SecretStr) and key.get_secret_value().strip():
            return key
    return None


def configured_provider_presets(
    config: PlanningConfiguration, *, provider_id: str | None = None
) -> tuple[ProviderPolicy, ...]:
    from conceptflowai.planning.configuration import ModelPolicy, ProviderPolicy

    explicit = {policy.id for policy in config.planning_providers}
    policies = []
    for preset in _PRESETS:
        if provider_id is not None and preset.id != provider_id:
            continue
        key = _configured_key(config, preset.key_fields)
        if key is None or preset.id in explicit:
            continue
        model = ModelPolicy(id=preset.model, label=preset.model_label)
        if preset.id == "openai":
            # Preserve the existing versioned pricing policy for direct OpenAI jobs.
            model = ModelPolicy(
                id=preset.model,
                label=preset.model_label,
                input_microusd_per_million=100_000,
                output_microusd_per_million=500_000,
                cached_input_microusd_per_million=10_000,
                cache_write_microusd_per_million=250_000,
            )
        origin = "https://" + urlsplit(preset.endpoint).netloc
        policies.append(
            ProviderPolicy(
                id=preset.id,
                label=preset.label,
                profile=preset.profile,
                endpoint=preset.endpoint,
                allowed_origins=(origin,),
                models=(model,),
                api_key=key,
                reasoning_effort=preset.reasoning_effort,
            )
        )

    key = _configured_key(config, ("azure_openai_api_key",))
    if key is not None and "azure" not in explicit and provider_id in {None, "azure"}:
        if not config.azure_openai_endpoint or not config.azure_openai_deployment:
            raise PydanticCustomError(
                "azure_openai_settings_incomplete",
                "Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT for your Azure OpenAI key",
            )
        origin = config.azure_openai_endpoint.removesuffix("/")
        policies.append(
            ProviderPolicy(
                id="azure",
                label="Azure OpenAI",
                profile=ProviderProfile.AZURE_OPENAI_V1,
                endpoint=origin + "/openai/v1/responses",
                allowed_origins=(origin,),
                models=(
                    ModelPolicy(
                        id=config.azure_openai_deployment, label=config.azure_openai_deployment
                    ),
                ),
                api_key=key,
            )
        )
    return tuple(policies)
