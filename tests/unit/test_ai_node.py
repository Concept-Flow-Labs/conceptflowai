import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.planning.providers import HttpPlanningProvider
from conceptflowai.runtime.configuration import configured_kernel
from conceptflowai.runtime.model_policy import AI_NODE_ENDPOINT, AiNodeRoute
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.workflows.documents import publication_issues, publication_snapshot
from tests.unit.test_planning_providers import PROFILES, envelope
from tests.unit.test_runtime_worker import claim, jobs_for

_MODEL = "gpt-test-2026-01-15"
_FIXTURE = (
    Path(__file__).resolve().parents[2] / "packages/workflow-schema/fixtures/ai-node.valid.json"
)


def definition() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(_FIXTURE.read_text())
    return document


def test_publication_requires_model_instructions_and_output_budget() -> None:
    document = definition()
    kernel = installed_kernel(ai_node_model=_MODEL)
    assert publication_issues(document, kernel.installed_implementations()).valid
    assert {issue.code for issue in publication_issues(document).issues} == {
        "NODE_IMPLEMENTATION_UNAVAILABLE"
    }
    document["policy"]["max_ai_tokens"] = 1024
    assert {issue.code for issue in publication_issues(document).issues} == {
        "AI_NODE_BUDGET_REQUIRED",
        "NODE_IMPLEMENTATION_UNAVAILABLE",
    }
    document["nodes"][0]["config"]["instructions"] = "   "
    assert "INVALID_NODE_CONFIG" in {issue.code for issue in publication_issues(document).issues}


@pytest.mark.parametrize(
    "case,reason",
    [
        ("success", None),
        ("wrong-pin", "WORKFLOW_SNAPSHOT_MISMATCH"),
        ("denylist", "AI_NODE_EXTERNAL_PROCESSING_DISABLED"),
        ("over-limit", "AI_NODE_INPUT_LIMIT"),
        ("lost-lease", None),
        ("rate-limit", "AI_NODE_RATE_LIMITED"),
        ("wrong-model", "AI_NODE_MODEL_MISMATCH"),
        ("invalid-output", "NODE_OUTPUT_INVALID"),
    ],
)
def test_worker_runs_bounded_ai_node_through_pinned_provider(
    case: str, reason: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = claim()
    model = "gpt-changed-2026-01-15" if case == "wrong-pin" else _MODEL
    settings = RuntimeWorkerSettings.model_validate(
        {
            "runtime_database_url": "postgresql://worker@localhost/db",
            "redis_url": "redis://localhost",
            "ai_node_model": model,
            "ai_node_api_key": "synthetic-credential",
            "planning_external_workspace_denylist": [item.run.workspace_id]
            if case == "denylist"
            else [],
        }
    )
    kernel = configured_kernel(settings)
    publication = publication_snapshot(
        definition(),
        1,
        installed_kernel(ai_node_model=_MODEL).installed_implementations(),
    )
    item = replace(
        item,
        run=replace(
            item.run,
            definition=publication.definition,
            definition_hash=publication.definition_hash,
            execution_hash=publication.execution_hash,
            pinned_dependencies=publication.pinned_dependencies,
            inputs={"text": "Workflow input"},
            max_attempts=1,
        ),
        step=replace(item.step, node_id="review", ordinal=1),
        prior_outputs={
            "analyze": {"value": "x" * 25000 if case == "over-limit" else "Previous result"}
        },
    )
    sent: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if case == "rate-limit":
            return httpx.Response(429)
        output = {"value": 123 if case == "invalid-output" else "Topic"}
        return httpx.Response(
            200,
            json={
                "model": "gpt-changed-2026-01-15" if case == "wrong-model" else _MODEL,
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(output)}],
                    }
                ],
            },
        )

    provider = HttpPlanningProvider(
        ProviderProfile.OPENAI_RESPONSES,
        endpoint=AI_NODE_ENDPOINT,
        allowed_origins=("https://api.openai.com",),
        api_key="synthetic-credential",
        transport=httpx.MockTransport(respond),
    )
    monkeypatch.setattr("conceptflowai.runtime.ai.inference_model", lambda _key: provider)
    jobs = jobs_for(item)
    jobs.heartbeat.return_value = case != "lost-lease"
    assert RuntimeWorker(settings, jobs, kernel).run_once()

    if case in {"success", "rate-limit", "wrong-model", "invalid-output"}:
        (request,) = sent
        assert str(request.url) == AI_NODE_ENDPOINT
        body = json.loads(request.content)
        assert body["model"] == _MODEL
        assert body["max_output_tokens"] == 1024
        assert body["input"] == [{"role": "user", "content": '"Previous result"'}]
        assert "Extract the main topic." in body["instructions"]
        assert body["store"] is False
        assert "tools" not in body
        assert "synthetic-credential" not in request.content.decode()
    else:
        assert sent == []

    if case == "success":
        jobs.finish.assert_called_once_with(
            item.step.id, item.lease_token, {"value": "Topic"}, run_outputs={"result": "Topic"}
        )
    else:
        jobs.finish.assert_not_called()
    if reason:
        jobs.fail.assert_called_once_with(item.step.id, item.lease_token, reason, retryable=False)
    else:
        jobs.fail.assert_not_called()


@pytest.mark.parametrize("profile", list(PROFILES))
def test_runtime_uses_the_configured_protocol_and_pins_the_reported_model(
    profile: ProviderProfile, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = claim()
    endpoint = PROFILES[profile]
    route = AiNodeRoute(
        id="runtime",
        profile=profile,
        endpoint=endpoint,
        allowed_origins=(str(httpx.URL(endpoint).copy_with(path="")),),
        allow_local_http=profile == ProviderProfile.OLLAMA_CHAT,
        reported_model="resolved-model",
    )
    local = not route.external_processing
    settings = RuntimeWorkerSettings.model_validate(
        {
            "runtime_database_url": "postgresql://worker@localhost/db",
            "ai_node_model": "requested-model",
            "ai_node_route": route,
            "ai_node_api_key": None if local else "synthetic-credential",
            "planning_external_processing_allowed": not local,
            "planning_external_workspace_denylist": [item.run.workspace_id] if local else [],
        }
    )
    kernel = configured_kernel(settings)
    snapshot = publication_snapshot(
        definition(),
        1,
        installed_kernel(
            ai_node_model=settings.ai_node_model, ai_node_route=route
        ).installed_implementations(),
    )
    item = replace(
        item,
        run=replace(
            item.run,
            definition=snapshot.definition,
            definition_hash=snapshot.definition_hash,
            execution_hash=snapshot.execution_hash,
            pinned_dependencies=snapshot.pinned_dependencies,
            inputs={"text": "Workflow input"},
        ),
        step=replace(item.step, node_id="review", ordinal=1),
        prior_outputs={"analyze": {"value": "Previous result"}},
    )
    sent: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=envelope(profile, '{"value":"Topic"}'))

    monkeypatch.setattr(
        "conceptflowai.planning.configuration.HttpPlanningProvider",
        partial(HttpPlanningProvider, transport=httpx.MockTransport(respond)),
    )
    jobs = jobs_for(item)
    assert RuntimeWorker(settings, jobs, kernel).run_once()
    jobs.finish.assert_called_once_with(
        item.step.id, item.lease_token, {"value": "Topic"}, run_outputs={"result": "Topic"}
    )
    (request,) = sent
    assert str(request.url) == endpoint
    assert json.loads(request.content)["model"] == "requested-model"
    assert "tools" not in json.loads(request.content)
    if local:
        assert "authorization" not in request.headers

    changed = route.model_copy(update={"reported_model": "different-model"})
    changed_kernel = installed_kernel(ai_node_model=settings.ai_node_model, ai_node_route=changed)
    assert changed_kernel.installed_implementations() != kernel.installed_implementations()
