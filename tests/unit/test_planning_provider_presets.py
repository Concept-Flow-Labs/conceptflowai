"""Public key presets use one reviewed protocol, endpoint and model per request."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.planning.configuration import PlanningConfiguration
from conceptflowai.planning.domain import model_output_schema
from conceptflowai.planning.provider_presets import PRESET_KEY_FIELDS
from conceptflowai.planning.provider_types import ProviderError, ProviderProfile
from conceptflowai.planning.provider_wire import request_body
from conceptflowai.planning.providers import HttpPlanningProvider
from tests.unit.test_planning_providers import REQUEST, envelope

# The expected addresses are deliberately independent of the preset registry.
CASES = (
    ("openai_api_key", "openai", "https://api.openai.com/v1/responses", "gpt-6-luna"),
    ("anthropic_api_key", "anthropic", "https://api.anthropic.com/v1/messages", "claude-haiku-5-5"),
    (
        "gemini_api_key",
        "gemini",
        "https://generativelanguage.googleapis.com/v1/interactions",
        "gemini-3.8-flash",
    ),
    (
        "google_api_key",
        "gemini",
        "https://generativelanguage.googleapis.com/v1/interactions",
        "gemini-3.8-flash",
    ),
    (
        "azure_openai_api_key",
        "azure",
        "https://reviewed.openai.azure.com/openai/v1/responses",
        "deployment-name",
    ),
    (
        "aws_bearer_token_bedrock",
        "bedrock",
        "https://bedrock-mantle.us-east-1.api.aws/openai/v1/responses",
        "openai.gpt-6-luna",
    ),
    (
        "cohere_api_key",
        "cohere",
        "https://api.cohere.ai/compatibility/v1/chat/completions",
        "command-a-plus-05-2026",
    ),
    ("deepseek_api_key", "deepseek", "https://api.deepseek.com/responses", "deepseek-flash"),
    ("mistral_api_key", "mistral", "https://api.mistral.ai/v1/responses", "mistral-small-2603"),
    (
        "groq_api_key",
        "groq",
        "https://api.groq.com/openai/v1/chat/completions",
        "openai/gpt-oss-20b",
    ),
    ("xai_api_key", "xai", "https://api.x.ai/v1/responses", "grok-4.3"),
    (
        "openrouter_api_key",
        "openrouter",
        "https://openrouter.ai/api/v1/chat/completions",
        "openai/gpt-6-luna",
    ),
    (
        "together_api_key",
        "together",
        "https://api.together.ai/v1/chat/completions",
        "Qwen/Qwen3.5-9B",
    ),
    (
        "fireworks_api_key",
        "fireworks",
        "https://api.fireworks.ai/inference/v1/chat/completions",
        "accounts/fireworks/models/kimi-k2p5",
    ),
)
AZURE = {
    "azure_openai_endpoint": "https://reviewed.openai.azure.com/",
    "azure_openai_deployment": "deployment-name",
}


def configuration(**kwargs: Any) -> PlanningConfiguration:
    with patch.dict("os.environ", {}, clear=True):
        return PlanningConfiguration(_env_file=None, **kwargs)


@pytest.mark.parametrize(("field", "provider_id", "endpoint", "model"), CASES)
def test_one_key_dispatches_to_its_own_model_and_recognized_origin(
    field: str, provider_id: str, endpoint: str, model: str
) -> None:
    values: dict[str, Any] = {field: "synthetic-value"}
    if provider_id == "azure":
        values.update(AZURE)
    (policy,) = configuration(**values).provider_policies()
    assert policy.id == provider_id
    assert policy.allowed_origins == (str(httpx.URL(endpoint).copy_with(path="")),)
    assert policy.models[0].id == model
    assert "synthetic-value" not in repr(policy) + policy.model_dump_json()
    schema = model_output_schema()
    request = replace(REQUEST, model=model, output_schema=schema)
    sent = []

    def respond(wire: httpx.Request) -> httpx.Response:
        sent.append(wire)
        return httpx.Response(200, json=envelope(policy.profile))

    assert policy.api_key is not None
    adapter = HttpPlanningProvider(
        policy.profile,
        endpoint=policy.endpoint,
        allowed_origins=policy.allowed_origins,
        api_key=policy.api_key.get_secret_value(),
        reasoning_effort=policy.reasoning_effort,
        transport=httpx.MockTransport(respond),
    )
    deltas: list[str] = []
    if provider_id in {"groq", "bedrock", "together"}:
        assert not adapter.capabilities.native_streaming
        reply = adapter.stream(request, on_delta=deltas.append)
        assert deltas == [reply.text]
    else:
        reply = adapter.generate(request)
    (wire,) = sent
    assert reply.text == '{"answer":"yes"}'
    assert str(wire.url) == endpoint
    key_header = {"gemini": "x-goog-api-key", "azure": "api-key"}.get(provider_id, "authorization")
    assert wire.headers[key_header] == (
        "Bearer synthetic-value" if key_header == "authorization" else "synthetic-value"
    )
    assert b"synthetic-value" not in wire.content
    body = json.loads(wire.content)
    assert body["model"] == model and body["stream"] is False
    if provider_id == "cohere":
        assert body["response_format"]["type"] == "json_object"
        assert body["max_tokens"] == request.max_output_tokens
        assert {"max_completion_tokens", "store", "stream_options"}.isdisjoint(body)
        output = body["response_format"]["schema"]
    elif policy.profile == ProviderProfile.OPENAI_COMPATIBLE_CHAT:
        token_field = "max_tokens" if provider_id == "together" else "max_completion_tokens"
        assert body[token_field] == request.max_output_tokens
        schema_format = body["response_format"]["json_schema"]
        if provider_id in {"fireworks", "together"}:
            assert "strict" not in schema_format
        else:
            assert schema_format["strict"] is True
        output = schema_format["schema"]
        if provider_id == "openrouter":
            assert body["provider"] == {"require_parameters": True, "allow_fallbacks": False}
        if provider_id in {"groq", "fireworks", "together"}:
            assert "store" not in body
    elif provider_id == "anthropic":
        output = body["output_config"]["format"]["schema"]
    elif provider_id == "gemini":
        output = body["response_format"]["schema"]
    else:
        assert body["store"] is False
        assert body["max_output_tokens"] == request.max_output_tokens
        output = body["text"]["format"]["schema"]
    assert output["required"] == schema["required"]
    assert output["properties"]["questions"]["items"]["$ref"] == "#/$defs/PlanningQuestion"
    assert output["additionalProperties"] is False
    if provider_id in {
        "cohere",
        "groq",
        "gemini",
        "anthropic",
        "azure",
        "bedrock",
        "deepseek",
        "xai",
    }:
        assert "maxItems" not in output["properties"]["questions"]
        assert "maxLength" not in output["$defs"]["ModelChange"]["properties"]["payload_json"]
        assert "pattern" not in output["$defs"]["PlanningQuestion"]["properties"]["id"]
    else:
        assert output == schema
    assert schema == model_output_schema()


def test_every_accepted_key_has_a_wire_contract_and_both_google_names_yield_one_policy() -> None:
    assert {field for field, *_ in CASES} == set(PRESET_KEY_FIELDS)
    values: dict[str, Any] = {key: key + "-synthetic" for key in PRESET_KEY_FIELDS}
    config = configuration(**values, **AZURE)
    policies = config.provider_policies()
    assert {policy.id for policy in policies} == {provider_id for _, provider_id, *_ in CASES}
    (gemini,) = [policy for policy in policies if policy.id == "gemini"]
    assert gemini.api_key == SecretStr(values["google_api_key"])
    assert len(policies) == len(set(policy.id for policy in policies))


@pytest.mark.parametrize(
    "changes",
    [
        {"azure_openai_endpoint": ""},
        {"azure_openai_deployment": ""},
        {"azure_openai_endpoint": "https://attacker.example"},
        {"azure_openai_endpoint": "https://reviewed.openai.azure.com.attacker.example"},
        {"azure_openai_endpoint": "https://reviewed.openai.azure.com/prefix"},
        {"azure_openai_endpoint": "https://reviewed.openai.azure.com:8443"},
        {"azure_openai_endpoint": "https://reviewed.openai.azure.com?token=synthetic-secret"},
    ],
)
def test_azure_key_requires_the_resource_origin_and_deployment(changes: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as failure:
        configuration(azure_openai_api_key="synthetic-secret", **(AZURE | changes))
    assert "synthetic-secret" not in str(failure.value)


def test_portable_schema_keeps_named_properties_and_the_local_validation_schema() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"maxLength": {"type": "string", "maxLength": 5}},
        "required": ["maxLength"],
        "additionalProperties": False,
    }
    body = json.loads(
        request_body(ProviderProfile.ANTHROPIC_MESSAGES, replace(REQUEST, output_schema=schema))
    )
    transmitted = body["output_config"]["format"]["schema"]
    assert transmitted["properties"] == {"maxLength": {"type": "string"}}
    assert transmitted["required"] == ["maxLength"]
    assert schema["properties"]["maxLength"]["maxLength"] == 5


def test_groq_completed_reply_reports_use_if_stream_consumer_fails() -> None:
    (policy,) = configuration(groq_api_key="synthetic").provider_policies()
    adapter = HttpPlanningProvider(
        policy.profile,
        endpoint=policy.endpoint,
        allowed_origins=policy.allowed_origins,
        api_key="synthetic",
        transport=httpx.MockTransport(
            lambda wire: httpx.Response(200, json=envelope(policy.profile))
        ),
    )

    def fail(_delta: str) -> None:
        raise RuntimeError("consumer-internal")

    with pytest.raises(ProviderError) as failure:
        adapter.stream(REQUEST, on_delta=fail)
    assert failure.value.code == "CONSUMER_FAILED"
    assert failure.value.usage is not None and failure.value.usage.complete
    assert not failure.value.usage_unknown
