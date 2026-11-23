import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine

from conceptflowai.config import RuntimeWorkerSettings
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.provider_types import ProviderProfile
from conceptflowai.planning.providers import HttpPlanningProvider
from conceptflowai.runtime.ai import AI_NODE_ENDPOINT
from conceptflowai.runtime.reporting import configured_runtime
from conceptflowai.runtime.worker import RuntimeWorker
from conceptflowai.workflows.documents import publication_issues, publication_snapshot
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
    kernel = installed_kernel(include_reports=False, ai_node_model=_MODEL)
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
    engine = create_engine("sqlite://")
    kernel = configured_runtime(settings, engine).kernel
    engine.dispose()
    publication = publication_snapshot(
        definition(),
        1,
        installed_kernel(include_reports=False, ai_node_model=_MODEL).installed_implementations(),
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
